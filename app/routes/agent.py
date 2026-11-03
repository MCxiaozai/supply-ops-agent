"""Agent 会话、对话与可复用流程 API。"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from typing import Any, AsyncIterator

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import Response, StreamingResponse

from app.agent.runtime import agent_configuration, agent_tool_definitions, run_agent
from app.agent.sessions import (
    create_session, delete_session, get_model_history, get_session, get_session_lock,
    list_sessions, reorder_sessions, rename_session, search_session_messages, save_exchange,
    save_workflow_execution_message,
)
from app.agent.workflow_store import create_workflow_from_message, delete_workflow, list_workflows, run_saved_workflow
from app.api_models import AgentChatRequest, AgentSessionReorder, AgentSessionUpdate, AgentWorkflowCreate, AgentWorkflowRunRequest
from app.integrations.wechat_bot import status as wechat_bot_status
from app.auth import current_user
from app.agent.tools import tool_names_for_user
from app.agent.email_drafts import cancel_email_draft, confirm_email_draft, list_email_drafts
from app.agent.email_attachments import (
    list_owned_attachments, remove_owned_attachment, save_email_attachment,
)
from app.permissions import has_permission
from app.routes.auth import COOKIE_NAME

router = APIRouter()


@router.get("/agent/status")
def agent_status(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """返回 Agent 配置状态和当前可用工具名称。"""
    configuration = agent_configuration()
    return {
        "configured": configuration["configured"],
        "model": configuration["model"],
        "tools": [tool["function"]["name"] for tool in agent_tool_definitions(user["user_id"], user["role"], user["permissions"])],
    }


@router.get("/agent/wechat-bot/status")
def agent_wechat_bot_status(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """返回企业微信 Bot 的连接配置状态，不泄露凭据或用户标识。"""
    return wechat_bot_status()


@router.get("/agent/workflows")
def agent_list_workflows(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """列出用户从对话中保存的可复用流程。"""
    allowed_tools = tool_names_for_user(user) - {"prepare_email", "save_email_to_mailbox"}
    workflows = [
        workflow for workflow in list_workflows(user["user_id"])
        if all(step.get("tool") in allowed_tools for step in workflow["steps"])
    ]
    return {"total": len(workflows), "items": workflows}


@router.post("/agent/workflows", status_code=201)
def agent_create_workflow(
    workflow: AgentWorkflowCreate, user: dict[str, Any] = Depends(current_user)
) -> dict[str, Any]:
    """从指定的助手回答中提取查询步骤并保存流程。"""
    try:
        return create_workflow_from_message(
            name=workflow.name,
            instruction=workflow.instruction,
            source_session_id=workflow.source_session_id,
            source_message_id=workflow.source_message_id,
            owner_user_id=user["user_id"],
            allowed_tool_names=tool_names_for_user(user) - {"prepare_email", "save_email_to_mailbox"},
        )
    except LookupError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except sqlite3.IntegrityError as error:
        raise HTTPException(status_code=409, detail="该回答已经保存为流程") from error


@router.delete("/agent/workflows/{workflow_id}", status_code=204)
def agent_delete_workflow(workflow_id: str, user: dict[str, Any] = Depends(current_user)) -> Response:
    """删除一条用户自定义流程。"""
    if not delete_workflow(workflow_id, user["user_id"]):
        raise HTTPException(status_code=404, detail="未找到该流程")
    return Response(status_code=204)


@router.post("/agent/workflows/{workflow_id}/run")
async def agent_run_workflow(
    workflow_id: str, payload: AgentWorkflowRunRequest, http_request: Request,
    user: dict[str, Any] = Depends(current_user),
) -> dict[str, Any]:
    """由系统直接执行已保存的只读步骤，并将结构化结果记入当前会话。"""
    owner_user_id = user["user_id"]
    workflow = next(
        (item for item in list_workflows(owner_user_id) if item["workflow_id"] == workflow_id),
        None,
    )
    if workflow is None:
        raise HTTPException(status_code=404, detail="未找到该流程")
    allowed_tools = tool_names_for_user(user) - {"prepare_email", "save_email_to_mailbox"}
    if not workflow["steps"] or any(step.get("tool") not in allowed_tools for step in workflow["steps"]):
        raise HTTPException(status_code=403, detail="当前账号无权执行该流程中的部分查询")

    session_id = payload.session_id
    if session_id is not None and get_session(session_id, owner_user_id) is None:
        raise HTTPException(status_code=404, detail="未找到 Agent 会话")
    lock_id = session_id or f"workflow:{owner_user_id}:{workflow_id}"
    try:
        async with get_session_lock(lock_id):
            result = await run_saved_workflow(
                workflow, payload.arguments,
                auth_token=http_request.cookies.get(COOKIE_NAME),
                allowed_tool_names=allowed_tools,
            )
            if session_id is None:
                session_id = create_session(owner_user_id)["session_id"]
            detailed_steps = result["executed_steps"]
            save_workflow_execution_message(
                session_id, workflow["name"], workflow["instruction"],
                result["tools_used"], detailed_steps, owner_user_id=owner_user_id,
            )
        return {
            "session_id": session_id,
            "workflow": workflow["name"],
            "executed_steps": detailed_steps,
        }
    except LookupError as error:
        raise HTTPException(status_code=404, detail="未找到 Agent 会话") from error


@router.post("/agent/sessions", status_code=201)
def agent_create_session(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """创建并返回一条新的 Agent 对话。"""
    return create_session(user["user_id"])


@router.get("/agent/sessions")
def agent_list_sessions(
    limit: int = Query(default=100, ge=1, le=500),
    user: dict[str, Any] = Depends(current_user),
) -> dict[str, Any]:
    """列出 Agent 对话，置顶会话和手动排序优先。"""
    sessions = list_sessions(limit, user["user_id"])
    return {"total": len(sessions), "items": sessions}


@router.post("/agent/sessions/reorder")
def agent_reorder_sessions(
    payload: AgentSessionReorder, user: dict[str, Any] = Depends(current_user)
) -> dict[str, int]:
    """保存侧栏会话顺序及置顶分组。"""
    return {"updated": reorder_sessions([item.model_dump() for item in payload.items], user["user_id"])}


@router.get("/agent/sessions/search")
def agent_search_sessions(
    q: str = Query(min_length=1, max_length=200),
    limit: int = Query(default=50, ge=1, le=100),
    user: dict[str, Any] = Depends(current_user),
) -> dict[str, Any]:
    """搜索当前用户会话中的消息，并返回会话与命中消息定位信息。"""
    items = search_session_messages(q, user["user_id"], limit)
    return {"total": len(items), "items": items}


@router.get("/agent/sessions/{session_id}")
def agent_get_session(session_id: str, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """读取指定会话及其聊天记录。"""
    session = get_session(session_id, user["user_id"])
    if session is None:
        raise HTTPException(status_code=404, detail="未找到 Agent 会话")
    return session


@router.patch("/agent/sessions/{session_id}")
def agent_rename_session(
    session_id: str, update: AgentSessionUpdate, user: dict[str, Any] = Depends(current_user)
) -> dict[str, Any]:
    """修改会话标题或置顶状态。"""
    session = rename_session(session_id, update.title, pinned=update.pinned, owner_user_id=user["user_id"])
    if session is None:
        raise HTTPException(status_code=404, detail="未找到 Agent 会话")
    return session


@router.delete("/agent/sessions/{session_id}", status_code=204)
def agent_delete_session(session_id: str, user: dict[str, Any] = Depends(current_user)) -> Response:
    """删除指定会话及其本地聊天记录。"""
    if not delete_session(session_id, user["user_id"]):
        raise HTTPException(status_code=404, detail="未找到 Agent 会话")
    return Response(status_code=204)


def _resolve_agent_session(session_id: str | None, owner_user_id: str) -> str:
    """为新聊天创建会话，或确认请求中的会话仍然存在。"""
    if session_id is None:
        return create_session(owner_user_id)["session_id"]
    if get_session(session_id, owner_user_id) is None:
        raise HTTPException(status_code=404, detail="未找到 Agent 会话，请新建对话后重试")
    return session_id


@router.post("/agent/chat")
async def agent_chat(
    request: AgentChatRequest, http_request: Request, user: dict[str, Any] = Depends(current_user)
) -> dict[str, Any]:
    """接收自然语言问题并运行 Agent 工具调用。"""
    owner_user_id = user["user_id"]
    if (request.attachments or request.images) and not has_permission(user, "email", "write"):
        raise HTTPException(status_code=403, detail="当前账号无权添加邮件附件")
    try:
        email_attachments = list_owned_attachments(owner_user_id, request.attachments, "attachment")
        email_images = list_owned_attachments(owner_user_id, request.images, "image")
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    session_id = _resolve_agent_session(request.session_id, owner_user_id)
    try:
        async with get_session_lock(session_id):
            result = await run_agent(
                request.message, get_model_history(session_id, owner_user_id=owner_user_id),
                owner_user_id=owner_user_id,
                session_id=session_id,
                user_role=user["role"], auth_token=http_request.cookies.get(COOKIE_NAME),
                user_permissions=user["permissions"],
                email_attachments=email_attachments,
                email_images=email_images,
            )
            save_exchange(
                session_id, request.message, result["answer"], result["tools_used"],
                result.get("steps", []), owner_user_id=owner_user_id,
            )
        return {**result, "session_id": session_id}
    except RuntimeError as error:
        status_code = 503 if "尚未配置" in str(error) else 502
        raise HTTPException(status_code=status_code, detail=str(error)) from error


@router.post("/agent/chat/stream")
async def agent_chat_stream(
    request: AgentChatRequest, http_request: Request, user: dict[str, Any] = Depends(current_user)
) -> StreamingResponse:
    """以 SSE 推送 Agent 思考和工具调用进度。"""
    owner_user_id = user["user_id"]
    if (request.attachments or request.images) and not has_permission(user, "email", "write"):
        raise HTTPException(status_code=403, detail="当前账号无权添加邮件附件")
    try:
        email_attachments = list_owned_attachments(owner_user_id, request.attachments, "attachment")
        email_images = list_owned_attachments(owner_user_id, request.images, "image")
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    session_id = _resolve_agent_session(request.session_id, owner_user_id)
    events: asyncio.Queue[str | None] = asyncio.Queue()
    step_number = 0
    active_step_id: str | None = None
    active_step_number: int | None = None

    def emit(event_name: str, payload: dict[str, Any]) -> None:
        """将一条 SSE 事件写入本次请求的队列。"""
        data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        events.put_nowait(f"event:{event_name}\ndata:{data}\n\n")

    def on_tool_event(event: dict[str, Any]) -> None:
        """为每个工具事件补充步骤编号后推送给页面。"""
        nonlocal step_number, active_step_id, active_step_number
        if event.get("type") == "tool_start":
            step_number += 1
            active_step_id = f"step-{step_number}"
            active_step_number = step_number
            emit("tool_start", {
                **event, "step_id": active_step_id, "step_number": active_step_number,
            })
        else:
            emit("tool_end", {
                **event, "step_id": active_step_id, "step_number": active_step_number,
            })
            active_step_id = None
            active_step_number = None

    def on_delta(text: str) -> None:
        """把模型生成的文本片段实时推送到聊天页面。"""
        emit("delta", {"text": text})

    def on_status(message: str) -> None:
        """推送模型每一轮的当前处理状态。"""
        emit("thinking", {"message": message})

    def on_reset() -> None:
        """模型改为调用工具时清除尚未定稿的中间文本。"""
        emit("reset", {})

    async def run_request() -> None:
        """在后台执行模型和工具调用，并通过队列回传进度。"""
        emit("start", {"session_id": session_id})
        emit("thinking", {"message": "正在分析问题…"})
        try:
            async with get_session_lock(session_id):
                result = await run_agent(
                    request.message,
                    get_model_history(session_id, owner_user_id=owner_user_id),
                    on_tool_event=on_tool_event,
                    on_delta=on_delta,
                    on_status=on_status,
                    on_reset=on_reset,
                    owner_user_id=owner_user_id,
                    session_id=session_id,
                    user_role=user["role"], auth_token=http_request.cookies.get(COOKIE_NAME),
                    user_permissions=user["permissions"],
                    email_attachments=email_attachments,
                    email_images=email_images,
                )
                save_exchange(
                    session_id, request.message, result["answer"], result["tools_used"],
                    result.get("steps", []), owner_user_id=owner_user_id,
                )
            emit("done", {**result, "session_id": session_id})
        except RuntimeError as error:
            emit("error", {"message": str(error)})
        except Exception:
            emit("error", {"message": "Agent 执行失败，请检查服务日志和配置。"})
        finally:
            events.put_nowait(None)

    async def event_stream():
        """持续读取进度事件，结束后关闭响应流。"""
        task = asyncio.create_task(run_request())
        try:
            while True:
                event = await events.get()
                if event is None:
                    break
                yield event
        finally:
            if not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                # 新对话尚未完成首轮时被用户停止，清理空会话，避免留下空白历史卡片。
                if request.session_id is None:
                    delete_session(session_id, owner_user_id)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/agent/email-attachments", status_code=201)
async def agent_upload_email_attachment(
    file: UploadFile = File(...), user: dict[str, Any] = Depends(current_user)
) -> dict[str, Any]:
    """上传一个供邮件草稿使用的附件。"""
    if not has_permission(user, "email", "write"):
        raise HTTPException(status_code=403, detail="当前账号无邮件发送权限")
    try:
        return await save_email_attachment(user["user_id"], file, "attachment")
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    finally:
        await file.close()


@router.post("/agent/email-images", status_code=201)
async def agent_upload_email_image(
    file: UploadFile = File(...), user: dict[str, Any] = Depends(current_user)
) -> dict[str, Any]:
    """上传一个供邮件正文插图或作为普通附件的图片。"""
    if not has_permission(user, "email", "write"):
        raise HTTPException(status_code=403, detail="当前账号无邮件发送权限")
    try:
        return await save_email_attachment(user["user_id"], file, "image")
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    finally:
        await file.close()


@router.delete("/agent/email-attachments/{attachment_id}", status_code=204)
def agent_delete_email_attachment(
    attachment_id: str, user: dict[str, Any] = Depends(current_user)
) -> Response:
    """移除当前用户尚未放入邮件草稿的附件。"""
    if not has_permission(user, "email", "write"):
        raise HTTPException(status_code=403, detail="当前账号无邮件附件管理权限")
    if not remove_owned_attachment(user["user_id"], attachment_id):
        raise HTTPException(status_code=404, detail="未找到可移除的附件")
    return Response(status_code=204)


@router.get("/agent/sessions/{session_id}/email-drafts")
def agent_list_email_drafts(
    session_id: str, user: dict[str, Any] = Depends(current_user)
) -> dict[str, Any]:
    """返回当前用户在指定会话中可见的邮件草稿和投递状态。"""
    if not (has_permission(user, "email", "read") or has_permission(user, "email", "write")):
        raise HTTPException(status_code=403, detail="当前账号无权查看邮件草稿")
    if get_session(session_id, user["user_id"]) is None:
        raise HTTPException(status_code=404, detail="未找到 Agent 会话")
    items = list_email_drafts(user["user_id"], session_id)
    return {"total": len(items), "items": items}


@router.post("/agent/email-drafts/{draft_id}/confirm")
async def agent_confirm_email_draft(
    draft_id: str, user: dict[str, Any] = Depends(current_user)
) -> dict[str, Any]:
    """在用户明确点击确认后才调用邮件 MCP。"""
    if not has_permission(user, "email", "write"):
        raise HTTPException(status_code=403, detail="当前账号无邮件发送权限")
    try:
        return await confirm_email_draft(draft_id, user["user_id"])
    except LookupError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


@router.post("/agent/email-drafts/{draft_id}/cancel")
def agent_cancel_email_draft(
    draft_id: str, user: dict[str, Any] = Depends(current_user)
) -> dict[str, Any]:
    """取消当前用户尚未发送的邮件草稿。"""
    if not has_permission(user, "email", "write"):
        raise HTTPException(status_code=403, detail="当前账号无邮件发送权限")
    try:
        return cancel_email_draft(draft_id, user["user_id"])
    except LookupError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error

