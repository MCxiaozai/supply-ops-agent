"""网页登录、退出、首次管理员初始化和当前身份接口。"""

from __future__ import annotations

import os
import sqlite3
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from app.api_models import InitialAdminCreate, LoginRequest
from app.api_support import require_admin
from app.services.authentication import (
    create_initial_admin, create_login_session, delete_login_session, setup_required,
)

router = APIRouter(prefix="/auth", tags=["登录"])
COOKIE_NAME = "supply_session"
COOKIE_MAX_AGE = 7 * 24 * 60 * 60


@router.get("/status")
def auth_status() -> dict[str, bool]:
    """返回是否需要首次初始化管理员账号。"""
    return {"setup_required": setup_required()}


@router.post("/bootstrap", dependencies=[Depends(require_admin)])
def auth_bootstrap(account: InitialAdminCreate) -> dict[str, Any]:
    """使用管理员令牌完成仅允许一次的首个管理员初始化。"""
    try:
        user = create_initial_admin(account.username, account.password, account.display_name)
    except sqlite3.IntegrityError as error:
        raise HTTPException(status_code=409, detail="初始化账号名已被使用") from error
    if user is None:
        raise HTTPException(status_code=409, detail="系统已经初始化，请直接登录")
    return {"user": user}


@router.post("/login")
def auth_login(credentials: LoginRequest, response: Response) -> dict[str, Any]:
    """验证账号密码并在浏览器写入 HttpOnly 登录 Cookie。"""
    result = create_login_session(credentials.username, credentials.password)
    if result is None:
        raise HTTPException(status_code=401, detail="账号或密码错误，或账号已停用")
    token, user = result
    response.set_cookie(
        COOKIE_NAME,
        token,
        max_age=COOKIE_MAX_AGE,
        httponly=True,
        secure=os.getenv("AUTH_COOKIE_SECURE", "false").strip().lower() in {"1", "true", "yes"},
        samesite="lax",
        path="/",
    )
    return {"user": user}


@router.post("/logout", status_code=204)
def auth_logout(request: Request, response: Response) -> Response:
    """撤销当前会话并清除浏览器 Cookie。"""
    delete_login_session(request.cookies.get(COOKIE_NAME))
    response.delete_cookie(COOKIE_NAME, path="/", httponly=True, samesite="lax")
    response.status_code = 204
    return response


@router.get("/me")
def auth_me(request: Request) -> dict[str, Any]:
    """返回当前已登录用户的公开资料。"""
    user = getattr(request.state, "user", None)
    if user is None:
        raise HTTPException(status_code=401, detail="请先登录")
    return {"user": user}
