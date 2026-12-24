"""使用 OpenAI 兼容接口运行只读业务 Agent。"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from typing import Any, Callable

import httpx

from app.agent.tools import (
    TOOL_REGISTRY, compact_tool_result, execute_read_tool, summarize_tool_result,
    tool_definitions, tool_names_for_user,
)
from app.agent.prompts import AGENT_INSTRUCTIONS, build_system_prompt
from app.agent.workflow_store import (
    list_workflows, local_today, normalize_date_ranges, resolve_date_ranges,
    resolve_input_bindings, run_saved_workflow, workflow_parameters,
)
from app.agent.email_drafts import create_email_draft, save_email_to_mailbox
from app.agent.email_attachments import remove_owned_attachment


logger = logging.getLogger(__name__)


def agent_configuration() -> dict[str, Any]:
    """读取模型配置，并仅返回是否配置等非敏感信息。"""
    return {
        "configured": bool(os.getenv("AGENT_LLM_API_KEY") and os.getenv("AGENT_MODEL")),
        "model": os.getenv("AGENT_MODEL") or None,
        "base_url": os.getenv("AGENT_LLM_BASE_URL", "https://api.openai.com/v1").rstrip("/"),
        "api_base_url": os.getenv("SUPPLY_API_BASE_URL", "http://127.0.0.1:9000").rstrip("/"),
    }


def workflow_tool_name(workflow_id: str) -> str:
    """将流程 UUID 转换为模型工具可用的稳定名称。"""
    return "run_workflow_" + workflow_id.replace("-", "")


def _visible_tool_arguments(tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """隐藏邮件正文和地址，只在步骤状态中显示必要摘要。"""
    if tool_name not in {"prepare_email", "save_email_to_mailbox"}:
        return arguments
    return {
        "发件身份": "系统邮箱" if arguments.get("sender_role") == "system" else "个人邮箱",
        "邮件类型": "推广" if arguments.get("email_type") == "promotion" else "业务",
        "收件人数": len(arguments.get("recipients") or []),
        "抄送人数": len(arguments.get("cc_recipients") or []),
        "主题": str(arguments.get("subject") or "")[:80],
        "附件数": len(arguments.get("attachments") or []),
        "正文图片数": len(arguments.get("images") or []),
    }


def agent_tool_definitions(
    owner_user_id: str | None = None, user_role: str = "internal",
    user_permissions: dict[str, Any] | None = None,
    response_channel: str = "web",
) -> list[dict[str, Any]]:
    """向模型提供获准业务工具，以及动态生成的只读用户流程工具。"""
    allowed_tools = tool_names_for_user({"role": user_role, "permissions": user_permissions})
    if response_channel != "web":
        allowed_tools.discard("prepare_email")
        allowed_tools.discard("save_email_to_mailbox")
        allowed_tools.discard("lookup_email_recipients")
    definitions = tool_definitions(allowed_tools)
    workflow_allowed_tools = allowed_tools - {"prepare_email", "save_email_to_mailbox"}
    for workflow in list_workflows(owner_user_id):
        if any(step.get("tool") not in workflow_allowed_tools for step in workflow["steps"]):
            continue
        definitions.append(
            {
                "type": "function",
                "function": {
                    "name": workflow_tool_name(workflow["workflow_id"]),
                    "description": (
                        f"执行用户保存的查询流程「{workflow['name']}」。"
                        f"流程目标为：{workflow['instruction']}。"
                        f"记录的查询步骤依次为：{'、'.join(workflow['tool_names'])}。"
                        "结合用户本轮提供的信息填写参数；同名参数按 step_步骤序号_参数名 区分。"
                        "流程中已保存的步骤输出映射由后端自动解析；后端将按保存顺序执行这些只读查询。"
                    )[:1000],
                    "parameters": {
                        "type": "object",
                        "properties": workflow_parameters(workflow),
                        "additionalProperties": False,
                    },
                },
            }
        )
    for definition in definitions:
        function = definition.get("function") or {}
        name = function.get("name", "")
        if name not in workflow_allowed_tools or name not in TOOL_REGISTRY:
            continue
        parameter_names = list(TOOL_REGISTRY[name]["parameters"])
        function["parameters"]["properties"]["_input_bindings"] = {
            "type": "array",
            "description": (
                "仅当本步骤某参数的值取自本轮先前已返回的工具结果时填写。"
                "from_step 按本轮实际执行的查询步骤从 1 开始计数，已保存流程内部步骤也逐项计数；"
                "来源步骤必须已完成，path 使用结果 JSON 字段路径，例如 items[0].sku；"
                "用户直接提供或独立查询的参数不要设置来源。"
            ),
            "items": {
                "type": "object",
                "properties": {
                    "parameter": {"type": "string", "enum": parameter_names},
                    "from_step": {"type": "integer", "minimum": 1},
                    "path": {"type": "string"},
                },
                "required": ["parameter", "from_step", "path"],
                "additionalProperties": False,
            },
        }
        parameters = TOOL_REGISTRY[name]["parameters"]
        if "start_date" in parameters and "end_date" in parameters:
            function["parameters"]["properties"]["_date_ranges"] = {
                "type": "array",
                "description": (
                    "声明本次查询日期范围的语义，便于保存工作流时正确复用。"
                    "明确日期范围用 absolute；最近 N 天等相对范围用 relative，并设置天数。"
                ),
                "items": {
                    "type": "object",
                    "properties": {
                        "start_parameter": {"type": "string", "enum": ["start_date"]},
                        "end_parameter": {"type": "string", "enum": ["end_date"]},
                        "mode": {"type": "string", "enum": ["absolute", "relative"]},
                        "days": {"type": "integer", "minimum": 1, "maximum": 3650},
                        "end_offset_days": {
                            "type": "integer", "minimum": 0, "maximum": 3650,
                            "description": "结束日距今天的天数；0 表示今天，1 表示昨天。",
                        },
                    },
                    "required": ["start_parameter", "end_parameter", "mode"],
                    "additionalProperties": False,
                },
            }
    return definitions


async def run_agent(
    message: str,
    history: list[dict[str, str]],
    on_tool_event: Callable[[dict[str, Any]], None] | None = None,
    on_delta: Callable[[str], None] | None = None,
    on_status: Callable[[str], None] | None = None,
    on_reset: Callable[[], None] | None = None,
    on_tool_result: Callable[[str, dict[str, Any], dict[str, Any]], None] | None = None,
    owner_user_id: str | None = None,
    user_role: str = "internal",
    user_permissions: dict[str, Any] | None = None,
    auth_token: str | None = None,
    response_channel: str = "web",
    session_id: str | None = None,
    email_attachments: list[dict[str, Any]] | None = None,
    email_images: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """运行多轮函数调用，并按当前用户权限执行业务工具。"""
    configuration = agent_configuration()
    api_key = os.getenv("AGENT_LLM_API_KEY", "")
    model = os.getenv("AGENT_MODEL", "")
    if not api_key or not model:
        raise RuntimeError("尚未配置 AGENT_LLM_API_KEY 和 AGENT_MODEL")

    permission_user = {"role": user_role, "permissions": user_permissions}
    allowed_tools = tool_names_for_user(permission_user)
    if response_channel != "web":
        allowed_tools.discard("prepare_email")
        allowed_tools.discard("save_email_to_mailbox")
        allowed_tools.discard("lookup_email_recipients")
    workflow_allowed_tools = allowed_tools - {"prepare_email", "save_email_to_mailbox"}
    visible_workflows = [
        item for item in list_workflows(owner_user_id)
        if all(step.get("tool") in workflow_allowed_tools for step in item["steps"])
    ]
    workflows = {
        workflow_tool_name(item["workflow_id"]): item
        for item in visible_workflows
    }
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": build_system_prompt(
            list(workflows.values()), user_role, user_permissions, response_channel
        )}
    ]
    messages.extend(history)
    attachment_note = ""
    if email_attachments or email_images:
        file_list = "、".join(
            f"{item['attachment_id']}（{item['original_name']}）" for item in email_attachments or []
        ) or "无"
        image_list = "、".join(
            f"{item['attachment_id']}（{item['original_name']}）" for item in email_images or []
        ) or "无"
        attachment_note = (
            f"\n\n[本轮可用于邮件的普通文件：{file_list}；图片：{image_list}。"
            "根据用户说明选择正文插图或普通附件；图片内容未被识别。]"
        )
    messages.append({"role": "user", "content": message + attachment_note})
    # 报表邮件必须先取报表数据，再生成邮件草稿，不能走单工具日报捷径。
    email_report_requested = bool(
        re.search(r"日报|周报", message)
        and re.search(r"邮件|邮箱|草稿", message)
        and re.search(r"发|发送|保存|存入|存到", message)
    )
    executed_tools: list[str] = []
    executed_steps: list[dict[str, Any]] = []
    execution_results: list[Any] = []
    fixed_report_markdown: str | None = None
    tool_definitions = agent_tool_definitions(owner_user_id, user_role, user_permissions, response_channel)
    request_url = f"{configuration['base_url']}/chat/completions"

    async with httpx.AsyncClient(timeout=60.0) as client:
        for round_index in range(5):
            if on_status is not None:
                on_status(f"正在分析第 {round_index + 1} 步…")
            try:
                request_body = {
                    "model": model,
                    "messages": messages,
                    "tools": tool_definitions,
                    "tool_choice": "auto",
                    "parallel_tool_calls": not email_report_requested,
                }
                if on_delta is None:
                    response = await client.post(
                        request_url,
                        headers={"Authorization": f"Bearer {api_key}"},
                        json=request_body,
                    )
                    if response.is_error:
                        raise RuntimeError(f"模型服务返回 {response.status_code}：{response.text[:500]}")
                    choices = response.json().get("choices") or []
                    assistant_message = (choices[0].get("message") or {}) if choices else {}
                else:
                    assistant_message = await _stream_completion(
                        client, request_url, api_key, request_body, on_delta
                    )
            except httpx.HTTPError as error:
                raise RuntimeError("无法连接模型服务，请检查地址、网络和证书配置") from error
            except ValueError as error:
                raise RuntimeError("模型服务返回的内容不是有效 JSON") from error
            if not assistant_message:
                raise RuntimeError("模型服务未返回可用回答")
            tool_calls = assistant_message.get("tool_calls") or []
            if tool_calls and on_reset is not None:
                on_reset()
            messages.append(assistant_message)
            if not tool_calls:
                return {
                    "answer": assistant_message.get("content") or "我暂时无法生成回答。",
                    "tools_used": executed_tools,
                    "steps": executed_steps,
                }

            visible_result_count = len(execution_results)
            for tool_call in tool_calls:
                result_count_before_call = len(execution_results)
                function = tool_call.get("function") or {}
                tool_name = function.get("name", "")
                try:
                    arguments = json.loads(function.get("arguments") or "{}")
                    if not isinstance(arguments, dict):
                        raise ValueError("工具参数必须为 JSON 对象")
                    if tool_name in workflows:
                        result = await run_saved_workflow(
                            workflows[tool_name], arguments, on_tool_event,
                            auth_token=auth_token, allowed_tool_names=workflow_allowed_tools,
                        )
                        tool_content = compact_tool_result(result)
                        executed_tools.extend(result["tools_used"])
                        workflow_steps = result.get("executed_steps", [])
                        output_offset = len(execution_results)
                        # 流程内部的来源序号要换算成本轮完整执行序号，便于后续保存组合流程。
                        for workflow_step in workflow_steps:
                            bindings = workflow_step.get("input_bindings") or {}
                            binding_items = bindings if isinstance(bindings, list) else (
                                bindings.values() if isinstance(bindings, dict) else []
                            )
                            for binding in binding_items:
                                if isinstance(binding, dict) and isinstance(binding.get("from_step"), int):
                                    binding["from_step"] += output_offset
                        executed_steps.extend(workflow_steps)
                        execution_results.extend(
                            item.get("result") if "result" in item else None
                            for item in result.get("steps", [])
                        )
                    else:
                        if tool_name not in allowed_tools:
                            raise PermissionError("当前账号无权调用此 Agent 工具")
                        input_bindings = arguments.pop("_input_bindings", [])
                        date_ranges = arguments.pop("_date_ranges", [])
                        if on_tool_event is not None:
                            on_tool_event({
                                "type": "tool_start", "name": tool_name,
                                "arguments": _visible_tool_arguments(tool_name, arguments),
                            })
                        started_at = time.perf_counter()
                        try:
                            if input_bindings:
                                if tool_name not in TOOL_REGISTRY:
                                    raise ValueError("此工具不支持步骤结果变量")
                                arguments, input_bindings = resolve_input_bindings(
                                    arguments, input_bindings,
                                    execution_results[:visible_result_count],
                                    TOOL_REGISTRY[tool_name]["parameters"],
                                )
                            if date_ranges:
                                if tool_name not in TOOL_REGISTRY:
                                    raise ValueError("此工具不支持日期范围规则")
                                date_ranges = normalize_date_ranges(
                                    date_ranges, TOOL_REGISTRY[tool_name]["parameters"],
                                )
                                bound_parameters = set(input_bindings)
                                if any(
                                    bound_parameters & {rule["start_parameter"], rule["end_parameter"]}
                                    for rule in date_ranges
                                ):
                                    raise ValueError("日期范围不能同时使用步骤结果映射和相对日期规则")
                                arguments = resolve_date_ranges(arguments, date_ranges, today=local_today())
                            if tool_name in {"prepare_email", "save_email_to_mailbox"}:
                                if not owner_user_id or not session_id:
                                    raise ValueError("无法确定邮件草稿所属用户或会话")
                                uploaded_files = {
                                    item["attachment_id"]: item
                                    for item in [*(email_attachments or []), *(email_images or [])]
                                }
                                uploaded_images = {
                                    item["attachment_id"]: item for item in email_images or []
                                }
                                selected_attachment_ids = arguments.get("attachments") or []
                                selected_image_ids = arguments.get("images") or []
                                if set(selected_attachment_ids) & set(selected_image_ids):
                                    raise ValueError("同一图片不能同时作为正文插图和普通附件")
                                if any(item not in uploaded_files for item in selected_attachment_ids):
                                    raise ValueError("邮件附件编号不属于本轮上传文件")
                                if any(item not in uploaded_images for item in selected_image_ids):
                                    raise ValueError("正文图片编号不属于本轮上传图片")
                                email_arguments = {
                                    "owner_user_id": owner_user_id,
                                    "sender_role": arguments.get("sender_role", "system"),
                                    "email_type": arguments.get("email_type", "business"),
                                    "promotion_skus": arguments.get("promotion_skus"),
                                    "recipients": arguments.get("recipients", []),
                                    "cc_recipients": arguments.get("cc_recipients"),
                                    "subject": arguments.get("subject", ""),
                                    "body": arguments.get("body", ""),
                                    "attachments": [uploaded_files[item] for item in selected_attachment_ids],
                                    "images": [uploaded_images[item] for item in selected_image_ids],
                                    "links": arguments.get("links"),
                                }
                                if tool_name == "prepare_email":
                                    result = {
                                        "email_draft": create_email_draft(
                                            session_id=session_id,
                                            **email_arguments,
                                        )
                                    }
                                    summary = "邮件草稿已准备，等待用户核对并确认发送"
                                else:
                                    result = await save_email_to_mailbox(**email_arguments)
                                    for item in [*email_arguments["attachments"], *email_arguments["images"]]:
                                        try:
                                            remove_owned_attachment(owner_user_id, item["attachment_id"])
                                        except Exception:
                                            logger.warning("邮箱草稿已保存，但临时附件清理失败：%s", item["attachment_id"])
                                    summary = "邮件已保存到邮箱草稿箱，尚未发送，可在邮箱中继续编辑"
                            else:
                                result = await execute_read_tool(tool_name, arguments, auth_token)
                                summary = summarize_tool_result(result)
                                if (
                                    on_tool_result is not None
                                    and tool_name in {"get_daily_report", "get_weekly_report", "get_low_stock"}
                                    and isinstance(result, dict)
                                ):
                                    on_tool_result(tool_name, arguments, result)
                            success = True
                            executed_tools.append(tool_name)
                            if tool_name in {"get_daily_report", "get_weekly_report"} and isinstance(result, dict):
                                markdown = result.get("markdown")
                                if isinstance(markdown, str) and markdown.strip():
                                    fixed_report_markdown = markdown
                        except Exception as error:
                            result = {"error": str(error)}
                            success = False
                            summary = f"失败：{error}"
                        duration_ms = int((time.perf_counter() - started_at) * 1000)
                        executed_steps.append({
                            "tool": tool_name, "arguments": _visible_tool_arguments(tool_name, arguments), "ok": success,
                            "summary": summary, "duration_ms": duration_ms,
                            "input_bindings": input_bindings,
                            "date_ranges": date_ranges,
                            "email_draft": (result.get("email_draft") if success and isinstance(result, dict) else None),
                        })
                        execution_results.append(result if success else None)
                        if on_tool_event is not None:
                            on_tool_event({
                                "type": "tool_end", "name": tool_name, "success": success,
                                "summary": summary, "duration_ms": duration_ms,
                                "email_draft": (result.get("email_draft") if success and isinstance(result, dict) else None),
                                "consumed_attachment_ids": (
                                    [*selected_attachment_ids, *selected_image_ids]
                                    if tool_name == "save_email_to_mailbox" and success else []
                                ),
                            })
                        tool_content = compact_tool_result(result)
                except Exception as error:
                    tool_content = compact_tool_result({"error": str(error)})
                    if len(execution_results) == result_count_before_call:
                        execution_results.append(None)
                        executed_steps.append({
                            "tool": tool_name,
                            "arguments": _visible_tool_arguments(
                                tool_name, arguments if isinstance(arguments, dict) else {}
                            ),
                            "input_bindings": [],
                            "date_ranges": [],
                            "ok": False,
                            "summary": f"失败：{error}",
                            "duration_ms": 0,
                        })
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tool_call.get("id", ""),
                        "content": tool_content,
                    }
                )

            # 单独生成日报或周报时直接展示业务层模板，避免模型改写表格或统计口径。
            if (
                fixed_report_markdown
                and response_channel != "wechat"
                and not email_report_requested
                and len(executed_steps) == 1
                and executed_steps[0].get("tool") in {"get_daily_report", "get_weekly_report"}
                and executed_steps[0].get("ok") is True
            ):
                if on_delta is not None:
                    on_delta(fixed_report_markdown)
                return {
                    "answer": fixed_report_markdown,
                    "tools_used": executed_tools,
                    "steps": executed_steps,
                }

    return {
        "answer": "我已查询到部分数据，但本轮工具调用次数达到上限。请缩小问题范围后再试。",
        "tools_used": executed_tools,
        "steps": executed_steps,
    }


async def _stream_completion(
    client: httpx.AsyncClient,
    request_url: str,
    api_key: str,
    request_body: dict[str, Any],
    on_delta: Callable[[str], None],
) -> dict[str, Any]:
    """读取 OpenAI 兼容 SSE，并逐段转发文本、拼接工具调用参数。"""
    body = {**request_body, "stream": True}
    text_parts: list[str] = []
    tool_calls: dict[int, dict[str, Any]] = {}
    async with client.stream(
        "POST", request_url,
        headers={"Authorization": f"Bearer {api_key}"},
        json=body,
    ) as response:
        if response.is_error:
            details = (await response.aread()).decode("utf-8", errors="replace")
            raise RuntimeError(f"模型服务返回 {response.status_code}：{details[:500]}")
        async for line in response.aiter_lines():
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            try:
                chunk = json.loads(data)
            except ValueError:
                continue
            if chunk.get("error"):
                raise RuntimeError(str(chunk["error"].get("message") or "模型流返回错误"))
            choices = chunk.get("choices") or []
            if not choices:
                continue
            delta = choices[0].get("delta") or {}
            content = delta.get("content")
            if isinstance(content, str) and content:
                text_parts.append(content)
                on_delta(content)
            for item in delta.get("tool_calls") or []:
                index = item.get("index", 0)
                target = tool_calls.setdefault(index, {"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
                if item.get("id"):
                    target["id"] = item["id"]
                function = item.get("function") or {}
                target["function"]["name"] += function.get("name") or ""
                target["function"]["arguments"] += function.get("arguments") or ""
    return {
        "role": "assistant",
        "content": "".join(text_parts) or None,
        **({"tool_calls": [tool_calls[i] for i in sorted(tool_calls)]} if tool_calls else {}),
    }
