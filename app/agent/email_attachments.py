"""管理用户上传的邮件附件，并限制访问范围与文件类型。"""

from __future__ import annotations

import hashlib
import re
import uuid
from pathlib import Path
from typing import Any

from fastapi import UploadFile

from app.integrations.rpa_mail.service import ATTACHMENTS_ROOT
from app.storage.database import connection_scope


MAX_ATTACHMENT_BYTES = 20 * 1024 * 1024
ALLOWED_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".pdf", ".docx",
    ".xlsx", ".pptx", ".csv", ".zip",
}


def _safe_filename(filename: str | None, content_type: str | None) -> tuple[str, str]:
    """清理浏览器提供的文件名，并确认后缀在邮件允许列表中。"""
    name = (filename or "附件").replace("\\", "/").rsplit("/", 1)[-1].strip()
    name = re.sub(r"[\x00-\x1f<>:\"|?*]", "_", name)[:180] or "附件"
    extension = Path(name).suffix.lower()
    if not extension:
        mime_extensions = {
            "image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif",
            "image/webp": ".webp",
        }
        extension = mime_extensions.get((content_type or "").lower(), "")
        if extension:
            name = f"{name}{extension}"
    if extension not in ALLOWED_EXTENSIONS:
        raise ValueError("附件格式不支持，请选择图片、PDF、Office、CSV 或 ZIP 文件")
    return name, extension


async def save_email_attachment(owner_user_id: str, upload: UploadFile, kind: str) -> dict[str, Any]:
    """将邮件附件或正文图片保存到项目数据目录，并写入用途记录。"""
    if kind not in {"attachment", "image"}:
        raise ValueError("上传用途无效")
    original_name, extension = _safe_filename(upload.filename, upload.content_type)
    if kind == "image" and extension not in {".png", ".jpg", ".jpeg", ".gif", ".webp"}:
        raise ValueError("正文图片仅支持 PNG、JPG、GIF 或 WebP 格式")
    content = await upload.read(MAX_ATTACHMENT_BYTES + 1)
    if not content:
        raise ValueError("不能添加空文件")
    if len(content) > MAX_ATTACHMENT_BYTES:
        raise ValueError("单个附件不能超过 20 MB")

    attachment_id = str(uuid.uuid4())
    user_folder = hashlib.sha256(owner_user_id.encode("utf-8")).hexdigest()[:20]
    stored_name = f"{user_folder}/{uuid.uuid4().hex}{extension}"
    target = (ATTACHMENTS_ROOT / stored_name).resolve()
    root = ATTACHMENTS_ROOT.resolve()
    if root not in target.parents:
        raise ValueError("附件保存路径无效")

    with connection_scope() as connection:
        count = connection.execute(
            "SELECT COUNT(*) AS total FROM agent_email_attachments "
            "WHERE owner_user_id = ? AND draft_id IS NULL",
            (owner_user_id,),
        ).fetchone()["total"]
        if count >= 10:
            raise ValueError("每次最多保留 10 个待发送附件")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        try:
            connection.execute(
                "INSERT INTO agent_email_attachments "
                "(attachment_id, owner_user_id, stored_name, original_name, kind, size_bytes) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (attachment_id, owner_user_id, stored_name, original_name, kind, len(content)),
            )
        except Exception:
            target.unlink(missing_ok=True)
            raise

    return {
        "attachment_id": attachment_id,
        "filename": original_name,
        "size_bytes": len(content),
        "kind": kind,
    }


def list_owned_attachments(
    owner_user_id: str, attachment_ids: list[str], kind: str
) -> list[dict[str, Any]]:
    """按请求顺序读取当前用户尚未绑定草稿的指定用途文件。"""
    if len(attachment_ids) > 10 or len(set(attachment_ids)) != len(attachment_ids):
        raise ValueError("附件数量无效或包含重复附件")
    if not attachment_ids:
        return []
    placeholders = ",".join("?" for _ in attachment_ids)
    with connection_scope() as connection:
        rows = connection.execute(
            f"SELECT attachment_id, stored_name, original_name, kind, size_bytes "
            f"FROM agent_email_attachments WHERE owner_user_id = ? AND draft_id IS NULL "
            f"AND kind = ? AND attachment_id IN ({placeholders})",
            [owner_user_id, kind, *attachment_ids],
        ).fetchall()
    by_id = {row["attachment_id"]: dict(row) for row in rows}
    if len(by_id) != len(attachment_ids):
        raise ValueError("附件不存在、已使用或不属于当前用户，请重新添加")
    return [by_id[item] for item in attachment_ids]


def remove_owned_attachment(owner_user_id: str, attachment_id: str) -> bool:
    """删除当前用户尚未绑定邮件草稿的附件及其文件。"""
    with connection_scope() as connection:
        row = connection.execute(
            "SELECT stored_name FROM agent_email_attachments "
            "WHERE attachment_id = ? AND owner_user_id = ? AND draft_id IS NULL",
            (attachment_id, owner_user_id),
        ).fetchone()
        if row is None:
            return False
        connection.execute(
            "DELETE FROM agent_email_attachments "
            "WHERE attachment_id = ? AND owner_user_id = ? AND draft_id IS NULL",
            (attachment_id, owner_user_id),
        )
    target = (ATTACHMENTS_ROOT / row["stored_name"]).resolve()
    root = ATTACHMENTS_ROOT.resolve()
    if root in target.parents:
        target.unlink(missing_ok=True)
    return True
