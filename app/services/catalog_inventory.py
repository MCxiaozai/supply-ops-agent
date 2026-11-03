"""商品和库存的受控写入服务。"""

from __future__ import annotations

import sqlite3
from typing import Any

from app.storage.database import connection_scope
from app.services.warehouses import warehouse_id_for_code


PRODUCT_FIELDS = (
    "name", "category", "brand", "manufacturer_part_number", "description",
    "capacity_gb", "ddr_generation", "speed_mts", "module_count", "module_type",
    "ecc", "registered", "form_factor", "voltage_v",
)


def _product_dict(row: sqlite3.Row) -> dict[str, Any]:
    """将数据库商品行转换为普通字典。"""
    return dict(row)


def create_product(data: dict[str, Any]) -> dict[str, Any]:
    """新增商品并返回保存后的商品信息。"""
    fields = ["sku", *PRODUCT_FIELDS]
    values = [data.get(field) for field in fields]
    placeholders = ", ".join("?" for _ in fields)
    with connection_scope() as connection:
        cursor = connection.execute(
            f"INSERT INTO products ({', '.join(fields)}) VALUES ({placeholders})", values
        )
        row = connection.execute(
            "SELECT * FROM products WHERE id = ?", (cursor.lastrowid,)
        ).fetchone()
    return _product_dict(row)


def update_product(sku: str, changes: dict[str, Any]) -> dict[str, Any] | None:
    """更新指定商品；无变化字段时只返回现有商品。"""
    if not changes:
        with connection_scope() as connection:
            row = connection.execute(
                "SELECT * FROM products WHERE sku = ? AND is_active = 1", (sku,)
            ).fetchone()
        return _product_dict(row) if row else None

    assignments = [f"{field} = ?" for field in changes]
    values = [*changes.values(), sku]
    with connection_scope() as connection:
        cursor = connection.execute(
            f"UPDATE products SET {', '.join(assignments)}, "
            "updated_at = CURRENT_TIMESTAMP WHERE sku = ? AND is_active = 1",
            values,
        )
        if cursor.rowcount == 0:
            return None
        row = connection.execute(
            "SELECT * FROM products WHERE sku = ?", (sku,)
        ).fetchone()
    return _product_dict(row)


def deactivate_product(sku: str) -> bool:
    """停用商品，保留关联库存和历史流水。"""
    with connection_scope() as connection:
        cursor = connection.execute(
            "UPDATE products SET is_active = 0, updated_at = CURRENT_TIMESTAMP "
            "WHERE sku = ? AND is_active = 1",
            (sku,),
        )
    return cursor.rowcount > 0


def apply_stock_movement(data: dict[str, Any]) -> dict[str, Any]:
    """在单个事务中更新库存并追加对应流水。"""
    sku = data["sku"]
    warehouse_code = data["warehouse_code"].strip().upper()
    movement_type = data["movement_type"]
    quantity = data.get("quantity")
    balance_after = None
    reference = data.get("reference")
    note = data.get("note")

    with connection_scope() as connection:
        product = connection.execute(
            "SELECT id FROM products WHERE sku = ? AND is_active = 1", (sku,)
        ).fetchone()
        if product is None:
            raise LookupError(f"未找到启用中的商品 SKU：{sku}")
        product_id = product["id"]
        warehouse_id = warehouse_id_for_code(connection, warehouse_code)
        if warehouse_id is None:
            raise LookupError(f"未找到启用中的仓库：{warehouse_code}")

        connection.execute(
            "INSERT INTO inventory (product_id, warehouse_id) VALUES (?, ?) "
            "ON CONFLICT(product_id, warehouse_id) DO NOTHING",
            (product_id, warehouse_id),
        )
        inventory = connection.execute(
            "SELECT * FROM inventory WHERE product_id = ? AND warehouse_id = ?",
            (product_id, warehouse_id),
        ).fetchone()
        on_hand = inventory["on_hand"]
        reserved = inventory["reserved"]
        in_transit = inventory["in_transit"]
        movement_quantity = quantity or 0

        if movement_type == "inbound":
            on_hand += movement_quantity
        elif movement_type == "outbound":
            if on_hand - reserved < movement_quantity:
                raise ValueError("可用库存不足，不能出库")
            on_hand -= movement_quantity
        elif movement_type == "reserve":
            if on_hand - reserved < movement_quantity:
                raise ValueError("可用库存不足，不能预留")
            reserved += movement_quantity
        elif movement_type == "release":
            if reserved < movement_quantity:
                raise ValueError("预留库存不足，不能释放")
            reserved -= movement_quantity
        elif movement_type == "transit_in":
            in_transit += movement_quantity
        elif movement_type == "transit_received":
            if in_transit < movement_quantity:
                raise ValueError("在途库存不足，不能确认到货")
            in_transit -= movement_quantity
            on_hand += movement_quantity
        elif movement_type == "adjustment":
            counted_on_hand = data["counted_on_hand"]
            if counted_on_hand < reserved:
                raise ValueError("盘点后的现货不能低于已预留数量")
            movement_quantity = abs(counted_on_hand - on_hand)
            if movement_quantity == 0:
                return {
                    "sku": sku,
                    "warehouse_code": warehouse_code,
                    "movement_type": movement_type,
                    "quantity": 0,
                    "balance_after": on_hand,
                    "on_hand": on_hand,
                    "reserved": reserved,
                    "in_transit": in_transit,
                    "safety_stock": inventory["safety_stock"],
                    "available": on_hand - reserved,
                    "movement_id": None,
                }
            on_hand = counted_on_hand
            balance_after = counted_on_hand
            note = f"盘点调整：现货调整为 {counted_on_hand}。{note or ''}".strip()
        else:
            raise ValueError(f"不支持的库存操作：{movement_type}")

        connection.execute(
            "UPDATE inventory SET on_hand = ?, reserved = ?, in_transit = ?, "
            "updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (on_hand, reserved, in_transit, inventory["id"]),
        )
        cursor = connection.execute(
            "INSERT INTO stock_movements "
            "(product_id, warehouse_id, movement_type, quantity, balance_after, reference, note) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (product_id, warehouse_id, movement_type, movement_quantity,
             balance_after, reference, note),
        )
        return {
            "sku": sku,
            "warehouse_code": warehouse_code,
            "movement_type": movement_type,
            "quantity": movement_quantity,
            "balance_after": balance_after,
            "on_hand": on_hand,
            "reserved": reserved,
            "in_transit": in_transit,
            "safety_stock": inventory["safety_stock"],
            "available": on_hand - reserved,
            "movement_id": cursor.lastrowid,
        }


