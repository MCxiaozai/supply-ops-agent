"""基于随机不透明令牌的网页登录会话管理。"""

from __future__ import annotations

import hashlib
import json
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

from app.services.user_management import verify_password
from app.storage.database import connection_scope
from app.permissions import effective_permissions

SESSION_LIFETIME_DAYS = 7


def _token_hash(token: str) -> str:
    """数据库只保存会话令牌摘要，原始令牌仅交给 HttpOnly Cookie。"""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _public_user(row: Any) -> dict[str, Any]:
    """返回登录态所需的用户字段，不包含密码摘要。"""
    try:
        custom_permissions = json.loads(row["permissions_json"]) if row["permissions_json"] else None
    except (TypeError, ValueError):
        custom_permissions = {}
    email = str(row["email"] or "").strip()
    bound_email = str(row["rpa_mail_bound_email"] or "").strip()
    return {
        "user_id": row["user_id"], "username": row["username"],
        "display_name": row["display_name"], "role": row["role"],
        "email": row["email"],
        "personal_email_bound": bool(email and bound_email and email.casefold() == bound_email.casefold()),
        "wechat_user_id": row["wechat_user_id"],
        "wechat_bot_enabled": bool(row["wechat_bot_enabled"]),
        "permissions_customized": row["permissions_json"] is not None,
        "permissions": effective_permissions(row["role"], custom_permissions),
    }


def setup_required() -> bool:
    """判断是否还没有可用于首次登录的账号。"""
    with connection_scope() as connection:
        return connection.execute("SELECT 1 FROM users LIMIT 1").fetchone() is None


def create_initial_admin(username: str, password: str, display_name: str) -> dict[str, Any] | None:
    """仅在账号表为空时创建首个管理员，并接管旧版未归属会话。"""
    import uuid

    with connection_scope() as connection:
        if connection.execute("SELECT 1 FROM users LIMIT 1").fetchone() is not None:
            return None
        user_id = str(uuid.uuid4())
        from app.services.user_management import hash_password

        connection.execute(
            "INSERT INTO users (user_id, username, password_hash, display_name, role) VALUES (?, ?, ?, ?, 'admin')",
            (user_id, username, hash_password(password), display_name),
        )
        connection.execute("UPDATE agent_sessions SET owner_user_id = ? WHERE owner_user_id IS NULL", (user_id,))
        connection.execute("UPDATE agent_workflows SET owner_user_id = ? WHERE owner_user_id IS NULL", (user_id,))
        row = connection.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
    return _public_user(row)


def create_login_session(username: str, password: str) -> tuple[str, dict[str, Any]] | None:
    """验证启用账号并创建一条七天有效的随机登录会话。"""
    with connection_scope() as connection:
        row = connection.execute(
            "SELECT * FROM users WHERE username = ? COLLATE NOCASE AND is_active = 1", (username.strip(),)
        ).fetchone()
        if row is None or not verify_password(password, row["password_hash"]):
            return None
        token = secrets.token_urlsafe(32)
        expires_at = (datetime.now(timezone.utc) + timedelta(days=SESSION_LIFETIME_DAYS)).isoformat(timespec="seconds")
        connection.execute(
            "INSERT INTO auth_sessions (token_hash, user_id, expires_at) VALUES (?, ?, ?)",
            (_token_hash(token), row["user_id"], expires_at),
        )
        connection.execute(
            "UPDATE users SET last_login_at = CURRENT_TIMESTAMP WHERE user_id = ?", (row["user_id"],)
        )
    return token, _public_user(row)


def create_service_session(user_id: str, lifetime_seconds: int = 300) -> str | None:
    """为受信任的服务端集成创建短期登录令牌，不向外部客户端返回。"""
    with connection_scope() as connection:
        row = connection.execute(
            "SELECT user_id FROM users WHERE user_id = ? AND is_active = 1", (user_id,)
        ).fetchone()
        if row is None:
            return None
        token = secrets.token_urlsafe(32)
        expires_at = (datetime.now(timezone.utc) + timedelta(seconds=lifetime_seconds)).isoformat(timespec="seconds")
        connection.execute(
            "INSERT INTO auth_sessions (token_hash, user_id, expires_at) VALUES (?, ?, ?)",
            (_token_hash(token), user_id, expires_at),
        )
    return token


def get_user_for_token(token: str | None) -> dict[str, Any] | None:
    """校验 Cookie 令牌有效期及账号状态，并返回用户身份。"""
    if not token:
        return None
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with connection_scope() as connection:
        row = connection.execute(
            """SELECT u.* FROM auth_sessions s JOIN users u ON u.user_id = s.user_id
               WHERE s.token_hash = ? AND s.expires_at > ? AND u.is_active = 1""",
            (_token_hash(token), now),
        ).fetchone()
    return _public_user(row) if row is not None else None


def delete_login_session(token: str | None) -> None:
    """注销当前浏览器令牌。"""
    if not token:
        return
    with connection_scope() as connection:
        connection.execute("DELETE FROM auth_sessions WHERE token_hash = ?", (_token_hash(token),))
