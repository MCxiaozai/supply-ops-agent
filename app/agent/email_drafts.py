"""管理 Agent 邮件草稿，并通过邮件 MCP 保存或发送。"""

from __future__ import annotations

import json
import os
import uuid
from typing import Any

from app.integrations.rpa_mail.mcp_client import call_email_tool
from app.integrations.rpa_mail.service import (
    _normalize_addresses, _resolve_attachments, _resolve_email_images,
)
from app.integrations.rpa_mail.service import ATTACHMENTS_ROOT
from app.storage.database import connection_scope
from app.services.promotion_email import build_promotion_email
from app.services.sales import get_promotion_price_candidates


def _promotion_content(
    promotion_skus: list[str] | None,
) -> tuple[str, str, list[dict[str, str]]]:
    """根据当前有效的本地降价候选生成安全的推广邮件内容。"""
    candidate_result = get_promotion_price_candidates(limit=50)
    candidate_by_sku = {str(item["sku"]): item for item in candidate_result["items"]}
    requested_skus = list(dict.fromkeys(str(sku) for sku in promotion_skus or []))
    if requested_skus:
        unavailable = [sku for sku in requested_skus if sku not in candidate_by_sku]
        if unavailable:
            raise ValueError("推广商品必须来自当前本地价格下调候选，未通过校验：" + ", ".join(unavailable))
        selected_products = [candidate_by_sku[sku] for sku in requested_skus]
    else:
        selected_products = list(candidate_by_sku.values())
    if not selected_products:
        raise ValueError("近 7 天没有本地成交单价下降的商品，无法准备推广邮件")
    return build_promotion_email(
        selected_products,
        candidate_result.get("recent_period"),
        candidate_result.get("previous_period"),
    )


def get_user_email_address(owner_user_id: str) -> str:
    """读取当前用户档案中的邮箱地址，地址只传给后端 RPA，不返回给模型。"""
    with connection_scope() as connection:
        row = connection.execute(
            "SELECT email FROM users WHERE user_id = ? AND is_active = 1",
            (owner_user_id,),
        ).fetchone()
    email = str(row["email"] or "").strip() if row else ""
    if not email:
        raise ValueError("请先在用户资料中填写有效邮箱地址，再进行绑定")
    return email


def mark_user_personal_email_bound(owner_user_id: str, email: str) -> bool:
    """仅在登录期间档案邮箱未变化时记录绑定完成。"""
    with connection_scope() as connection:
        changed = connection.execute(
            "UPDATE users SET rpa_mail_bound_email = ?, rpa_mail_bound_at = CURRENT_TIMESTAMP, "
            "updated_at = CURRENT_TIMESTAMP WHERE user_id = ? AND email = ? AND is_active = 1",
            (email, owner_user_id, email),
        ).rowcount
    return changed == 1


