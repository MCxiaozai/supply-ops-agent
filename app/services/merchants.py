"""商家档案的新增与查询服务。"""

from __future__ import annotations

from typing import Any

from app.storage.database import connection_scope


def create_supplier(data: dict[str, Any]) -> dict[str, Any]:
    """新建商家档案并返回数据库生成的商家 ID。"""
    fields = (
        "supplier_code", "name", "contact_name", "contact_email",
        "contact_phone", "country", "supplier_type", "notes",
    )
    with connection_scope() as connection:
        cursor = connection.execute(
            f"INSERT INTO suppliers ({', '.join(fields)}) "
            f"VALUES ({', '.join('?' for _ in fields)})",
            [data.get(field) for field in fields],
        )
        row = connection.execute(
            "SELECT * FROM suppliers WHERE id = ?", (cursor.lastrowid,)
        ).fetchone()
    return dict(row)
