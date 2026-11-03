"""常驻的 RPA 邮件 MCP 服务，使用后台队列串行执行浏览器任务。"""

from __future__ import annotations

import logging
import json
import os
import queue
import re
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP

from app.integrations.rpa_mail.service import bind_email as execute_bind_email
from app.integrations.rpa_mail.service import send_email as execute_email


PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(PROJECT_ROOT / ".env")

MCP_HOST = os.getenv("RPA_MCP_HOST", "127.0.0.1")
MCP_PORT = int(os.getenv("RPA_MCP_PORT", "9010"))
MCP_URL = f"http://{MCP_HOST}:{MCP_PORT}/mcp"
TASK_ROOT = PROJECT_ROOT / "data" / "rpa_mail" / "tasks"

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger("supply.rpa_mail")

server = FastMCP(
    name="supply-rpa-mail",
    instructions="通过本机浏览器自动化绑定邮箱并发送邮件。绑定时会打开可见浏览器等待用户登录；提交任务后用 get_email_task 查询执行状态。",
    host=MCP_HOST,
    port=MCP_PORT,
    streamable_http_path="/mcp",
    stateless_http=True,
    json_response=True,
)

_task_queue: queue.Queue[str] = queue.Queue()
_tasks: dict[str, dict[str, Any]] = {}
_payloads: dict[str, dict[str, Any]] = {}
_tasks_lock = threading.Lock()
_execution_lock = threading.Lock()
_worker_thread: threading.Thread | None = None
_worker_lock = threading.Lock()


def _now() -> str:
    """返回本机时间戳，便于查看任务状态。"""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _status_path(task_id: str) -> Path:
    """生成限制在项目任务目录内的状态文件路径。"""
    if not re.fullmatch(r"[0-9a-f]{32}", task_id):
        raise ValueError("邮件任务编号格式无效")
    return TASK_ROOT / task_id / "status.json"


def _save_status(task: dict[str, Any]) -> None:
    """持久化不含收件人明细的任务状态。"""
    path = _status_path(str(task["task_id"]))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(task, ensure_ascii=False, indent=2), encoding="utf-8")


def _update_task(task_id: str, **changes: Any) -> dict[str, Any]:
    """原子更新内存任务状态并同步写入状态文件。"""
    with _tasks_lock:
        task = _tasks.setdefault(task_id, {"task_id": task_id})
        task.update(changes)
        _save_status(task)
        return dict(task)


def _read_task(task_id: str) -> dict[str, Any] | None:
    """优先读取内存状态，服务重启后再回读磁盘记录。"""
    with _tasks_lock:
        task = _tasks.get(task_id)
        if task is not None:
            return dict(task)
    try:
        path = _status_path(task_id)
    except ValueError:
        return None
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _run_task(task_id: str) -> None:
    """由唯一后台线程执行 Robot 任务，避免多个任务争用浏览器资料。"""
    with _tasks_lock:
        payload = _payloads.pop(task_id, None)
    if payload is None:
        _update_task(task_id, status="failed", error="邮件任务参数已丢失", finished_at=_now())
        return

    _update_task(task_id, status="running", started_at=_now())
    try:
        with _execution_lock:
            if payload.get("operation") == "bind_email":
                result = execute_bind_email(payload["account"])
            else:
                operation = payload.pop("operation", "send")
                save_as_draft = bool(payload.pop("save_as_draft", operation == "save_draft"))
                result = execute_email(
                    payload.pop("recipients"),
                    payload.pop("subject"),
                    payload.pop("body"),
                    save_as_draft=save_as_draft,
                    **payload,
                )
        success = bool(result.get("success"))
        state = result.get("status") or ("success" if success else "failed")
        _update_task(
            task_id,
            status=state,
            result={key: value for key, value in result.items() if key != "success"},
            error=None if success else str(result.get("error") or "邮件发送失败")[:1000],
            finished_at=_now(),
        )
    except Exception as error:
        logger.exception("RPA 邮件任务执行失败：%s", task_id)
        _update_task(task_id, status="failed", error=str(error)[:1000], finished_at=_now())


def _worker_loop() -> None:
    """持续消费队列，单个任务异常不会终止工作线程。"""
    logger.info("RPA 邮件后台工作线程已启动")
    while True:
        task_id = _task_queue.get()
        try:
            _run_task(task_id)
        except Exception:
            logger.exception("RPA 邮件任务处理异常：%s", task_id)
        finally:
            _task_queue.task_done()


def ensure_worker() -> None:
    """确保服务进程中只有一个常驻队列工作线程。"""
    global _worker_thread
    with _worker_lock:
        if _worker_thread is None or not _worker_thread.is_alive():
            _worker_thread = threading.Thread(
                target=_worker_loop,
                name="rpa-mail-worker",
                daemon=True,
            )
            _worker_thread.start()


