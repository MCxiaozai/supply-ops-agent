"""用户档案和登录密码凭据管理。"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import uuid
from typing import Any

from app.storage.database import connection_scope
from app.permissions import effective_permissions, normalize_permissions

_PASSWORD_SCRYPT_N = 2**14


def hash_password(password: str) -> str:
    """使用带随机盐的 scrypt 保存密码摘要，不存储明文密码。"""
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=_PASSWORD_SCRYPT_N, r=8, p=1)
    return f"scrypt${_PASSWORD_SCRYPT_N}${salt.hex()}${digest.hex()}"


def verify_password(password: str, encoded: str) -> bool:
    """使用记录中的算法参数与随机盐校验密码。"""
    try:
        algorithm, work_factor, salt_hex, digest_hex = encoded.split("$", 3)
        if algorithm != "scrypt":
            return False
        actual = hashlib.scrypt(
            password.encode("utf-8"), salt=bytes.fromhex(salt_hex),
            n=int(work_factor), r=8, p=1,
        )
        return hmac.compare_digest(actual.hex(), digest_hex)
    except (ValueError, TypeError, MemoryError):
        return False


def _public_user(row: Any) -> dict[str, Any]:
    """返回用户公开资料，绝不包含密码哈希。"""
    result = dict(row)
    result.pop("password_hash", None)
    raw_permissions = result.pop("permissions_json", None)
    try:
        custom_permissions = json.loads(raw_permissions) if raw_permissions else None
    except (TypeError, ValueError):
        custom_permissions = {}
    result["permissions_customized"] = raw_permissions is not None
    result["permissions"] = effective_permissions(result["role"], custom_permissions)
    result["is_active"] = bool(result["is_active"])
    result["wechat_bot_enabled"] = bool(result["wechat_bot_enabled"])
    return result


def create_user(data: dict[str, Any]) -> dict[str, Any]:
    """创建用户档案并返回不含凭据的字段。"""
    user_id = str(uuid.uuid4())
    with connection_scope() as connection:
        connection.execute(
            """INSERT INTO users (
                user_id, username, password_hash, display_name, wechat_user_id,
                wechat_bot_enabled, role, email, notes
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (user_id, data["username"], hash_password(data["password"]), data["display_name"],
             data.get("wechat_user_id"), bool(data.get("wechat_bot_enabled", False)),
             data["role"], data.get("email"), data.get("notes")),
        )
        row = connection.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
    return _public_user(row)


def list_users() -> list[dict[str, Any]]:
    """按创建时间列出用户档案。"""
    with connection_scope() as connection:
        rows = connection.execute(
            "SELECT * FROM users ORDER BY created_at DESC, username COLLATE NOCASE"
        ).fetchall()
    return [_public_user(row) for row in rows]


