"""潜在客户维护接口及受权限保护的收件人邮箱检索接口。"""

from __future__ import annotations

import sqlite3
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from app.auth import current_user, require_admin_role
from app.api_models import PotentialContactCreate, PotentialContactUpdate
from app.permissions import has_permission
from app.services.potential_contacts import (
    create_potential_contact,
    deactivate_potential_contact,
    get_potential_contact,
    list_potential_contacts,
    list_promotion_subscribers,
    search_email_recipients,
    update_potential_contact,
)

router = APIRouter(tags=["潜在客户与邮箱收件人"])


@router.get("/email-recipients")
def get_email_recipients(
    query: str = Query(..., min_length=1, max_length=100),
    scope: Literal["all", "system", "potential", "self"] = Query(default="all"),
    purpose: Literal["business", "promotion"] = Query(default="business"),
    limit: int = Query(default=20, ge=1, le=100),
    user: dict[str, Any] = Depends(current_user),
) -> dict[str, Any]:
    """按名称查找可用的系统用户或潜在客户邮箱。"""
    if not query.strip():
        raise HTTPException(status_code=422, detail="请提供姓名或公司名称")
    if user.get("role") == "external" or not has_permission(user, "email", "read"):
        raise HTTPException(status_code=403, detail="当前账号无权查询邮箱收件人")
    # “本人”范围严格从认证身份读取邮箱，不使用模型传入的用户标识。
    items = search_email_recipients(
        query, scope, purpose, limit, owner_user_id=str(user["user_id"])
    )
    return {"query": query, "scope": scope, "purpose": purpose, "total": len(items), "items": items}


@router.get("/email-recipients/promotion-subscribers")
def get_promotion_subscribers(
    limit: int = Query(default=100, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    user: dict[str, Any] = Depends(current_user),
) -> dict[str, Any]:
    """分页读取已订阅推广或新闻邮件的潜在客户，供后端分批推送使用。"""
    if user.get("role") == "external" or not has_permission(user, "email", "read"):
        raise HTTPException(status_code=403, detail="当前账号无权查询邮件订阅人")
    return list_promotion_subscribers(limit=limit, offset=offset)


@router.get("/potential-contacts", dependencies=[Depends(require_admin_role)])
def get_potential_contacts(
    query: str | None = Query(default=None, max_length=100),
    is_active: bool | None = Query(default=True),
    include_inactive: bool = Query(default=False),
    limit: int = Query(default=100, ge=1, le=500),
) -> dict[str, Any]:
    """管理员分页读取潜在客户档案。"""
    items = list_potential_contacts(query, None if include_inactive else is_active, limit)
    return {"total": len(items), "items": items}


@router.post("/potential-contacts", status_code=201, dependencies=[Depends(require_admin_role)])
def post_potential_contact(contact: PotentialContactCreate) -> dict[str, Any]:
    """管理员新建潜在客户及其订阅状态。"""
    try:
        return create_potential_contact(contact.model_dump())
    except sqlite3.IntegrityError as error:
        raise HTTPException(status_code=409, detail="该邮箱已存在于潜在客户档案中") from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@router.get("/potential-contacts/{contact_id}", dependencies=[Depends(require_admin_role)])
def get_potential_contact_by_id(contact_id: str) -> dict[str, Any]:
    """管理员读取潜在客户详情。"""
    item = get_potential_contact(contact_id)
    if item is None:
        raise HTTPException(status_code=404, detail="未找到潜在客户")
    return item


@router.patch("/potential-contacts/{contact_id}", dependencies=[Depends(require_admin_role)])
def patch_potential_contact(
    contact_id: str, update: PotentialContactUpdate
) -> dict[str, Any]:
    """管理员修改潜在客户资料或订阅状态。"""
    try:
        item = update_potential_contact(contact_id, update.model_dump(exclude_unset=True))
    except sqlite3.IntegrityError as error:
        raise HTTPException(status_code=409, detail="该邮箱已存在于其他潜在客户档案中") from error
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    if item is None:
        raise HTTPException(status_code=404, detail="未找到潜在客户")
    return item


@router.delete("/potential-contacts/{contact_id}", status_code=204, dependencies=[Depends(require_admin_role)])
def delete_potential_contact(contact_id: str) -> Response:
    """管理员停用潜在客户并自动关闭邮件订阅，保留历史档案。"""
    if not deactivate_potential_contact(contact_id):
        raise HTTPException(status_code=404, detail="未找到启用中的潜在客户")
    return Response(status_code=204)
