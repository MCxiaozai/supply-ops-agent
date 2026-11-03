"""通过本项目内的 Robot Framework 邮件流程统一发送邮件。"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any
from xml.etree import ElementTree


PROJECT_ROOT = Path(__file__).resolve().parents[3]
MODULE_ROOT = Path(__file__).resolve().parent
ROBOT_FILE = MODULE_ROOT / "robot" / "mail.robot"
RUNS_ROOT = PROJECT_ROOT / "data" / "rpa_mail" / "runs"
ATTACHMENTS_ROOT = PROJECT_ROOT / "data" / "rpa_mail" / "attachments"
EMAIL_PATTERN = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")


def _normalize_addresses(value: list[str] | None, field_name: str) -> list[str]:
    """清理并校验邮件地址列表。"""
    addresses = [item.strip() for item in (value or []) if isinstance(item, str) and item.strip()]
    if len(addresses) > 50:
        raise ValueError(f"{field_name}最多允许 50 个地址")
    invalid = [item for item in addresses if not EMAIL_PATTERN.fullmatch(item)]
    if invalid:
        raise ValueError(f"{field_name}中有无效邮箱地址：{invalid[0]}")
    return addresses


def _resolve_attachments(items: list[str] | None) -> list[str]:
    """只允许读取项目附件目录中的现有文件。"""
    resolved: list[str] = []
    root = ATTACHMENTS_ROOT.resolve()
    for item in items or []:
        candidate = (root / item).resolve()
        if candidate != root and root not in candidate.parents:
            raise ValueError("附件只能来自项目的邮件附件目录")
        if not candidate.is_file():
            raise ValueError(f"附件不存在：{item}")
        if candidate.stat().st_size > 20 * 1024 * 1024:
            raise ValueError(f"单个附件不能超过 20 MB：{candidate.name}")
        resolved.append(str(candidate))
    if len(resolved) > 10:
        raise ValueError("每封邮件最多允许 10 个附件")
    return resolved


def _resolve_email_images(items: list[str] | None) -> list[str]:
    """校验正文插图路径，并拒绝把非图片文件传给图片控件。"""
    resolved = _resolve_attachments(items)
    allowed = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
    for path in resolved:
        if Path(path).suffix.lower() not in allowed:
            raise ValueError(f"邮件正文插图只支持 PNG、JPG、GIF 或 WebP：{Path(path).name}")
    return resolved


def _robot_failure(output_file: Path, fallback: str = "") -> str:
    """从 Robot Framework 结果文件提取末尾的具体失败原因。"""
    if not output_file.exists():
        return fallback.strip()[-800:] or "未生成 Robot Framework 结果文件，请检查运行环境。"
    try:
        document = ElementTree.parse(output_file).getroot()
    except ElementTree.ParseError:
        return "Robot Framework 结果文件无法解析。"
    failures: list[str] = []
    for keyword in document.iter("kw"):
        status = keyword.find("status")
        if status is not None and status.get("status") == "FAIL":
            message = (status.text or "").strip()
            if message:
                failures.append(f"{keyword.get('name', '未知步骤')}：{message}")
    return failures[-1][:800] if failures else "Robot Framework 执行失败，但结果中没有详细错误。"


def send_email(
    recipients: list[str],  #接收人
    subject: str,  #主题
    body: str,  #正文
    *,
    cc_recipients: list[str] | None = None,  #抄送人
    bcc_recipients: list[str] | None = None,  #密送人
    attachments: list[str] | None = None,  #附件
    images: list[str] | None = None,  #正文插图
    links: list[dict[str, str]] | None = None,  #连接
    is_send_separately: bool = False,  #是否分别发送
    sender_account: str | None = None,  #发件邮箱账号，由后端按发件身份解析
    save_as_draft: bool = False,  #是否只保存到邮箱草稿箱
) -> dict[str, Any]:
    """分别校验普通附件与正文插图，构造 Robot 任务并返回执行结果。"""
    configured_account = os.getenv("RPA_MAIL_ACCOUNT", "").strip()
    account = (sender_account or configured_account).strip()
    passwords_configured = bool(
        os.getenv("RPA_MAIL_PASSWORDS", "").strip()
        and account
        and account.casefold() == configured_account.casefold()
    )
    if not account:
        raise RuntimeError("尚未配置发件邮箱账号")
    if not EMAIL_PATTERN.fullmatch(account):
        raise ValueError("发件邮箱地址格式无效")
    # RPA 登录控件按 QQ 号前缀匹配；完整邮箱仍用于发件身份和缓存隔离。
    rpa_account = account.split("@", 1)[0]
    if not ROBOT_FILE.is_file():
        raise RuntimeError("邮件 Robot Framework 文件未安装完整")

    quicklogin = not passwords_configured  #只有未配置密码时才使用快捷登录

    to_list = _normalize_addresses(recipients, "收件人")
    cc_list = _normalize_addresses(cc_recipients, "抄送人")
    bcc_list = _normalize_addresses(bcc_recipients, "密送人")
    if not to_list:
        raise ValueError("至少需要一个收件人")
    if not isinstance(subject, str) or not subject.strip() or len(subject) > 255:
        raise ValueError("邮件主题不能为空且不能超过 255 个字符")
    if not isinstance(body, str) or not body.strip() or len(body) > 100_000:
        raise ValueError("邮件正文不能为空且不能超过 100000 个字符")
    attachment_paths = _resolve_attachments(attachments)
    image_paths = _resolve_email_images(images)
    normalized_links = []
    for link in links or []:
        name = str(link.get("name", "")).strip()
        url = str(link.get("url", "")).strip()
        if not name or not url or not url.startswith(("https://", "http://")):
            raise ValueError("邮件链接需要提供名称和 http/https 地址")
        normalized_links.append({"name": name, "url": url})

    run_dir = RUNS_ROOT / uuid.uuid4().hex
    run_dir.mkdir(parents=True, exist_ok=False)
    profile_root = PROJECT_ROOT / "data" / "rpa_mail" / "browser-profile"
    profile_root.mkdir(parents=True, exist_ok=True)
    task_file = run_dir / "mail_task.json"
    task = {
        "ACCOUNT": rpa_account,
        "HEADLESS": False,  #是否以无头浏览器开启
        "PROFILE DIR": str(profile_root / account),
        "RECIPIENTS": to_list,
        "SUBJECT": subject.strip(),
        "BODY": body,
        "QUICKLOGIN": quicklogin,
        "SET_CUSTOM_DATE": False,
        "IS_SEND_SEPARATELY": bool(is_send_separately),
        "CC_RECIPIENTS": cc_list,
        "BCC_RECIPIENTS": bcc_list,
        "LINKS": normalized_links,
        "LOCATION": "",
        "IMAGE_PATH": image_paths,
        "ATTACHMENTS_PATH": attachment_paths,
        "RESULT_FILE": str(run_dir / "result.json"),
    }
    task_file.write_text(json.dumps(task, ensure_ascii=False), encoding="utf-8")

    robot_target = "Make Draft Mail" if save_as_draft else "Send Mail Task"
    command = [
        sys.executable, "-m", "robot", "--task", robot_target,
        "--variablefile", str(task_file), "--outputdir", str(run_dir), str(ROBOT_FILE),
    ]
    try:
        # 密码仅通过子进程环境变量供 Type Secret 读取，绝不写入任务 JSON。
        completed = subprocess.run(
            command,
            cwd=PROJECT_ROOT,
            env={
                **os.environ,
                "RPA_MAIL_PROFILE_ROOT": str(profile_root),
                "DEBUG": "",
            },
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=int(os.getenv("RPA_MAIL_TIMEOUT_SECONDS", "600")),
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        # 保存超时前的子进程输出，方便区分浏览器未启动与页面等待登录。
        output_parts = []
        for part in (error.stdout, error.stderr):
            if isinstance(part, bytes):
                output_parts.append(part.decode("utf-8", errors="replace"))
            elif part:
                output_parts.append(str(part))
        timeout_log = "\n".join(output_parts).strip()
        if timeout_log:
            (run_dir / "robot-timeout.log").write_text(timeout_log, encoding="utf-8")
        return {
            "success": False,
            "status": "unknown",
            "error": (
                "保存到邮箱草稿箱超过时限，请先检查草稿箱再决定是否重试。"
                if save_as_draft else
                "邮件发送超过时限；邮件可能已经发出，请先核对已发送记录，不要直接重试。"
            ),
            "run_id": run_dir.name,
        }

    if completed.returncode != 0:
        return {
            "success": False,
            "status": "failed",
            "error": _robot_failure(
                run_dir / "output.xml", completed.stderr or completed.stdout
            ),
            "run_id": run_dir.name,
        }
    return {
        "success": True,
        "status": "saved" if save_as_draft else "success",
        "message": (
            f"邮件已保存到邮箱草稿箱，收件人数：{len(to_list)}。"
            if save_as_draft else f"邮件已提交发送，收件人数：{len(to_list)}。"
        ),
        "recipient_count": len(to_list),
        "run_id": run_dir.name,
    }


def bind_email(account: str) -> dict[str, Any]:
    """为指定邮箱打开独立的可见浏览器资料并等待用户完成登录。"""
    account = account.strip() if isinstance(account, str) else ""
    if not EMAIL_PATTERN.fullmatch(account):
        raise ValueError("绑定邮箱地址格式无效")
    # RPA 登录控件按 QQ 号前缀匹配；完整邮箱仍用于发件身份和缓存隔离。
    rpa_account = account.split("@", 1)[0]
    if not ROBOT_FILE.is_file():
        raise RuntimeError("邮件 Robot Framework 文件未安装完整")

    run_dir = RUNS_ROOT / uuid.uuid4().hex
    run_dir.mkdir(parents=True, exist_ok=False)
    profile_root = PROJECT_ROOT / "data" / "rpa_mail" / "browser-profile"
    profile_root.mkdir(parents=True, exist_ok=True)
    task_file = run_dir / "mail_task.json"
    task = {
        "ACCOUNT": rpa_account,
        "HEADLESS": False,
        "PROFILE DIR": str(profile_root / account),
    }
    task_file.write_text(json.dumps(task, ensure_ascii=False), encoding="utf-8")

    command = [
        sys.executable, "-m", "robot", "--task", "Bind Email",
        "--variablefile", str(task_file), "--outputdir", str(run_dir), str(ROBOT_FILE),
    ]
    try:
        completed = subprocess.run(
            command,
            cwd=PROJECT_ROOT,
            env={
                **os.environ,
                "RPA_MAIL_PROFILE_ROOT": str(profile_root),
                "DEBUG": "",
            },
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=int(os.getenv("RPA_MAIL_BIND_TIMEOUT_SECONDS", "180")),
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {
            "success": False,
            "status": "failed",
            "error": "邮箱登录等待超时；请重新发起绑定并在浏览器中完成登录。",
            "run_id": run_dir.name,
        }

    if completed.returncode != 0:
        return {
            "success": False,
            "status": "failed",
            "error": _robot_failure(run_dir / "output.xml", completed.stderr or completed.stdout),
            "run_id": run_dir.name,
        }
    return {
        "success": True,
        "status": "success",
        "message": "邮箱登录状态已保存，可关闭浏览器。",
        "run_id": run_dir.name,
    }