def import_products(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """在单个事务中导入商品；遇到重复 SKU 时整批回滚。"""
    if not rows:
        return {"imported": 0}
    fields = ["sku", *PRODUCT_FIELDS]
    placeholders = ", ".join("?" for _ in fields)
    values = [[row.get(field) for field in fields] for row in rows]
    with connection_scope() as connection:
        connection.executemany(
            f"INSERT INTO products ({', '.join(fields)}) VALUES ({placeholders})", values
        )
    return {"imported": len(rows)}


def import_opening_inventory(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """导入初始库存；已有商品仓库记录不会被覆盖。"""
    imported = 0
    with connection_scope() as connection:
        for row in rows:
            product = connection.execute(
                "SELECT id FROM products WHERE sku = ? AND is_active = 1", (row["sku"],)
            ).fetchone()
            if product is None:
                raise LookupError(f"未找到启用中的商品 SKU：{row['sku']}")
            product_id = product["id"]
            warehouse_code = row["warehouse_code"].strip().upper()
            warehouse_id = warehouse_id_for_code(connection, warehouse_code)
            if warehouse_id is None:
                raise LookupError(f"未找到启用中的仓库：{warehouse_code}")
            exists = connection.execute(
                "SELECT 1 FROM inventory WHERE product_id = ? AND warehouse_id = ?",
                (product_id, warehouse_id),
            ).fetchone()
            if exists:
                raise ValueError(
                    f"商品 {row['sku']} 在仓库 {row['warehouse_code']} 已有库存记录；"
                    "初始库存导入不会覆盖现有库存"
                )
            on_hand = row["on_hand"]
            in_transit = row.get("in_transit", 0)
            connection.execute(
                "INSERT INTO inventory "
                "(product_id, warehouse_id, on_hand, in_transit, safety_stock) VALUES (?, ?, ?, ?, ?)",
                (product_id, warehouse_id, on_hand, in_transit, row.get("safety_stock", 0)),
            )
            if on_hand > 0:
                connection.execute(
                    "INSERT INTO stock_movements "
                    "(product_id, warehouse_id, movement_type, quantity, balance_after, reference, note) "
                    "VALUES (?, ?, 'adjustment', ?, ?, ?, ?)",
                    (product_id, warehouse_id, on_hand, on_hand,
                     "opening-import", "初始库存导入"),
                )
            if in_transit > 0:
                connection.execute(
                    "INSERT INTO stock_movements "
                    "(product_id, warehouse_id, movement_type, quantity, reference, note) "
                    "VALUES (?, ?, 'transit_in', ?, ?, ?)",
                    (product_id, warehouse_id, in_transit, "opening-import", "初始在途库存导入"),
                )
            imported += 1
    return {"imported": imported}
