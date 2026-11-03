"""通过 HTTP MCP 调用常驻的本机 RPA 邮件服务。"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from pathlib import Path
from typing import Any

import httpx
from dotenv import load_dotenv


PROJECT_ROOT = Path(__file__).resolve().parents[3]
load_dotenv(PROJECT_ROOT / ".env")
MCP_URL = os.getenv("RPA_MCP_URL", "http://127.0.0.1:9010/mcp").rstrip("/")
logger = logging.getLogger("supply.rpa_mail_client")


class _MCPHttpClient:
    """处理 stateless Streamable HTTP MCP 的最小客户端。"""

    def __init__(self) -> None:
        self._request_id = 0
        self._client = httpx.AsyncClient(
            timeout=30,
            trust_env=False,
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
            },
        )

    async def close(self) -> None:
        """关闭 HTTP 连接池。"""
        await self._client.aclose()

    async def _post(self, message: dict[str, Any], timeout: float | None = None) -> dict[str, Any]:
        """发送 JSON-RPC 消息并读取 MCP JSON 响应。"""
        try:
            response = await self._client.post(MCP_URL, json=message, timeout=timeout)
        except httpx.HTTPError as error:
            raise RuntimeError(f"无法连接 RPA MCP 服务（{MCP_URL}）：{error}") from error
        if response.is_error:
            raise RuntimeError(f"RPA MCP 服务返回 HTTP {response.status_code}：{response.text[:300]}")
        if not response.content:
            return {}
        try:
            payload = response.json()
        except ValueError as error:
            raise RuntimeError("RPA MCP 服务返回的内容不是 JSON") from error
        if not isinstance(payload, dict):
            raise RuntimeError("RPA MCP 服务返回了无效响应")
        return payload

    async def rpc(self, method: str, params: dict[str, Any] | None = None) -> Any:
        """执行一次带请求编号的 JSON-RPC 调用。"""
        self._request_id += 1
        message: dict[str, Any] = {
            "jsonrpc": "2.0",
            "id": self._request_id,
            "method": method,
        }
        if params is not None:
            message["params"] = params
        payload = await self._post(message)
        if payload.get("error"):
            error = payload["error"]
            detail = error.get("message") if isinstance(error, dict) else str(error)
            raise RuntimeError(f"MCP 调用失败：{detail}")
        if "result" not in payload:
            raise RuntimeError("RPA MCP 响应缺少 result")
        return payload["result"]

    async def initialize(self) -> None:
        """完成 MCP 初始化；stateless 服务无需保留会话编号。"""
        try:
            await self.rpc(
                "initialize",
                {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "supply-agent", "version": "1.0"},
                },
            )
            await self._post(
                {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}
            )
        except RuntimeError as error:
            # 部分 stateless MCP 服务不保留初始化状态，工具调用仍可独立执行。
            logger.debug("RPA MCP 初始化响应未生效：%s", error)

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        """调用工具并解析结构化结果或 JSON 文本结果。"""
        result = await self.rpc("tools/call", {"name": name, "arguments": arguments})
        if not isinstance(result, dict):
            return result
        if result.get("isError"):
            raise RuntimeError(f"RPA MCP 工具 {name} 执行失败")
        structured = result.get("structuredContent")
        if structured not in (None, {}, []):
            return structured
        texts = [
            item.get("text", "")
            for item in result.get("content", [])
            if isinstance(item, dict) and item.get("type") == "text"
        ]
        text = "\n".join(texts).strip()
        if not text:
            return {}
        try:
            return json.loads(text)
        except ValueError:
            return text


async def call_email_tool(
    arguments: dict[str, Any], *, tool_name: str = "send_email"
) -> dict[str, Any]:
    """提交发送或保存草稿任务到常驻 MCP 队列并轮询结果。"""
    timeout_seconds = max(60, int(os.getenv("RPA_MAIL_TIMEOUT_SECONDS", "600")))
    client = _MCPHttpClient()
    try:
        await client.initialize()
        submitted = await client.call_tool(tool_name, arguments)
        if not isinstance(submitted, dict):
            raise RuntimeError("RPA MCP 没有返回邮件任务信息")
        if not submitted.get("success"):
            return submitted
        task_id = str(submitted.get("task_id") or "")
        if not task_id:
            raise RuntimeError("RPA MCP 未返回邮件任务编号")

        queue_position = max(1, int(submitted.get("queue_position") or 1))
        deadline = time.monotonic() + timeout_seconds * queue_position + 30
        while time.monotonic() < deadline:
            task = await client.call_tool("get_email_task", {"task_id": task_id})
            if not isinstance(task, dict):
                raise RuntimeError("RPA MCP 返回了无效的任务状态")
            status = task.get("status")
            if status in {"success", "saved", "failed", "unknown"}:
                result = task.get("result") if isinstance(task.get("result"), dict) else {}
                result = dict(result)
                result["success"] = status in {"success", "saved"}
                result["status"] = status
                result["task_id"] = task_id
                if status not in {"success", "saved"}:
                    result["error"] = task.get("error") or result.get("error") or "邮件任务未成功完成"
                return result
            await asyncio.sleep(2)

        return {
            "success": False,
            "status": "unknown",
            "task_id": task_id,
            "error": (
                "等待邮箱草稿保存超时；请先检查邮箱草稿箱，不要直接重复保存。"
                if tool_name == "save_email_draft" else
                "等待邮件发送超时；请查询任务状态并核对邮箱已发送记录，不要直接重试。"
            ),
        }
    finally:
        await client.close()


async def call_email_bind_tool(account: str) -> dict[str, Any]:
    """启动邮箱登录任务，并等待用户在可见浏览器中完成登录。"""
    timeout_seconds = max(180, int(os.getenv("RPA_MAIL_BIND_TIMEOUT_SECONDS", "180")))
    client = _MCPHttpClient()
    try:
        await client.initialize()
        submitted = await client.call_tool("bind_email", {"account": account})
        if not isinstance(submitted, dict):
            raise RuntimeError("RPA MCP 没有返回邮箱绑定任务信息")
        if not submitted.get("success"):
            return submitted
        task_id = str(submitted.get("task_id") or "")
        if not task_id:
            raise RuntimeError("RPA MCP 未返回绑定任务编号")

        queue_position = max(1, int(submitted.get("queue_position") or 1))
        deadline = time.monotonic() + timeout_seconds * queue_position + 30
        while time.monotonic() < deadline:
            task = await client.call_tool("get_email_task", {"task_id": task_id})
            if not isinstance(task, dict):
                raise RuntimeError("RPA MCP 返回了无效的绑定任务状态")
            status = task.get("status")
            if status in {"success", "failed", "unknown"}:
                result = task.get("result") if isinstance(task.get("result"), dict) else {}
                response = dict(result)
                response["success"] = status == "success"
                response["status"] = status
                response["task_id"] = task_id
                if status != "success":
                    response["error"] = task.get("error") or response.get("error") or "邮箱绑定失败"
                return response
            await asyncio.sleep(2)

        return {
            "success": False,
            "status": "unknown",
            "task_id": task_id,
            "error": "等待邮箱登录超时；请确认浏览器中已完成登录，再重新发起绑定。",
        }
    finally:
        await client.close()
