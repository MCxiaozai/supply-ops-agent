"""管理员维护用户档案的 API。"""

from __future__ import annotations

import sqlite3
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from app.auth import current_user, require_admin_role
from app.permissions import has_permission
from app.api_models import (
    NotificationSubscriptionsUpdate,
    UserCreate,
    UserPasswordReset,
    UserProfileUpdate,
    UserUpdate,
)
from app.services.user_management import (
    create_user,
    list_notification_recipients,
    list_notification_subscriptions,
    list_users,
    replace_notification_subscriptions,
    reset_password,
    update_own_profile,
    update_user,
)
from app.agent.email_drafts import get_user_email_address, mark_user_personal_email_bound
from app.integrations.rpa_mail.mcp_client import call_email_bind_tool

router = APIRouter(prefix="/users", tags=["用户管理"], dependencies=[Depends(require_admin_role)])
personal_router = APIRouter(prefix="/subscriptions", tags=["个人通知订阅"])
profile_router = APIRouter(prefix="/profile", tags=["个人资料"])


@profile_router.patch("/me")
def patch_my_profile(
    update: UserProfileUpdate,
    user: dict[str, Any] = Depends(current_user),
) -> dict[str, Any]:
    """只允许当前登录用户更新自己的基本联系资料。"""
    try:
        profile = update_own_profile(
            str(user["user_id"]), update.model_dump(exclude_unset=True)
        )
    except sqlite3.IntegrityError as error:
        raise HTTPException(status_code=409, detail="邮箱或企业微信 ID 已被其他账号使用") from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    if profile is None:
        raise HTTPException(status_code=404, detail="当前账号不存在或没有可更新的资料")
    return {"user": profile}


@router.get("")
def get_users() -> dict[str, Any]:
    """列出用户档案，不返回密码摘要。"""
    items = list_users()
    return {"total": len(items), "items": items}


@router.get("/subscription-recipients")
def get_notification_recipients(
    channel: Literal["wechat_bot", "email"] = Query(...),
    notification_type: Literal[
        "daily_report", "weekly_report", "low_stock_alert", "procurement_alert", "promotion_alert",
    ] = Query(...),
) -> dict[str, Any]:
    """按渠道与通知类型读取可实际投递的订阅用户。"""
    items = list_notification_recipients(channel, notification_type)
    return {
        "channel": channel,
        "notification_type": notification_type,
        "total": len(items),
        "items": items,
    }


@router.get("/{user_id}/subscriptions")
def get_user_subscriptions(user_id: str) -> dict[str, Any]:
    """读取用户的通知渠道订阅设置。"""
    items = list_notification_subscriptions(user_id)
    if items is None:
        raise HTTPException(status_code=404, detail="未找到该用户")
    return {"items": items}


@router.put("/{user_id}/subscriptions")
def put_user_subscriptions(
    user_id: str, update: NotificationSubscriptionsUpdate
) -> dict[str, Any]:
    """批量保存用户的通知渠道订阅设置。"""
    items = replace_notification_subscriptions(
        user_id, [item.model_dump() for item in update.items]
    )
    if items is None:
        raise HTTPException(status_code=404, detail="未找到该用户")
    return {"items": items}


@personal_router.get("/me")
def get_my_subscriptions(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """读取当前登录用户自己的通知订阅；外部用户仅返回优惠订阅。"""
    items = list_notification_subscriptions(user["user_id"])
    if user.get("role") == "external":
        items = [item for item in items or [] if item["notification_type"] == "promotion_alert"]
    return {"items": items or []}


@personal_router.put("/me")
def put_my_subscriptions(
    update: NotificationSubscriptionsUpdate,
    user: dict[str, Any] = Depends(current_user),
) -> dict[str, Any]:
    """仅允许当前登录用户修改自己的通知订阅；外部用户只能订阅优惠信息。"""
    if user.get("role") == "external" and any(
        item.notification_type != "promotion_alert" for item in update.items
    ):
        raise HTTPException(status_code=403, detail="外部用户仅可订阅优惠信息")
    items = replace_notification_subscriptions(
        user["user_id"], [item.model_dump() for item in update.items]
    )
    return {"items": items or []}


@personal_router.post("/me/email-binding")
async def bind_my_personal_email(
    user: dict[str, Any] = Depends(current_user),
) -> dict[str, Any]:
    """从当前用户档案读取邮箱并启动一次性登录绑定，不接收或保存邮箱密码。"""
    if not has_permission(user, "email", "write"):
        raise HTTPException(status_code=403, detail="当前账号无权绑定个人邮箱")
    try:
        email = get_user_email_address(user["user_id"])
        result = await call_email_bind_tool(email)
        if not result.get("success"):
            raise HTTPException(
                status_code=502,
                detail=result.get("error") or "邮箱登录未完成，请检查登录状态后重试",
            )
        if not mark_user_personal_email_bound(user["user_id"], email):
            raise HTTPException(status_code=409, detail="绑定期间用户邮箱资料发生变化，请重新绑定")
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    return {
        "success": True,
        "personal_email_bound": True,
        "message": f"{email} 已完成邮箱绑定。后续个人邮箱发信会复用此登录状态。",
    }


@router.post("", status_code=201)
def post_user(user: UserCreate) -> dict[str, Any]:
    """创建一个用户账号档案。"""
    try:
        return create_user(user.model_dump())
    except sqlite3.IntegrityError as error:
        raise HTTPException(status_code=409, detail="用户名、邮箱或企业微信成员 ID 已被使用") from error


@router.patch("/{user_id}")
def patch_user(user_id: str, update: UserUpdate) -> dict[str, Any]:
    """修改用户资料、企业微信 Bot 授权、角色、权限或启停状态。"""
    try:
        user = update_user(user_id, update.model_dump(exclude_unset=True))
    except sqlite3.IntegrityError as error:
        raise HTTPException(status_code=409, detail="邮箱或企业微信成员 ID 已被其他用户使用") from error
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    if user is None:
        raise HTTPException(status_code=404, detail="未找到该用户，或没有可更新字段")
    return user


@router.put("/{user_id}/password", status_code=204)
def put_user_password(user_id: str, reset: UserPasswordReset) -> Response:
    """由管理员设置用户初始密码或重置密码。"""
    if not reset_password(user_id, reset.password):
        raise HTTPException(status_code=404, detail="未找到该用户")
    return Response(status_code=204)
