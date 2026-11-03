"""潜在客户档案、订阅状态及授权邮箱检索服务。"""

from __future__ import annotations

import uuid
from typing import Any

from app.storage.database import connection_scope


def _like_pattern(value: str) -> str:
    """把用户输入按字面关键词搜索，避免通配符扩展成批量枚举。"""
    escaped = value.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _contact_record(connection: Any, contact_id: str) -> dict[str, Any] | None:
    """读取一个潜在客户及其邮件订阅明细。"""
    row = connection.execute(
        "SELECT * FROM potential_contacts WHERE contact_id = ?", (contact_id,)
    ).fetchone()
    if row is None:
        return None
    subscriptions = connection.execute(
        "SELECT notification_type, is_enabled, consent_source, consented_at, unsubscribed_at "
        "FROM potential_contact_subscriptions WHERE contact_id = ? ORDER BY notification_type",
        (contact_id,),
    ).fetchall()
    return {
        "contact_id": row["contact_id"],
        "display_name": row["display_name"],
        "company": row["company"],
        "email": row["email"],
        "phone": row["phone"],
        "wechat_id": row["wechat_id"],
        "source": row["source"],
        "notes": row["notes"],
        "is_active": bool(row["is_active"]),
        "subscriptions": [
            {
                "channel": "email",
                "notification_type": item["notification_type"],
                "is_enabled": bool(item["is_enabled"]),
                "consent_source": item["consent_source"],
                "consented_at": item["consented_at"],
                "unsubscribed_at": item["unsubscribed_at"],
            }
            for item in subscriptions
        ],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _replace_subscriptions(
    connection: Any, contact_id: str, subscriptions: list[dict[str, Any]]
) -> None:
    """替换订阅状态，同时保留每种订阅的同意和退订时间。"""
    notification_types: list[str] = []
    for item in subscriptions:
        enabled = bool(item.get("is_enabled", False))
        notification_type = item["notification_type"]
        notification_types.append(notification_type)
        connection.execute(
            """INSERT INTO potential_contact_subscriptions
               (contact_id, channel, notification_type, is_enabled, consent_source,
                consented_at, unsubscribed_at)
               VALUES (?, 'email', ?, ?, ?,
                   CASE WHEN ? = 1 THEN CURRENT_TIMESTAMP ELSE NULL END, NULL)
               ON CONFLICT(contact_id, channel, notification_type) DO UPDATE SET
                   is_enabled = excluded.is_enabled,
                   consent_source = COALESCE(
                       excluded.consent_source, potential_contact_subscriptions.consent_source
                   ),
                   consented_at = CASE
                       WHEN excluded.is_enabled = 1 AND potential_contact_subscriptions.is_enabled = 0
                       THEN CURRENT_TIMESTAMP
                       WHEN excluded.is_enabled = 1
                       THEN COALESCE(potential_contact_subscriptions.consented_at, CURRENT_TIMESTAMP)
                       ELSE potential_contact_subscriptions.consented_at END,
                   unsubscribed_at = CASE
                       WHEN excluded.is_enabled = 1 THEN NULL
                       WHEN potential_contact_subscriptions.is_enabled = 1 THEN CURRENT_TIMESTAMP
                       ELSE potential_contact_subscriptions.unsubscribed_at END,
                   updated_at = CURRENT_TIMESTAMP""",
            (
                contact_id,
                notification_type,
                int(enabled),
                item.get("consent_source"),
                int(enabled),
            ),
        )
    if notification_types:
        placeholders = ", ".join("?" for _ in notification_types)
        connection.execute(
            "UPDATE potential_contact_subscriptions SET is_enabled = 0, "
            "unsubscribed_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP "
            f"WHERE contact_id = ? AND is_enabled = 1 AND notification_type NOT IN ({placeholders})",
            (contact_id, *notification_types),
        )
    else:
        connection.execute(
            "UPDATE potential_contact_subscriptions SET is_enabled = 0, "
            "unsubscribed_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP "
            "WHERE contact_id = ? AND is_enabled = 1", (contact_id,)
        )


def list_potential_contacts(
    query: str | None = None, is_active: bool | None = True, limit: int = 100
) -> list[dict[str, Any]]:
    """列出潜在客户，支持按姓名、公司、邮箱或联系信息筛选。"""
    clauses: list[str] = []
    parameters: list[Any] = []
    if is_active is not None:
        clauses.append("is_active = ?")
        parameters.append(int(is_active))
    if query and query.strip():
        pattern = _like_pattern(query)
        clauses.append(
            "(display_name LIKE ? ESCAPE '\\' COLLATE NOCASE OR company LIKE ? ESCAPE '\\' COLLATE NOCASE "
            "OR email LIKE ? ESCAPE '\\' COLLATE NOCASE OR phone LIKE ? ESCAPE '\\' "
            "OR wechat_id LIKE ? ESCAPE '\\')"
        )
        parameters.extend([pattern] * 5)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with connection_scope() as connection:
        rows = connection.execute(
            f"SELECT contact_id FROM potential_contacts {where} "
            "ORDER BY display_name COLLATE NOCASE LIMIT ?",
            (*parameters, max(1, min(limit, 500))),
        ).fetchall()
        return [record for row in rows if (record := _contact_record(connection, row["contact_id"]))]


def get_potential_contact(contact_id: str) -> dict[str, Any] | None:
    """读取单个潜在客户完整档案。"""
    with connection_scope() as connection:
        return _contact_record(connection, contact_id)


def create_potential_contact(data: dict[str, Any]) -> dict[str, Any]:
    """创建潜在客户，并写入明确提供的订阅设置。"""
    contact_id = str(uuid.uuid4())
    with connection_scope() as connection:
        connection.execute(
            """INSERT INTO potential_contacts
               (contact_id, display_name, company, email, phone, wechat_id, source, notes)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                contact_id, data["display_name"], data.get("company"), data.get("email"),
                data.get("phone"), data.get("wechat_id"), data.get("source"), data.get("notes"),
            ),
        )
        _replace_subscriptions(
            connection,
            contact_id,
            [item.model_dump() if hasattr(item, "model_dump") else item
             for item in data.get("subscriptions", [])],
        )
        return _contact_record(connection, contact_id) or {}


def update_potential_contact(contact_id: str, update: dict[str, Any]) -> dict[str, Any] | None:
    """按提供字段更新档案；仅在明确提交时替换订阅。"""
    values = {key: value for key, value in update.items() if key in {
        "display_name", "company", "email", "phone", "wechat_id", "source", "notes", "is_active"
    }}
    with connection_scope() as connection:
        current = connection.execute(
            "SELECT email, is_active FROM potential_contacts WHERE contact_id = ?", (contact_id,)
        ).fetchone()
        if current is None:
            return None
        next_email = values.get("email", current["email"])
        subscriptions = update.get("subscriptions")
        if subscriptions is None:
            enabled_exists = connection.execute(
                "SELECT 1 FROM potential_contact_subscriptions "
                "WHERE contact_id = ? AND is_enabled = 1 LIMIT 1", (contact_id,)
            ).fetchone()
            has_enabled = enabled_exists is not None
        else:
            has_enabled = any(item.get("is_enabled", False) for item in subscriptions)
        next_active = values.get("is_active", bool(current["is_active"]))
        if has_enabled and not next_email:
            raise ValueError("该联系人仍订阅了邮件通知，不能清空邮箱；请先取消订阅")
        if not next_active and subscriptions is not None and any(
            item.get("is_enabled", False) for item in subscriptions
        ):
            raise ValueError("停用联系人前请先关闭其邮件订阅")
        if values:
            assignments = ", ".join(f"{key} = ?" for key in values)
            connection.execute(
                f"UPDATE potential_contacts SET {assignments}, updated_at = CURRENT_TIMESTAMP "
                "WHERE contact_id = ?",
                (*values.values(), contact_id),
            )
        if subscriptions is not None:
            _replace_subscriptions(connection, contact_id, subscriptions)
        else:
            connection.execute(
                "UPDATE potential_contacts SET updated_at = CURRENT_TIMESTAMP WHERE contact_id = ?",
                (contact_id,),
            )
        if values.get("is_active") is False:
            connection.execute(
                "UPDATE potential_contact_subscriptions SET is_enabled = 0, "
                "unsubscribed_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP "
                "WHERE contact_id = ? AND is_enabled = 1", (contact_id,)
            )
        return _contact_record(connection, contact_id)


def deactivate_potential_contact(contact_id: str) -> bool:
    """停用潜在客户并关闭其所有订阅，保留档案以供审计。"""
    with connection_scope() as connection:
        changed = connection.execute(
            "UPDATE potential_contacts SET is_active = 0, updated_at = CURRENT_TIMESTAMP "
            "WHERE contact_id = ? AND is_active = 1", (contact_id,)
        ).rowcount
        if changed:
            connection.execute(
                "UPDATE potential_contact_subscriptions SET is_enabled = 0, "
                "unsubscribed_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP "
                "WHERE contact_id = ? AND is_enabled = 1", (contact_id,)
            )
        return changed == 1


def search_email_recipients(
    query: str, scope: str = "all", purpose: str = "business", limit: int = 20,
    owner_user_id: str | None = None,
) -> list[dict[str, Any]]:
    """按名称检索系统用户或潜在客户邮箱，仅返回有效邮箱和必要信息。"""
    pattern = _like_pattern(query)
    matches: list[dict[str, Any]] = []
    with connection_scope() as connection:
        if scope == "self":
            if purpose != "business" or not owner_user_id:
                return []
            row = connection.execute(
                """SELECT user_id, username, display_name, email FROM users
                   WHERE user_id = ? AND is_active = 1
                     AND email IS NOT NULL AND trim(email) != ''""",
                (owner_user_id,),
            ).fetchone()
            if row is None:
                return []
            return [{
                "recipient_type": "self", "recipient_id": row["user_id"],
                "name": row["display_name"], "company": None,
                "email": row["email"], "username": row["username"],
                "subscriptions": [],
            }]
        if purpose == "business" and scope in {"all", "system"}:
            users = connection.execute(
                """SELECT user_id, username, display_name, email FROM users
                   WHERE is_active = 1 AND email IS NOT NULL AND trim(email) != ''
                     AND (display_name LIKE ? ESCAPE '\\' COLLATE NOCASE OR username LIKE ? ESCAPE '\\' COLLATE NOCASE)
                   ORDER BY CASE WHEN display_name = ? COLLATE NOCASE THEN 0 ELSE 1 END,
                            display_name COLLATE NOCASE LIMIT ?""",
                (pattern, pattern, query.strip(), limit),
            ).fetchall()
            matches.extend({
                "recipient_type": "system_user", "recipient_id": row["user_id"],
                "name": row["display_name"], "company": None,
                "email": row["email"], "username": row["username"],
                "subscriptions": [],
            } for row in users)
        if scope in {"all", "potential"}:
            subscription_filter = (
                "AND EXISTS (SELECT 1 FROM potential_contact_subscriptions s "
                "WHERE s.contact_id = potential_contacts.contact_id AND s.channel = 'email' "
                "AND s.is_enabled = 1 AND s.notification_type IN ('promotion_alert', 'newsletter'))"
                if purpose == "promotion" else ""
            )
            rows = connection.execute(
                f"""SELECT contact_id, display_name, company, email FROM potential_contacts
                   WHERE is_active = 1 AND email IS NOT NULL AND trim(email) != ''
                     AND (display_name LIKE ? ESCAPE '\\' COLLATE NOCASE OR company LIKE ? ESCAPE '\\' COLLATE NOCASE)
                     {subscription_filter}
                   ORDER BY CASE WHEN display_name = ? COLLATE NOCASE THEN 0 ELSE 1 END,
                            display_name COLLATE NOCASE LIMIT ?""",
                (pattern, pattern, query.strip(), limit),
            ).fetchall()
            for row in rows:
                subscriptions = connection.execute(
                    "SELECT notification_type, is_enabled FROM potential_contact_subscriptions "
                    "WHERE contact_id = ? AND channel = 'email' ORDER BY notification_type",
                    (row["contact_id"],),
                ).fetchall()
                matches.append({
                    "recipient_type": "potential_contact", "recipient_id": row["contact_id"],
                    "name": row["display_name"], "company": row["company"],
                    "email": row["email"], "username": None,
                    "promotion_subscribed": any(
                        item["is_enabled"] and item["notification_type"] in {"promotion_alert", "newsletter"}
                        for item in subscriptions
                    ),
                    "subscriptions": [
                        {"notification_type": item["notification_type"], "is_enabled": bool(item["is_enabled"])}
                        for item in subscriptions
                    ],
                })
    matches.sort(key=lambda item: (
        item["name"].casefold() != query.strip().casefold(),
        item["recipient_type"] != "system_user",
        item["name"].casefold(),
    ))
    return matches[:limit]


def list_promotion_subscribers(*, limit: int = 100, offset: int = 0) -> dict[str, Any]:
    """分页读取有效且同意接收推广或新闻邮件的潜在客户。"""
    subscription_types = ("promotion_alert", "newsletter")
    with connection_scope() as connection:
        total = connection.execute(
            """SELECT COUNT(DISTINCT c.contact_id)
               FROM potential_contacts c
               JOIN potential_contact_subscriptions s ON s.contact_id = c.contact_id
               WHERE c.is_active = 1 AND c.email IS NOT NULL AND trim(c.email) != ''
                 AND s.channel = 'email' AND s.is_enabled = 1
                 AND s.notification_type IN (?, ?)""",
            subscription_types,
        ).fetchone()[0]
        rows = connection.execute(
            """SELECT c.contact_id, c.display_name, c.company, c.email,
                      GROUP_CONCAT(DISTINCT s.notification_type) AS subscription_types
               FROM potential_contacts c
               JOIN potential_contact_subscriptions s ON s.contact_id = c.contact_id
               WHERE c.is_active = 1 AND c.email IS NOT NULL AND trim(c.email) != ''
                 AND s.channel = 'email' AND s.is_enabled = 1
                 AND s.notification_type IN (?, ?)
               GROUP BY c.contact_id, c.display_name, c.company, c.email
               ORDER BY c.display_name COLLATE NOCASE, c.contact_id
               LIMIT ? OFFSET ?""",
            (*subscription_types, limit, offset),
        ).fetchall()

    items = [
        {
            "contact_id": row["contact_id"],
            "name": row["display_name"],
            "company": row["company"],
            "email": row["email"],
            "subscription_types": sorted(str(row["subscription_types"]).split(",")),
        }
        for row in rows
    ]
    return {
        "total": int(total),
        "limit": limit,
        "offset": offset,
        "has_more": offset + len(items) < int(total),
        "items": items,
    }


def count_promotion_subscribers() -> int:
    """只统计可接收推广邮件的联系人数量，不读取或返回邮箱地址。"""
    subscription_types = ("promotion_alert", "newsletter")
    with connection_scope() as connection:
        total = connection.execute(
            """SELECT COUNT(DISTINCT c.contact_id)
               FROM potential_contacts c
               JOIN potential_contact_subscriptions s ON s.contact_id = c.contact_id
               WHERE c.is_active = 1 AND c.email IS NOT NULL AND trim(c.email) != ''
                 AND s.channel = 'email' AND s.is_enabled = 1
                 AND s.notification_type IN (?, ?)""",
            subscription_types,
        ).fetchone()[0]
    return int(total)