def create_email_draft(
    owner_user_id: str,
    session_id: str,
    sender_role: str,
    recipients: list[str],
    subject: str,
    body: str,
    cc_recipients: list[str] | None = None,
    attachments: list[dict[str, Any]] | None = None,
    images: list[dict[str, Any]] | None = None,
    email_type: str = "business",
    promotion_skus: list[str] | None = None,
    links: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """校验并保存邮件草稿，绝不在此处启动发送。"""
    if email_type not in {"business", "promotion"}:
        raise ValueError("邮件类型必须是 business 或 promotion")
    # 推广、日报和周报由系统统一对外发送，避免模型误选个人邮箱。
    if email_type == "promotion":
        sender_role = "system"
    if sender_role not in {"system", "user"}:
        raise ValueError("发件身份必须是 system 或 user")
    to_list = _normalize_addresses(recipients, "收件人")
    cc_list = _normalize_addresses(cc_recipients, "抄送人")
    attachment_records = attachments or []
    image_records = images or []
    all_records = [*attachment_records, *image_records]
    if len(all_records) > 10:
        raise ValueError("每封邮件最多允许 10 个附件")
    if len({item["attachment_id"] for item in all_records}) != len(all_records):
        raise ValueError("同一文件不能在邮件中重复使用")
    normalized_links: list[dict[str, str]] = []
    for item in links or []:
        name = str(item.get("name", "")).strip()
        url = str(item.get("url", "")).strip()
        if not name or not url or not url.startswith(("https://", "http://")):
            raise ValueError("邮件链接需要提供名称和 http/https 地址")
        normalized_links.append({"name": name, "url": url})
    if len(normalized_links) > 10:
        raise ValueError("每封邮件最多允许 10 个链接")
    if email_type == "promotion":
        # 推广邮件统一主题、正文和官网链接，防止混入其他商家信息。
        subject, body, normalized_links = _promotion_content(promotion_skus)
    attachment_paths = _resolve_attachments([item["stored_name"] for item in all_records])
    if not to_list:
        raise ValueError("至少需要一个收件人")
    if not isinstance(subject, str) or not subject.strip() or len(subject.strip()) > 255:
        raise ValueError("邮件主题不能为空且不能超过 255 个字符")
    if not isinstance(body, str) or not body.strip() or len(body) > 100_000:
        raise ValueError("邮件正文不能为空且不能超过 100000 个字符")

    attachment_names = [item["original_name"] for item in attachment_records]
    image_names = [item["original_name"] for item in image_records]
    attachment_json = {
        "email_type": email_type,
        "links": normalized_links,
        "attachments": [
            {"attachment_id": item["attachment_id"], "filename": item["original_name"], "path": item["stored_name"]}
            for item in attachment_records
        ],
        "images": [
            {"attachment_id": item["attachment_id"], "filename": item["original_name"], "path": item["stored_name"]}
            for item in image_records
        ],
    }
    draft_id = str(uuid.uuid4())
    with connection_scope() as connection:
        session = connection.execute(
            "SELECT 1 FROM agent_sessions WHERE session_id = ? AND owner_user_id = ?",
            (session_id, owner_user_id),
        ).fetchone()
        if session is None:
            raise LookupError("未找到当前用户的 Agent 会话")
        if sender_role == "user":
            user = connection.execute(
                "SELECT email FROM users WHERE user_id = ? AND is_active = 1",
                (owner_user_id,),
            ).fetchone()
            if user is None or not str(user["email"] or "").strip():
                raise ValueError("当前用户档案尚未设置邮箱，无法使用个人邮箱发件")
        connection.execute(
            """
            INSERT INTO agent_email_drafts (
                draft_id, owner_user_id, session_id, sender_role, recipients_json,
                cc_recipients_json, subject, body, attachments_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                draft_id, owner_user_id, session_id, sender_role,
                json.dumps(to_list, ensure_ascii=False),
                json.dumps(cc_list, ensure_ascii=False), subject.strip(), body,
                json.dumps(attachment_json, ensure_ascii=False),
            ),
        )
        for item in all_records:
            changed = connection.execute(
                "UPDATE agent_email_attachments SET draft_id = ? "
                "WHERE attachment_id = ? AND owner_user_id = ? AND draft_id IS NULL",
                (draft_id, item["attachment_id"], owner_user_id),
            ).rowcount
            if changed != 1:
                raise ValueError("附件已被使用，请重新添加")
    # 解析过附件确保文件存在且在允许目录内。
    del attachment_paths
    return {
        "draft_id": draft_id,
        "sender_role": sender_role,
        "recipients": to_list,
        "cc_recipients": cc_list,
        "subject": subject.strip(),
        "body": body,
        "email_type": email_type,
        "links": normalized_links,
        "attachments": attachment_names,
        "images": image_names,
        "status": "pending",
    }


async def save_email_to_mailbox(
    *,
    owner_user_id: str,
    sender_role: str,
    email_type: str,
    recipients: list[str],
    subject: str,
    body: str,
    cc_recipients: list[str] | None = None,
    attachments: list[dict[str, Any]] | None = None,
    images: list[dict[str, Any]] | None = None,
    links: list[dict[str, str]] | None = None,
    promotion_skus: list[str] | None = None,
) -> dict[str, Any]:
    """直接把邮件写入邮箱草稿箱，不发送，也不创建待确认卡片。"""
    if email_type not in {"business", "promotion"}:
        raise ValueError("邮件类型必须是 business 或 promotion")
    if email_type == "promotion":
        sender_role = "system"
        subject, body, links = _promotion_content(promotion_skus)
    if sender_role not in {"system", "user"}:
        raise ValueError("发件身份必须是 system 或 user")
    to_list = _normalize_addresses(recipients, "收件人")
    cc_list = _normalize_addresses(cc_recipients, "抄送人")
    if not to_list:
        raise ValueError("至少需要一个收件人")
    if not isinstance(subject, str) or not subject.strip() or len(subject.strip()) > 255:
        raise ValueError("邮件主题不能为空且不能超过 255 个字符")
    if not isinstance(body, str) or not body.strip() or len(body) > 100_000:
        raise ValueError("邮件正文不能为空且不能超过 100000 个字符")

    attachment_records = attachments or []
    image_records = images or []
    all_records = [*attachment_records, *image_records]
    if len(all_records) > 10:
        raise ValueError("每封邮件最多允许 10 个附件或图片")
    if len({item["attachment_id"] for item in all_records}) != len(all_records):
        raise ValueError("同一文件不能在邮件中重复使用")
    attachment_paths = _resolve_attachments(
        [item["stored_name"] for item in attachment_records]
    )
    image_paths = _resolve_email_images(
        [item["stored_name"] for item in image_records]
    )
    normalized_links: list[dict[str, str]] = []
    for item in links or []:
        name = str(item.get("name", "")).strip()
        url = str(item.get("url", "")).strip()
        if not name or not url or not url.startswith(("https://", "http://")):
            raise ValueError("邮件链接需要提供名称和 http/https 地址")
        normalized_links.append({"name": name, "url": url})
    if len(normalized_links) > 10:
        raise ValueError("每封邮件最多允许 10 个链接")

    if sender_role == "user":
        with connection_scope() as connection:
            user = connection.execute(
                "SELECT email, rpa_mail_bound_email FROM users "
                "WHERE user_id = ? AND is_active = 1",
                (owner_user_id,),
            ).fetchone()
        owner_email = str(user["email"] or "").strip() if user else ""
        bound_email = str(user["rpa_mail_bound_email"] or "").strip() if user else ""
        if not owner_email:
            raise ValueError("当前用户档案尚未设置邮箱，无法使用个人邮箱发件")
        if not bound_email or owner_email.casefold() != bound_email.casefold():
            raise ValueError("个人邮箱尚未绑定或邮箱资料已变更，请先到个人设置完成邮箱绑定")
        sender_account = owner_email
    else:
        sender_account = os.getenv("RPA_MAIL_ACCOUNT", "").strip()
        if not sender_account:
            raise ValueError("尚未配置系统邮箱 RPA_MAIL_ACCOUNT")

    result = await call_email_tool(
        {
            "sender_account": sender_account,
            "recipients": to_list,
            "cc_recipients": cc_list,
            "subject": subject.strip(),
            "body": body,
            "attachments": [item["stored_name"] for item in attachment_records],
            "images": [item["stored_name"] for item in image_records],
            "links": normalized_links,
            "is_send_separately": True,
        },
        tool_name="save_email_draft",
    )
    if not result.get("success"):
        raise RuntimeError(result.get("error") or "无法保存到邮箱草稿箱")
    return {
        "status": "saved",
        "message": "邮件已保存到邮箱草稿箱，尚未发送；可到邮箱中继续编辑。",
        "sender_role": sender_role,
        "recipient_count": len(to_list),
        "cc_count": len(cc_list),
        "subject": subject.strip(),
        "attachments": [item["original_name"] for item in attachment_records],
        "images": [item["original_name"] for item in image_records],
        "run_id": result.get("run_id"),
    }


def _draft_from_row(row: Any) -> dict[str, Any]:
    """把数据库记录转换成前端与 Agent 共用的草稿对象。"""
    raw_attachments = json.loads(row["attachments_json"])
    if isinstance(raw_attachments, dict):
        attachment_records = raw_attachments.get("attachments", [])
        image_records = raw_attachments.get("images", [])
        links = raw_attachments.get("links", [])
        email_type = raw_attachments.get("email_type", "business")
    else:
        attachment_records = [item for item in raw_attachments if isinstance(item, dict)]
        image_records = []
        links = []
        email_type = "business"
    attachment_records = [item for item in attachment_records if isinstance(item, dict) and item.get("path")]
    image_records = [item for item in image_records if isinstance(item, dict) and item.get("path")]
    attachment_names = [
        str(item.get("filename") or item.get("path", "").rsplit("/", 1)[-1])
        for item in attachment_records
    ]
    # 兼容旧格式草稿中存的文件名列表。
    if isinstance(raw_attachments, list):
        attachment_names.extend(str(item) for item in raw_attachments if isinstance(item, str))
    return {
        "draft_id": row["draft_id"],
        "sender_role": row["sender_role"],
        "recipients": json.loads(row["recipients_json"]),
        "cc_recipients": json.loads(row["cc_recipients_json"]),
        "subject": row["subject"],
        "body": row["body"],
        "email_type": email_type,
        "links": links,
        "attachments": attachment_names,
        "images": [
            str(item.get("filename") or item.get("path", "").rsplit("/", 1)[-1])
            for item in image_records
        ],
        "attachment_records": attachment_records,
        "image_records": image_records,
        "status": row["status"],
        "result": json.loads(row["result_json"]),
        "created_at": row["created_at"],
    }


def list_email_drafts(owner_user_id: str, session_id: str) -> list[dict[str, Any]]:
    """只列出当前用户在指定会话中的邮件草稿。"""
    with connection_scope() as connection:
        rows = connection.execute(
            """
            SELECT * FROM agent_email_drafts
            WHERE owner_user_id = ? AND session_id = ?
            ORDER BY created_at, rowid
            """,
            (owner_user_id, session_id),
        ).fetchall()
    return [
        {
            key: value for key, value in _draft_from_row(row).items()
            if key not in {"attachment_records", "image_records"}
        }
        for row in rows
    ]


def _delete_draft_attachments(draft_id: str, owner_user_id: str) -> None:
    """删除已完成或取消草稿的附件元数据和本地文件。"""
    with connection_scope() as connection:
        rows = connection.execute(
            "SELECT stored_name FROM agent_email_attachments WHERE draft_id = ? AND owner_user_id = ?",
            (draft_id, owner_user_id),
        ).fetchall()
        connection.execute(
            "DELETE FROM agent_email_attachments WHERE draft_id = ? AND owner_user_id = ?",
            (draft_id, owner_user_id),
        )
    root = ATTACHMENTS_ROOT.resolve()
    for row in rows:
        target = (root / row["stored_name"]).resolve()
        if root in target.parents:
            target.unlink(missing_ok=True)


def cancel_email_draft(draft_id: str, owner_user_id: str) -> dict[str, Any]:
    """取消尚未开始发送的草稿。"""
    with connection_scope() as connection:
        row = connection.execute(
            "SELECT status FROM agent_email_drafts WHERE draft_id = ? AND owner_user_id = ?",
            (draft_id, owner_user_id),
        ).fetchone()
        if row is None:
            raise LookupError("未找到邮件草稿")
        if row["status"] != "pending":
            raise ValueError("邮件已经开始处理，无法取消")
        connection.execute(
            "UPDATE agent_email_drafts SET status = 'cancelled', updated_at = CURRENT_TIMESTAMP "
            "WHERE draft_id = ? AND owner_user_id = ? AND status = 'pending'",
            (draft_id, owner_user_id),
        )
    _delete_draft_attachments(draft_id, owner_user_id)
    return {"draft_id": draft_id, "status": "cancelled"}


async def confirm_email_draft(draft_id: str, owner_user_id: str) -> dict[str, Any]:
    """以原子状态转换防止重复发送，并记录 MCP 投递结果。"""
    with connection_scope() as connection:
        row = connection.execute(
            "SELECT d.*, u.email AS owner_email, u.rpa_mail_bound_email AS bound_email "
            "FROM agent_email_drafts AS d "
            "JOIN users AS u ON u.user_id = d.owner_user_id "
            "WHERE d.draft_id = ? AND d.owner_user_id = ?",
            (draft_id, owner_user_id),
        ).fetchone()
        if row is None:
            raise LookupError("未找到邮件草稿")
        if row["status"] != "pending":
            raise ValueError(f"该邮件当前状态为 {row['status']}，不能重复确认发送")
        if row["sender_role"] == "user":
            owner_email = str(row["owner_email"] or "").strip()
            bound_email = str(row["bound_email"] or "").strip()
            if not owner_email:
                raise ValueError("当前用户档案尚未设置邮箱，无法使用个人邮箱发件")
            if not bound_email or owner_email.casefold() != bound_email.casefold():
                raise ValueError("个人邮箱尚未绑定或邮箱资料已变更，请先到个人设置完成邮箱绑定")
        changed = connection.execute(
            "UPDATE agent_email_drafts SET status = 'sending', updated_at = CURRENT_TIMESTAMP "
            "WHERE draft_id = ? AND owner_user_id = ? AND status = 'pending'",
            (draft_id, owner_user_id),
        ).rowcount
        if changed != 1:
            raise ValueError("邮件状态已变化，请刷新后重试")
        draft = _draft_from_row(row)

    stored_attachments = json.loads(row["attachments_json"])
    legacy_attachment_paths = [
        item for item in stored_attachments if isinstance(item, str)
    ] if isinstance(stored_attachments, list) else []
    try:
        if draft["sender_role"] == "user":
            sender_account = str(row["owner_email"] or "").strip()
        else:
            sender_account = os.getenv("RPA_MAIL_ACCOUNT", "").strip()
            if not sender_account:
                raise ValueError("尚未配置系统邮箱 RPA_MAIL_ACCOUNT")
        result = await call_email_tool({
            "sender_account": sender_account,
            "recipients": draft["recipients"],
            "cc_recipients": draft["cc_recipients"],
            "subject": draft["subject"],
            "body": draft["body"],
            "attachments": [
                item["path"] for item in draft["attachment_records"]
            ] + legacy_attachment_paths,
            "images": [item["path"] for item in draft["image_records"]],
            "links": draft["links"],
            "is_send_separately": True,
        })
    except Exception as error:
        result = {"success": False, "status": "failed", "error": str(error)[:1000]}

    state = "sent" if result.get("success") else (
        "unknown" if result.get("status") == "unknown" else "failed"
    )
    with connection_scope() as connection:
        connection.execute(
            "UPDATE agent_email_drafts SET status = ?, result_json = ?, updated_at = CURRENT_TIMESTAMP "
            "WHERE draft_id = ? AND owner_user_id = ? AND status = 'sending'",
            (state, json.dumps(result, ensure_ascii=False, default=str), draft_id, owner_user_id),
        )
    if state == "sent":
        _delete_draft_attachments(draft_id, owner_user_id)
    return {"draft_id": draft_id, "status": state, "result": result}