def _enqueue_email_task(payload: dict[str, Any], subject: str, recipient_count: int) -> dict[str, Any]:
    """将发送或保存草稿任务放入同一邮件队列。"""
    task_id = uuid.uuid4().hex
    with _tasks_lock:
        active_count = sum(1 for item in _tasks.values() if item.get("status") == "running")
    task = {
        "task_id": task_id,
        "status": "queued",
        "created_at": _now(),
        "subject": subject[:120],
        "recipient_count": recipient_count,
        "queue_position": _task_queue.qsize() + active_count + 1,
    }
    with _tasks_lock:
        _tasks[task_id] = task
        _payloads[task_id] = payload
        _save_status(task)
    ensure_worker()
    _task_queue.put(task_id)
    return {
        "success": True,
        "status": "queued",
        "task_id": task_id,
        "queue_position": task["queue_position"],
    }


@server.tool(structured_output=True)
def send_email(
    recipients: list[str],
    subject: str,
    body: str,
    sender_account: str | None = None,
    cc_recipients: list[str] | None = None,
    bcc_recipients: list[str] | None = None,
    attachments: list[str] | None = None,
    images: list[str] | None = None,
    links: list[dict[str, str]] | None = None,
    is_send_separately: bool = False,
) -> dict[str, Any]:
    """分别将普通附件和正文图片提交到后台邮件队列。"""
    account = (sender_account or os.getenv("RPA_MAIL_ACCOUNT", "")).strip()
    if not account:
        return {"success": False, "error": "尚未配置 RPA_MAIL_ACCOUNT"}

    payload = {
        "sender_account": account,
        "recipients": recipients,
        "subject": subject,
        "body": body,
        "cc_recipients": cc_recipients,
        "bcc_recipients": bcc_recipients,
        "attachments": attachments,
        "images": images,
        "links": links,
        "is_send_separately": is_send_separately,
        "operation": "send",
    }
    return _enqueue_email_task(
        payload, subject, len(recipients) + len(cc_recipients or []) + len(bcc_recipients or [])
    )


@server.tool(structured_output=True)
def save_email_draft(
    recipients: list[str],
    subject: str,
    body: str,
    sender_account: str | None = None,
    cc_recipients: list[str] | None = None,
    bcc_recipients: list[str] | None = None,
    attachments: list[str] | None = None,
    images: list[str] | None = None,
    links: list[dict[str, str]] | None = None,
    is_send_separately: bool = False,
) -> dict[str, Any]:
    """将邮件保存到邮箱草稿箱，不会执行发送。"""
    account = (sender_account or os.getenv("RPA_MAIL_ACCOUNT", "")).strip()
    if not account:
        return {"success": False, "error": "尚未配置 RPA_MAIL_ACCOUNT"}
    payload = {
        "sender_account": account,
        "recipients": recipients,
        "subject": subject,
        "body": body,
        "cc_recipients": cc_recipients,
        "bcc_recipients": bcc_recipients,
        "attachments": attachments,
        "images": images,
        "links": links,
        "is_send_separately": is_send_separately,
        "save_as_draft": True,
        "operation": "save_draft",
    }
    return _enqueue_email_task(
        payload, subject, len(recipients) + len(cc_recipients or []) + len(bcc_recipients or [])
    )


@server.tool(structured_output=True)
def bind_email(account: str) -> dict[str, Any]:
    """打开指定邮箱独立的可见浏览器资料，等待用户登录并保存会话。"""
    account = account.strip() if isinstance(account, str) else ""
    if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", account):
        return {"success": False, "error": "绑定邮箱地址格式无效"}

    task_id = uuid.uuid4().hex
    with _tasks_lock:
        active_count = sum(1 for item in _tasks.values() if item.get("status") == "running")
    task = {
        "task_id": task_id,
        "status": "queued",
        "created_at": _now(),
        "task_type": "email_binding",
        "queue_position": _task_queue.qsize() + active_count + 1,
    }
    with _tasks_lock:
        _tasks[task_id] = task
        _payloads[task_id] = {"operation": "bind_email", "account": account}
        _save_status(task)
    ensure_worker()
    _task_queue.put(task_id)
    return {
        "success": True,
        "status": "queued",
        "task_id": task_id,
        "queue_position": task["queue_position"],
    }


@server.tool(structured_output=True)
def get_email_task(task_id: str) -> dict[str, Any]:
    """查询邮件任务状态和结果。"""
    task = _read_task(task_id)
    if task is None:
        return {"success": False, "error": "邮件任务不存在"}
    return task


@server.tool(structured_output=True)
def check_health() -> dict[str, Any]:
    """检查常驻 MCP 服务和 Robot 文件，不启动浏览器。"""
    ensure_worker()
    return {
        "success": True,
        "robot_file_exists": (PROJECT_ROOT / "app" / "integrations" / "rpa_mail" / "robot" / "mail.robot").is_file(),
        "account_configured": bool(os.getenv("RPA_MAIL_ACCOUNT", "").strip()),
        "worker_alive": bool(_worker_thread and _worker_thread.is_alive()),
        "queue_size": _task_queue.qsize(),
        "mcp_url": MCP_URL,
    }


if __name__ == "__main__":
    ensure_worker()
    logger.info("RPA 邮件 MCP 服务已启动：%s", MCP_URL)
    server.run(transport="streamable-http")
