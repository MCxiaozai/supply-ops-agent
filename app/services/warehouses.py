"""仓库主数据和商品仓位安全库存设置。"""

from __future__ import annotations

from typing import Any

from app.storage.database import connection_scope


def warehouse_id_for_code(connection: Any, warehouse_code: str) -> int | None:
    """将接口使用的仓库编码解析为数据库外键 ID。"""
    row = connection.execute(
        "SELECT id FROM warehouses WHERE code = ? AND is_active = 1",
        (warehouse_code.strip().upper(),),
    ).fetchone()
    return int(row["id"]) if row else None


def list_warehouses(*, include_inactive: bool = False) -> list[dict[str, Any]]:
    """按编码列出仓库主档。"""
    condition = "" if include_inactive else "WHERE is_active = 1"
    with connection_scope() as connection:
        rows = connection.execute(
            f"SELECT id, code, name, kind, location, is_active, created_at, updated_at "
            f"FROM warehouses {condition} ORDER BY code"
        ).fetchall()
    return [dict(row) for row in rows]


def create_warehouse(data: dict[str, Any]) -> dict[str, Any]:
    """新增仓库；数据库唯一约束负责阻止重复编码。"""
    with connection_scope() as connection:
        cursor = connection.execute(
            "INSERT INTO warehouses (code, name, kind, location) VALUES (?, ?, ?, ?)",
            (data["code"].strip().upper(), data["name"].strip(), data["kind"], data.get("location")),
        )
        row = connection.execute("SELECT * FROM warehouses WHERE id = ?", (cursor.lastrowid,)).fetchone()
    return dict(row)


def set_safety_stock(sku: str, warehouse_code: str, safety_stock: int) -> dict[str, Any] | None:
    """设置商品在指定仓库的警戒线；不存在仓位时不隐式创建库存。"""
    warehouse_code = warehouse_code.strip().upper()
    with connection_scope() as connection:
        cursor = connection.execute(
            "UPDATE inventory SET safety_stock = ?, updated_at = CURRENT_TIMESTAMP "
            "WHERE product_id = (SELECT id FROM products WHERE sku = ? AND is_active = 1) "
            "AND warehouse_id = (SELECT id FROM warehouses WHERE code = ? AND is_active = 1)",
            (safety_stock, sku.strip(), warehouse_code),
        )
        if cursor.rowcount == 0:
            return None
        row = connection.execute(
            "SELECT p.sku, p.name, w.code AS warehouse_code, i.on_hand, i.reserved, "
            "i.in_transit, i.safety_stock, i.on_hand - i.reserved AS available, i.updated_at "
            "FROM inventory i JOIN products p ON p.id = i.product_id "
            "JOIN warehouses w ON w.id = i.warehouse_id "
            "WHERE p.sku = ? AND w.code = ?",
            (sku.strip(), warehouse_code),
        ).fetchone()
    return dict(row)