def update_user(user_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
    """更新提供的用户字段，空白可选文本统一保存为 NULL。"""
    allowed = {
        "display_name", "wechat_user_id", "wechat_bot_enabled", "role",
        "email", "is_active", "notes", "permissions",
    }
    fields = {key: value for key, value in updates.items() if key in allowed}
    if not fields:
        return None
    for key in ("wechat_user_id", "email", "notes"):
        if key in fields and isinstance(fields[key], str):
            fields[key] = fields[key].strip() or None
    for key in ("display_name",):
        if key in fields and isinstance(fields[key], str):
            fields[key] = fields[key].strip()
    if "permissions" in fields:
        try:
            normalized = normalize_permissions(fields["permissions"])
        except ValueError:
            raise
        fields["permissions_json"] = (
            json.dumps(normalized, ensure_ascii=False, separators=(",", ":"))
            if normalized is not None else None
        )
        fields.pop("permissions")
    assignments = [f"{field} = ?" for field in fields]
    values = list(fields.values()) + [user_id]
    with connection_scope() as connection:
        current = connection.execute(
            "SELECT role, is_active FROM users WHERE user_id = ?", (user_id,)
        ).fetchone()
        if current is None:
            return None
        removing_admin = (
            current["role"] == "admin" and current["is_active"]
            and (fields.get("role", "admin") != "admin" or fields.get("is_active") is False)
        )
        if removing_admin:
            active_admins = connection.execute(
                "SELECT COUNT(*) FROM users WHERE role = 'admin' AND is_active = 1"
            ).fetchone()[0]
            if active_admins <= 1:
                raise ValueError("系统至少需要保留一个启用的管理员")
        cursor = connection.execute(
            f"UPDATE users SET {', '.join(assignments)}, updated_at = CURRENT_TIMESTAMP WHERE user_id = ?",
            values,
        )
        if cursor.rowcount == 0:
            return None
        if fields.get("is_active") is False:
            connection.execute("DELETE FROM auth_sessions WHERE user_id = ?", (user_id,))
        row = connection.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
    return _public_user(row)


def update_own_profile(user_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
    """仅更新当前账号可自行维护的显示名称、邮箱和企业微信 ID。"""
    allowed = {"display_name", "email", "wechat_user_id"}
    fields = {key: value for key, value in updates.items() if key in allowed}
    if not fields:
        return None
    if "display_name" in fields:
        fields["display_name"] = str(fields["display_name"] or "").strip()
        if not fields["display_name"]:
            raise ValueError("显示名称不能为空")
    for key in ("email", "wechat_user_id"):
        if key in fields and isinstance(fields[key], str):
            fields[key] = fields[key].strip() or None

    email_changed = False
    with connection_scope() as connection:
        current = connection.execute(
            "SELECT email FROM users WHERE user_id = ? AND is_active = 1", (user_id,)
        ).fetchone()
        if current is None:
            return None
        email_changed = "email" in fields and (current["email"] or "") != (fields["email"] or "")
        assignments = [f"{field} = ?" for field in fields]
        values = list(fields.values())
        if email_changed:
            # 邮箱改变后，旧邮箱的 RPA 登录绑定不能继续视为有效。
            assignments.extend(["rpa_mail_bound_email = NULL", "rpa_mail_bound_at = NULL"])
        assignments.append("updated_at = CURRENT_TIMESTAMP")
        connection.execute(
            f"UPDATE users SET {', '.join(assignments)} WHERE user_id = ?",
            [*values, user_id],
        )
        row = connection.execute(
            "SELECT user_id, username, display_name, email, wechat_user_id, wechat_bot_enabled, "
            "rpa_mail_bound_email FROM users WHERE user_id = ?",
            (user_id,),
        ).fetchone()
    if row is None:
        return None
    return {
        "user_id": row["user_id"],
        "username": row["username"],
        "display_name": row["display_name"],
        "email": row["email"],
        "wechat_user_id": row["wechat_user_id"],
        "wechat_bot_enabled": bool(row["wechat_bot_enabled"]),
        "personal_email_bound": bool(
            row["email"] and row["rpa_mail_bound_email"]
            and row["email"].casefold() == row["rpa_mail_bound_email"].casefold()
        ),
        "email_binding_reset": email_changed,
    }


def reset_password(user_id: str, password: str) -> bool:
    """重置用户密码并更新时间。"""
    with connection_scope() as connection:
        cursor = connection.execute(
            "UPDATE users SET password_hash = ?, updated_at = CURRENT_TIMESTAMP WHERE user_id = ?",
            (hash_password(password), user_id),
        )
        if cursor.rowcount:
            connection.execute("DELETE FROM auth_sessions WHERE user_id = ?", (user_id,))
    return cursor.rowcount > 0


def list_notification_subscriptions(user_id: str) -> list[dict[str, Any]] | None:
    """读取用户订阅；用户不存在时返回 None。"""
    with connection_scope() as connection:
        exists = connection.execute("SELECT 1 FROM users WHERE user_id = ?", (user_id,)).fetchone()
        if exists is None:
            return None
        rows = connection.execute(
            "SELECT channel, notification_type, is_enabled, created_at, updated_at "
            "FROM notification_subscriptions WHERE user_id = ? "
            "ORDER BY channel, notification_type",
            (user_id,),
        ).fetchall()
    subscriptions: dict[tuple[str, str], dict[str, Any]] = {}
    for row in rows:
        item = dict(row)
        # 将旧价格提醒订阅映射到新的采购报价提醒类型。
        if item["notification_type"] == "price_alert":
            item["notification_type"] = "procurement_alert"
        key = (item["channel"], item["notification_type"])
        previous = subscriptions.get(key)
        if previous is None:
            subscriptions[key] = item
        else:
            previous["is_enabled"] = bool(previous["is_enabled"] or item["is_enabled"])
            previous["updated_at"] = max(previous["updated_at"], item["updated_at"])
    return [
        {**item, "is_enabled": bool(item["is_enabled"])}
        for item in subscriptions.values()
    ]


def list_notification_recipients(channel: str, notification_type: str) -> list[dict[str, Any]]:
    """按渠道和通知类型读取已启用订阅及可投递的启用用户。"""
    # 仅返回渠道信息有效且拥有对应业务读取权限的订阅用户。
    # 兼容旧版参数，将旧价格提醒请求映射到采购报价提醒。
    if notification_type == "price_alert":
        notification_type = "procurement_alert"
    required_modules = {
        "daily_report": ("reports", "sales", "inventory", "mall_prices"),
        "weekly_report": ("reports", "sales", "mall_prices"),
        "low_stock_alert": ("inventory",),
        "procurement_alert": ("procurement",),
        "promotion_alert": ("mall_prices",),
    }.get(notification_type, ())
    delivery_field = "wechat_user_id" if channel == "wechat_bot" else "email"
    bot_condition = "AND u.wechat_bot_enabled = 1" if channel == "wechat_bot" else ""
    with connection_scope() as connection:
        subscription_filter = (
            "s.notification_type IN (?, 'price_alert')"
            if notification_type == "procurement_alert"
            else "s.notification_type = ?"
        )
        rows = connection.execute(
            "SELECT u.user_id, u.username, u.display_name, u.email, u.wechat_user_id, "
            "u.role, u.permissions_json "
            "FROM notification_subscriptions AS s "
            "JOIN users AS u ON u.user_id = s.user_id "
            f"WHERE s.channel = ? AND {subscription_filter} AND s.is_enabled = 1 "
            f"AND u.is_active = 1 AND u.{delivery_field} IS NOT NULL {bot_condition} "
            "ORDER BY u.username COLLATE NOCASE",
            (channel, notification_type),
        ).fetchall()
    recipients: list[dict[str, Any]] = []
    seen_user_ids: set[str] = set()
    for row in rows:
        if str(row["user_id"]) in seen_user_ids:
            continue
        # 外部用户只允许接收优惠信息，避免历史订阅或管理员旧配置触发内部通知。
        if row["role"] == "external" and notification_type != "promotion_alert":
            continue
        try:
            custom_permissions = json.loads(row["permissions_json"]) if row["permissions_json"] else None
        except (TypeError, ValueError):
            custom_permissions = {}
        permissions = effective_permissions(row["role"], custom_permissions)
        if any(
            not (permissions.get(module, {}).get("read") or permissions.get(module, {}).get("write"))
            for module in required_modules
        ):
            continue
        recipient = dict(row)
        recipient.pop("role", None)
        recipient.pop("permissions_json", None)
        recipients.append(recipient)
        seen_user_ids.add(str(recipient["user_id"]))
    return recipients


def replace_notification_subscriptions(
    user_id: str, items: list[dict[str, Any]]
) -> list[dict[str, Any]] | None:
    """在单个事务中替换用户的渠道订阅清单。"""
    with connection_scope() as connection:
        exists = connection.execute("SELECT 1 FROM users WHERE user_id = ?", (user_id,)).fetchone()
        if exists is None:
            return None
        connection.execute("DELETE FROM notification_subscriptions WHERE user_id = ?", (user_id,))
        connection.executemany(
            "INSERT INTO notification_subscriptions "
            "(user_id, channel, notification_type, is_enabled) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(user_id, channel, notification_type) DO UPDATE SET "
            "is_enabled = excluded.is_enabled, updated_at = CURRENT_TIMESTAMP",
            [
                (user_id, item["channel"], item["notification_type"], bool(item["is_enabled"]))
                for item in items
            ],
        )
        rows = connection.execute(
            "SELECT channel, notification_type, is_enabled, created_at, updated_at "
            "FROM notification_subscriptions WHERE user_id = ? "
            "ORDER BY channel, notification_type",
            (user_id,),
        ).fetchall()
    return [{**dict(row), "is_enabled": bool(row["is_enabled"])} for row in rows]
