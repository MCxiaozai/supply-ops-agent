"""API 路由共享的当前登录用户依赖。"""

from typing import Any

from fastapi import Depends, HTTPException, Request
from app.permissions import has_permission


def current_user(request: Request) -> dict[str, Any]:
    """从认证中间件写入的请求状态中读取当前用户。"""
    user = getattr(request.state, "user", None)
    if user is None:
        raise HTTPException(status_code=401, detail="请先登录")
    return user


def require_roles(*roles: str):
    """创建角色检查依赖；管理员角色自动拥有全部角色权限。"""
    def dependency(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
        if user.get("role") != "admin" and user.get("role") not in roles:
            raise HTTPException(status_code=403, detail="当前账号无权访问此业务数据")
        return user

    return dependency


def require_permission(module: str, action: str = "read"):
    """创建业务模块权限依赖，接口执行前验证当前账号授权。"""
    def dependency(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
        if not has_permission(user, module, action):
            raise HTTPException(status_code=403, detail="当前账号没有该业务模块的访问权限")
        return user

    return dependency


def require_admin_role(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """限制仅管理员角色访问管理和数据写入接口。"""
    if user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="此操作仅限管理员使用")
    return user
