"""企业微信智能机器人长连接及单用户 Agent 适配。"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import math
import os
import re
import tempfile
import uuid
from collections import deque
from pathlib import Path
from typing import Any

from app.agent.runtime import run_agent
from app.agent.sessions import get_model_history, get_session_lock, save_exchange
from app.integrations.wechat_formatting import format_wechat_answer
from app.integrations.rpa_mail.service import ATTACHMENTS_ROOT
from app.services.report_images import (
    generate_daily_report_image,
    generate_inventory_alert_image,
    generate_weekly_report_image,
)
from app.services.reporting import add_forecast_dates_to_inventory_alerts
from app.services.authentication import create_service_session, delete_login_session
from app.storage.database import connection_scope

logger = logging.getLogger("supply.wechat_bot")
WS_URL = "wss://openws.work.weixin.qq.com"
IMAGE_CHUNK_BYTES = 512 * 1024
IMAGE_MAX_BYTES = 10 * 1024 * 1024
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif"}


def _analysis_without_image_request(question: str) -> bool:
    """追问分析时复用会话文字，用户明确要求图片时仍发送图片。"""
    asks_analysis = re.search(r"分析|解读|解释|原因|建议|怎么看|为什么", question)
    asks_image = re.search(r"重新发图|再发.*图|发送.*图|发.*图片|生成.*图片|图片版|图表版", question)
    refers_to_previous = re.search(r"这个图|这张图|该图|上述|刚才|继续|进一步|深入分析一下", question)
    return bool(asks_analysis and refers_to_previous and not asks_image)


def _short_wechat_text(content: str) -> str:
    """移除表格和图表代码，保留适合微信显示的短解读。"""
    content = re.sub(r"```[\s\S]*?```", "", str(content or ""))
    lines = []
    for line in content.splitlines():
        line = line.strip()
        if not line or "|" in line or re.fullmatch(r"[-:─* ]+", line):
            continue
        if re.match(r"^(?:#{1,6}\s|【.*(?:明细|数据|表格)】)", line):
            continue
        lines.append(line)
        if len(lines) == 4:
            break
    result = "\n".join(lines)
    if len(result) > 500:
        result = result[:500].rsplit("。", 1)[0].rstrip("，； ") + "。"
    return result


def status() -> dict[str, Any]:
    """返回不含密钥和用户标识的 Bot 运行状态。"""
    client = _client
    with connection_scope() as connection:
        allowed_users = connection.execute(
            "SELECT COUNT(*) FROM users WHERE is_active = 1 AND wechat_bot_enabled = 1 "
            "AND wechat_user_id IS NOT NULL"
        ).fetchone()[0]
    return {
        "enabled": bool(os.getenv("WECHAT_BOT_ID") and os.getenv("WECHAT_BOT_SECRET")),
        "configured": bool(os.getenv("WECHAT_BOT_ID") and os.getenv("WECHAT_BOT_SECRET")),
        "allowed_user_configured": allowed_users > 0,
        "connected": client.connected,
        "last_error": client.last_error,
    }


def _limit_message_bytes(content: str, maximum: int = 20000) -> str:
    """按 UTF-8 字节数限制单条回复，避免长中文或表情超过平台上限。"""
    raw = content.encode("utf-8")
    if len(raw) <= maximum:
        return content
    return raw[: maximum - 3].decode("utf-8", errors="ignore") + "…"


def _inventory_alert_context(alerts: dict[str, Any]) -> str:
    """将低库存图片对应数据转成可供 Agent 后续追问使用的文字表格。"""
    lines = [
        "【系统已向当前微信会话发送库存告警图片；Agent 无法读取图片像素，以下是图片对应的文字数据】",
        "| SKU | 商品 | 仓库 | 可用库存 | 警戒线 | 低于警戒线日期 | 预计见底日期 | 状态 |",
        "| --- | --- | --- | ---: | ---: | --- | --- | --- |",
    ]
    items = alerts.get("items") or []
    if not items:
        lines.append("| — | 当前没有处于告急或预警范围内的库存项 | — | — | — | — | — | 正常 |")
    else:
        for item in items:
            severity = "告急" if item.get("severity") == "urgent" else "预警"
            safety_date = item.get("estimated_safety_stock_date")
            if item.get("severity") == "urgent":
                safety_date = "已低于警戒线"
            stockout_date = item.get("estimated_stockout_date")
            if int(item.get("available") or 0) <= 0:
                stockout_date = "当前已无库存"
            lines.append(
                f"| {item.get('sku', '—')} | {item.get('name', '—')} | {item.get('warehouse_code', '—')} | "
                f"{item.get('available', '—')} | {item.get('safety_stock', '—')} | "
                f"{safety_date or '暂不可估'} | {stockout_date or '暂不可估'} | {severity} |"
            )
    lines.extend([
        "",
        "可用库存 = 现货 − 预留；在途库存不计入可用量。预计日期按近期已发货销量估算。",
    ])
    return "\n".join(lines)


class WeChatBotClient:
    """维护企业微信智能机器人 WebSocket，并将单聊转给只读 Agent。"""

    def __init__(self) -> None:
        self.connected = False
        self.last_error: str | None = None
        self._task: asyncio.Task[None] | None = None
        self._ws: Any = None
        self._send_lock = asyncio.Lock()
        self._seen: deque[str] = deque(maxlen=500)
        self._pending_requests: dict[str, asyncio.Future[dict[str, Any]]] = {}

    async def start(self) -> None:
        """凭据不全时保持关闭，配置完整时启动后台连接任务。"""
        if not (os.getenv("WECHAT_BOT_ID") and os.getenv("WECHAT_BOT_SECRET")):
            logger.info("企业微信 Bot 尚未配置，跳过长连接启动")
            return
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._connection_loop(), name="wechat-bot-connection")

    async def stop(self) -> None:
        """应用关闭时停止重连并关闭 WebSocket。"""
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _connection_loop(self) -> None:
        """断线后按递增间隔重连，避免短时间反复打满服务。"""
        from websockets.asyncio.client import connect

        delay = 1
        while True:
            try:
                async with connect(WS_URL, open_timeout=15, close_timeout=5,
                                  ping_interval=None, proxy=None) as ws:
                    self._ws = ws
                    await self._subscribe(ws)
                    self.connected = True
                    self.last_error = None
                    delay = 1
                    logger.info("企业微信 Bot 已连接并订阅")
                    heartbeat = asyncio.create_task(self._heartbeat(ws), name="wechat-bot-heartbeat")
                    try:
                        await self._read_loop(ws)
                    finally:
                        heartbeat.cancel()
                        try:
                            await heartbeat
                        except asyncio.CancelledError:
                            pass
            except asyncio.CancelledError:
                raise
            except Exception as error:
                self.last_error = str(error)[:300]
                logger.warning("企业微信 Bot 连接中断，%s 秒后重试：%s", delay, self.last_error)
            finally:
                self.connected = False
                self._ws = None
                self._fail_pending_sends("企业微信 Bot 长连接已断开")
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60)

    async def _heartbeat(self, ws: Any) -> None:
        """按企业微信协议定期发送应用层心跳，维持长连接。"""
        while True:
            await asyncio.sleep(30)
            await ws.send(json.dumps({
                "cmd": "heartbeat", "headers": {"req_id": "heartbeat-" + uuid.uuid4().hex}
            }))

    async def _subscribe(self, ws: Any) -> None:
        """建立订阅并检查企业微信返回的错误码。"""
        await ws.send(json.dumps({
            "cmd": "aibot_subscribe",
            "headers": {"req_id": uuid.uuid4().hex},
            "body": {
                "bot_id": os.getenv("WECHAT_BOT_ID", ""),
                "secret": os.getenv("WECHAT_BOT_SECRET", ""),
            },
        }, ensure_ascii=False))
        while True:
            frame = json.loads(await asyncio.wait_for(ws.recv(), timeout=15))
            if "errcode" not in frame:
                continue
            if int(frame.get("errcode") or 0) != 0:
                raise RuntimeError(f"订阅失败：{frame.get('errmsg') or frame.get('errcode')}")
            return

    async def _read_loop(self, ws: Any) -> None:
        """读取回调；消息由独立任务处理，避免阻塞连接收包。"""
        async for raw in ws:
            try:
                frame = json.loads(raw)
            except (TypeError, ValueError):
                continue
            if frame.get("cmd") == "aibot_msg_callback":
                body = frame.get("body") or {}
                msg_id = str(body.get("msgid") or "")
                if msg_id and msg_id in self._seen:
                    continue
                if msg_id:
                    self._seen.append(msg_id)
                asyncio.create_task(self._handle_callback(frame), name=f"wechat-bot-{msg_id or 'message'}")
                continue

            # 主动发送通过 req_id 与企业微信回执关联，便于上层确认投递结果。
            req_id = str((frame.get("headers") or {}).get("req_id") or "")
            pending = self._pending_requests.pop(req_id, None)
            if pending is not None and not pending.done():
                error_code = int(frame.get("errcode") or 0)
                if error_code:
                    pending.set_exception(RuntimeError(
                        f"企业微信主动发送失败（{error_code}）：{frame.get('errmsg') or '未知错误'}"
                    ))
                else:
                    pending.set_result(frame)

    async def _send(self, payload: dict[str, Any]) -> None:
        """串行发送回复帧，避免多个会话同时写入同一 WebSocket。"""
        if self._ws is None:
            raise RuntimeError("企业微信 Bot 长连接尚未建立")
        async with self._send_lock:
            await self._ws.send(json.dumps(payload, ensure_ascii=False))

    async def _request(
        self, command: str, body: dict[str, Any], timeout: float = 30
    ) -> dict[str, Any]:
        """发送一条需等待企业微信回执的 WebSocket 请求。"""
        if not self.connected or self._ws is None:
            raise RuntimeError("企业微信 Bot 长连接尚未建立")
        req_id = "req-" + uuid.uuid4().hex
        future = asyncio.get_running_loop().create_future()
        self._pending_requests[req_id] = future
        try:
            await self._send({
                "cmd": command,
                "headers": {"req_id": req_id},
                "body": body,
            })
            return await asyncio.wait_for(future, timeout=timeout)
        except asyncio.TimeoutError as error:
            raise TimeoutError(f"等待企业微信 {command} 回执超时") from error
        finally:
            self._pending_requests.pop(req_id, None)
            if not future.done():
                future.cancel()

    async def _reply(self, req_id: str, stream_id: str, content: str, finish: bool) -> None:
        """按企业微信流式回复协议发送全量内容。"""
        await self._send({
            "cmd": "aibot_respond_msg",
            "headers": {"req_id": req_id},
            "body": {"msgtype": "stream", "stream": {
                "id": stream_id, "finish": finish, "content": _limit_message_bytes(content),
            }},
        })

    async def send_markdown(self, wechat_user_id: str, content: str) -> dict[str, Any]:
        """向指定企业微信成员主动发送 Markdown，并等待服务端回执。"""
        if not self.connected or self._ws is None:
            raise RuntimeError("企业微信 Bot 长连接尚未建立")
        if not wechat_user_id.strip():
            raise ValueError("企业微信成员 ID 不能为空")
        message = _limit_message_bytes(content.strip())
        if not message:
            raise ValueError("主动发送内容不能为空")

        return await self._request("aibot_send_msg", {
            "chatid": wechat_user_id.strip(),
            "msgtype": "markdown",
            "markdown": {"content": message},
        }, timeout=15)

    async def upload_image(self, image_path: str | Path) -> dict[str, Any]:
        """分片上传本地图片并返回企业微信临时素材 media_id。"""
        path = Path(image_path).resolve()
        if not path.is_file():
            raise FileNotFoundError(f"图片文件不存在：{path}")
        if path.suffix.lower() not in IMAGE_EXTENSIONS:
            raise ValueError("企业微信 Bot 图片仅支持 PNG、JPG 或 GIF")
        image = path.read_bytes()
        if not 5 <= len(image) <= IMAGE_MAX_BYTES:
            raise ValueError("图片大小必须大于 5 字节且不超过 10 MB")

        total_chunks = math.ceil(len(image) / IMAGE_CHUNK_BYTES)
        if total_chunks > 100:
            raise ValueError("图片分片数量超过企业微信限制")
        initialized = await self._request("aibot_upload_media_init", {
            "type": "image",
            "filename": path.name,
            "total_size": len(image),
            "total_chunks": total_chunks,
            "md5": hashlib.md5(image).hexdigest(),
        })
        upload_id = str((initialized.get("body") or {}).get("upload_id") or "")
        if not upload_id:
            raise RuntimeError("企业微信初始化图片上传时未返回 upload_id")

        for index in range(total_chunks):
            chunk = image[index * IMAGE_CHUNK_BYTES:(index + 1) * IMAGE_CHUNK_BYTES]
            await self._request("aibot_upload_media_chunk", {
                "upload_id": upload_id,
                "chunk_index": index,
                "base64_data": base64.b64encode(chunk).decode("ascii"),
            })

        finished = await self._request("aibot_upload_media_finish", {"upload_id": upload_id})
        media_id = str((finished.get("body") or {}).get("media_id") or "")
        if not media_id:
            raise RuntimeError("企业微信完成图片上传时未返回 media_id")
        return {"media_id": media_id, "filename": path.name, "size_bytes": len(image)}

    async def send_image_media(self, wechat_user_id: str, media_id: str) -> dict[str, Any]:
        """向指定企业微信成员发送已上传的图片临时素材。"""
        if not wechat_user_id.strip() or not media_id.strip():
            raise ValueError("企业微信成员 ID 和图片 media_id 均不能为空")
        return await self._request("aibot_send_msg", {
            "chatid": wechat_user_id.strip(),
            "msgtype": "image",
            "image": {"media_id": media_id.strip()},
        }, timeout=15)

    async def send_image(self, wechat_user_id: str, image_path: str | Path) -> dict[str, Any]:
        """上传图片后主动发送给指定企业微信成员。"""
        uploaded = await self.upload_image(image_path)
        receipt = await self.send_image_media(wechat_user_id, uploaded["media_id"])
        return {**uploaded, "receipt": receipt}

    async def _send_agent_result_images(
        self, wechat_user_id: str, artifacts: list[dict[str, Any]]
    ) -> tuple[list[str], list[str]]:
        """将本轮成功查询的日报、周报或库存告警生成图片并发给当前成员。"""
        sent: list[str] = []
        failed: list[str] = []
        generators = {
            "get_daily_report": ("经营日报", "daily-report-", generate_daily_report_image),
            "get_weekly_report": ("经营周报", "weekly-report-", generate_weekly_report_image),
        }
        for artifact in artifacts:
            tool_name = artifact.get("tool")
            payload = artifact.get("result") or {}
            label = "库存告警" if tool_name == "get_low_stock" else generators.get(tool_name, ("", "", None))[0]
            if not label:
                continue
            image_path: Path | None = None
            try:
                ATTACHMENTS_ROOT.mkdir(parents=True, exist_ok=True)
                prefix = "inventory-alert-"
                if tool_name in generators:
                    label, prefix, generator = generators[tool_name]
                    report = payload.get("report")
                    if not isinstance(report, dict):
                        raise ValueError("报表工具没有返回可生成图片的结构化数据")
                    image_data = report
                    artifact["context_text"] = str(payload.get("markdown") or "")
                else:
                    image_data = await asyncio.to_thread(
                        add_forecast_dates_to_inventory_alerts, payload
                    )
                    generator = generate_inventory_alert_image
                    artifact["context_text"] = _inventory_alert_context(image_data)
                with tempfile.NamedTemporaryFile(
                    prefix=prefix, suffix=".png", dir=ATTACHMENTS_ROOT, delete=False
                ) as image_file:
                    image_path = Path(image_file.name)
                await asyncio.to_thread(generator, image_data, image_path)
                await self.send_image(wechat_user_id, image_path)
                sent.append(label)
            except Exception:
                logger.exception("企业微信 Agent 查询结果图片发送失败，类型=%s", label)
                failed.append(label)
            finally:
                if image_path is not None:
                    try:
                        image_path.unlink(missing_ok=True)
                    except OSError:
                        logger.warning("企业微信临时图片未能清理：%s", image_path)
        return sent, failed

    def _fail_pending_sends(self, reason: str) -> None:
        """长连接中断时及时结束正在等待的主动发送请求。"""
        pending_requests = list(self._pending_requests.values())
        self._pending_requests.clear()
        for future in pending_requests:
            if not future.done():
                future.set_exception(RuntimeError(reason))

    async def _account_for_user(self, wechat_user_id: str) -> dict[str, Any] | None:
        """将企业微信成员 ID 映射到已启用的系统账号。"""
        with connection_scope() as connection:  #判断当前微信用户是否可用bot对话
            row = connection.execute(
                "SELECT * FROM users "
                "WHERE wechat_user_id = ? AND is_active = 1 AND wechat_bot_enabled = 1",
                (wechat_user_id,),
            ).fetchone()
        if row is None:
            return None
        from app.services.authentication import _public_user
        return _public_user(row)

    async def _session_for_user(self, user_id: str, owner_user_id: str) -> str:
        """为已绑定账号的企业微信成员建立永久会话映射。"""
        with connection_scope() as connection:
            row = connection.execute(
                "SELECT session_id FROM wechat_bot_sessions WHERE user_id = ?", (user_id,)
            ).fetchone()
            if row:
                session_id = str(row["session_id"])
                owner = connection.execute(
                    "SELECT owner_user_id FROM agent_sessions WHERE session_id = ?", (session_id,)
                ).fetchone()
                if owner and owner["owner_user_id"] == owner_user_id:
                    return session_id
                if owner and owner["owner_user_id"] is None:
                    connection.execute(
                        "UPDATE agent_sessions SET owner_user_id = ? WHERE session_id = ?",
                        (owner_user_id, session_id),
                    )
                    return session_id
                # 微信绑定更换账号时创建新会话，保留旧账号的历史归属。
                session_id = str(uuid.uuid4())
                connection.execute(
                    "UPDATE wechat_bot_sessions SET session_id = ? WHERE user_id = ?",
                    (session_id, user_id),
                )
                connection.execute(
                    "INSERT INTO agent_sessions (session_id, owner_user_id, title) VALUES (?, ?, '企业微信 Bot 对话')",
                    (session_id, owner_user_id),
                )
                return session_id
            session_id = str(uuid.uuid4())  #若无已有记录返回新建的session_id
            connection.execute(
                "INSERT INTO agent_sessions (session_id, owner_user_id, title) VALUES (?, ?, '企业微信 Bot 对话')",
                (session_id, owner_user_id),
            )
            connection.execute(  #指定用户和相应微信端会话记录的映射，user_id <-> session_id <-> agent_sessions
                "INSERT INTO wechat_bot_sessions (user_id, session_id) VALUES (?, ?)",
                (user_id, session_id),
            )
            return session_id

    async def _handle_callback(self, frame: dict[str, Any]) -> None:
        """限制单聊和允许名单后，调用 Agent 并保存会话。"""
        headers = frame.get("headers") or {}  #从微信前端向后端传输的json(frame)中提取信息
        body = frame.get("body") or {}
        req_id = str(headers.get("req_id") or "")  #请求ID
        sender = body.get("from") or {}  #发送者信息
        user_id = str(sender.get("userid") or body.get("from_userid") or "")  #发送者ID
        chat_type = str(body.get("chattype") or "single")  #聊天方式 单聊/私聊
        msg_type = str(body.get("msgtype") or "")  #消息类型
        question = str((body.get("text") or {}).get("content") or "").strip()  #用户提问的问题
        stream_id = "stream-" + uuid.uuid4().hex[:16]
        if not req_id:
            logger.warning("企业微信回调缺少 req_id，无法回复")
            return
        try:
            if chat_type != "single":
                await self._reply(req_id, stream_id, "当前单人测试接口只接受私聊消息。", True)
                return
            if msg_type != "text" or not question:
                await self._reply(req_id, stream_id, "目前支持文字提问，请直接发送业务问题。", True)
                return

            account = await self._account_for_user(user_id)  #根据微信ID获取系统账号ID
            if account is None:
                logger.warning("拒绝未绑定或未启用 Bot 权限的企业微信成员：%s", user_id or "未知")
                await self._reply(req_id, stream_id, "该企业微信成员尚未绑定已启用 Bot 权限的系统账号，请联系管理员。", True)
                return

            # 尽快确认收到，Agent 完成后用同一 stream_id 覆盖为最终回答。
            await self._reply(req_id, stream_id, "收到，正在查询…", False)
            session_id = await self._session_for_user(user_id, account["user_id"])
            service_token = create_service_session(account["user_id"])
            if service_token is None:
                await self._reply(req_id, stream_id, "系统账号当前不可用，请联系管理员。", True)
                return
            image_artifacts: list[dict[str, Any]] = []

            def capture_image_artifact(
                tool_name: str, arguments: dict[str, Any], tool_result: dict[str, Any]
            ) -> None:
                """仅在当前微信请求中暂存需要生成图片的成功工具结果。"""
                image_artifacts.append({
                    "tool": tool_name,
                    "arguments": dict(arguments),
                    "result": tool_result,
                })

            try:
                async with get_session_lock(session_id):
                    result = await asyncio.wait_for(
                        run_agent(
                            question,
                            get_model_history(session_id, owner_user_id=account["user_id"]),
                            owner_user_id=account["user_id"], user_role=account["role"],
                            user_permissions=account["permissions"],
                            auth_token=service_token,
                            response_channel="wechat",
                            session_id=session_id,
                            on_tool_result=capture_image_artifact,
                        ), timeout=300
                    )
                    if _analysis_without_image_request(question):
                        sent_images, failed_images = [], []
                    else:
                        sent_images, failed_images = await self._send_agent_result_images(
                            user_id, image_artifacts
                        )
                    saved_answer = str(result["answer"])
                    for artifact in image_artifacts:
                        context_text = str(artifact.get("context_text") or "").strip()
                        if context_text and context_text not in saved_answer:
                            saved_answer += f"\n\n{context_text}"
                    if sent_images:
                        saved_answer += f"\n\n【系统已通过企业微信发送本轮{'、'.join(sent_images)}图片；完整文字版内容保留在本会话中。】"
                    save_exchange(
                        session_id, question, saved_answer, result["tools_used"],
                        result.get("steps", []), owner_user_id=account["user_id"],
                    )
            finally:
                delete_login_session(service_token)
            answer = str(result["answer"])
            # 附图或追问时复用本轮 Agent 回答，微信正文只保留简短解读。
            if sent_images or _analysis_without_image_request(question):
                answer = _short_wechat_text(answer) or "暂时无法生成简短分析。"
            if failed_images:
                delivery_note = "；".join(
                    part for part in (
                        f"已发送：{'、'.join(sent_images)}" if sent_images else "",
                        f"图片发送失败：{'、'.join(failed_images)}" if failed_images else "",
                    ) if part
                )
                answer += f"\n\n图片发送情况：{delivery_note}。"
            answer = format_wechat_answer(answer)
            await self._reply(req_id, stream_id, answer, True)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("企业微信 Bot 查询处理失败")
            try:
                await self._reply(req_id, stream_id, "处理这条消息时遇到问题，请稍后重试。", True)
            except Exception:
                logger.exception("企业微信 Bot 错误回复发送失败")


_client = WeChatBotClient()


async def send_subscribed_markdown(
    notification_type: str, content: str
) -> dict[str, Any]:
    """一次读取订阅名单，再逐个发送并把成功推送写入对应 Bot 会话。"""
    from app.services.user_management import list_notification_recipients

    recipients = list_notification_recipients("wechat_bot", notification_type)
    message = _limit_message_bytes(content.strip())
    notification_names = {
        "daily_report": "经营日报",
        "weekly_report": "经营周报",
        "low_stock_alert": "低库存提醒",
        "price_alert": "采购报价提醒",
        "procurement_alert": "采购报价提醒",
        "promotion_alert": "优惠信息",
    }
    notification_name = notification_names.get(notification_type, notification_type)
    result: dict[str, Any] = {
        "channel": "wechat_bot",
        "notification_type": notification_type,
        "total": len(recipients),
        "sent": 0,
        "failed": 0,
        "items": [],
    }
    for recipient in recipients:
        item: dict[str, Any] = {
            "user_id": recipient["user_id"],
            "username": recipient["username"],
            "status": "sent",
        }
        try:
            await _client.send_markdown(str(recipient["wechat_user_id"]), message)
            result["sent"] += 1
            try:
                session_id = await _client._session_for_user(
                    str(recipient["wechat_user_id"]), str(recipient["user_id"])
                )
                system_message = (
                    f"【系统自动推送：{notification_name}】这是一条定时通知，"
                    "不是用户主动提出的问题。请将随后的内容作为本会话上下文，"
                    "以便用户之后可以针对这条通知继续提问。"
                )
                async with get_session_lock(session_id):
                    save_exchange(
                        session_id,
                        system_message,
                        message,
                        [],
                        owner_user_id=str(recipient["user_id"]),
                    )
                item["context_saved"] = True
            except Exception as error:
                item["context_saved"] = False
                item["context_error"] = str(error)[:500]
                logger.exception(
                    "企业微信通知已发送，但写入 Agent 会话失败，用户=%s",
                    recipient["username"],
                )
        except Exception as error:
            item["status"] = "failed"
            item["error"] = str(error)[:500]
            result["failed"] += 1
            logger.warning(
                "企业微信通知发送失败，用户=%s，类型=%s：%s",
                recipient["username"], notification_type, error,
            )
        result["items"].append(item)
    return result


async def send_image(wechat_user_id: str, image_path: str | Path) -> dict[str, Any]:
    """通过企业微信 Bot 主动向单个成员发送本地图片。"""
    return await _client.send_image(wechat_user_id, image_path)


async def send_subscribed_image(
    notification_type: str, image_path: str | Path, context_text: str = "",
    accompanying_text: str = "",
) -> dict[str, Any]:
    """上传图片并向订阅成员发送，可附带文字解读并写入对应会话。"""
    from app.services.user_management import list_notification_recipients

    recipients = list_notification_recipients("wechat_bot", notification_type)
    result: dict[str, Any] = {
        "channel": "wechat_bot",
        "notification_type": notification_type,
        "total": len(recipients),
        "sent": 0,
        "failed": 0,
        "items": [],
    }
    if not recipients:
        return result

    try:
        uploaded = await _client.upload_image(image_path)
    except Exception as error:
        message = str(error)[:500]
        result["failed"] = len(recipients)
        result["items"] = [
            {
                "user_id": recipient["user_id"],
                "username": recipient["username"],
                "status": "failed",
                "error": message,
            }
            for recipient in recipients
        ]
        return result

    image_name = uploaded["filename"]
    for recipient in recipients:
        item: dict[str, Any] = {
            "user_id": recipient["user_id"],
            "username": recipient["username"],
            "status": "sent",
        }
        try:
            await _client.send_image_media(
                str(recipient["wechat_user_id"]), uploaded["media_id"]
            )
            result["sent"] += 1
            if accompanying_text.strip():
                try:
                    await _client.send_markdown(
                        str(recipient["wechat_user_id"]), accompanying_text
                    )
                    item["commentary_sent"] = True
                except Exception as error:
                    item["commentary_sent"] = False
                    item["commentary_error"] = str(error)[:500]
                    logger.warning(
                        "企业微信图片已发送，但 Agent 解读发送失败，用户=%s：%s",
                        recipient["username"], error,
                    )
            try:
                session_id = await _client._session_for_user(
                    str(recipient["wechat_user_id"]), str(recipient["user_id"])
                )
                notification_names = {
                    "daily_report": "经营日报",
                    "weekly_report": "经营周报",
                    "low_stock_alert": "低库存提醒",
                    "price_alert": "采购报价提醒",
                    "procurement_alert": "采购报价提醒",
                    "promotion_alert": "优惠信息",
                }
                notification_name = notification_names.get(notification_type, notification_type)
                system_message = (
                    f"【系统自动推送图片：{notification_name}】系统已向当前用户的企业微信推送一张"
                    f"“{image_name}”图片。这不是用户主动提出的问题。Agent 无法直接读取图片像素或识别图片内容；"
                    "紧随其后的助手消息包含图片对应的文字版业务数据，以及基于这些数据生成的主动解读。"
                    "用户之后询问图片或通知内容时，应依据这份文字和解读回答，不得声称已读取图片。"
                )
                saved_context = context_text.strip() or f"系统推送图片：{image_name}"
                async with get_session_lock(session_id):
                    save_exchange(
                        session_id,
                        system_message,
                        saved_context,
                        [],
                        owner_user_id=str(recipient["user_id"]),
                    )
                item["context_saved"] = True
            except Exception as error:
                item["context_saved"] = False
                item["context_error"] = str(error)[:500]
                logger.exception(
                    "企业微信图片已发送，但写入 Agent 会话失败，用户=%s",
                    recipient["username"],
                )
        except Exception as error:
            item["status"] = "failed"
            item["error"] = str(error)[:500]
            result["failed"] += 1
        result["items"].append(item)
    return result


async def start() -> None:
    """在应用启动时开启智能机器人长连接。"""
    await _client.start()


async def stop() -> None:
    """在应用关闭时释放智能机器人长连接。"""
    await _client.stop()
