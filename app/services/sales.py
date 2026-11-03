"""销售订单写入、查询和汇总服务。"""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from app.storage.database import connection_scope


ACTIVE_SALE_STATUSES = (
    "paid", "shipped", "completed", "partially_refunded", "refunded"
)


def _money(cents: int) -> str:
    """把整数分格式化为两位小数的金额字符串。"""
    return f"{cents // 100}.{cents % 100:02d}"


def _order_detail(connection: sqlite3.Connection, order_id: int) -> dict[str, Any]:
    """读取订单及其商品明细，并计算订单金额。"""
    order = connection.execute(
        "SELECT * FROM sales_orders WHERE id = ?", (order_id,)
    ).fetchone()
    items = connection.execute(
        """
        SELECT id, sku_snapshot AS sku, product_name_snapshot AS product_name,
               quantity, returned_quantity, unit_price_cents, discount_cents
        FROM sales_order_items WHERE order_id = ? ORDER BY id
        """,
        (order_id,),
    ).fetchall()
    item_details = []
    for item in items:
        allocations = connection.execute(
            "SELECT w.code AS warehouse_code, quantity, shipped_quantity "
            "FROM sales_order_item_allocations a JOIN warehouses w ON w.id = a.warehouse_id "
            "WHERE order_item_id = ? ORDER BY w.code",
            (item["id"],),
        ).fetchall()
        item_details.append(
            {
                "sku": item["sku"],
                "product_name": item["product_name"],
                "quantity": item["quantity"],
                "returned_quantity": item["returned_quantity"],
                "unit_price": _money(item["unit_price_cents"]),
                "discount_amount": _money(item["discount_cents"]),
                "allocations": [dict(allocation) for allocation in allocations],
            }
        )
    gross_cents = sum(item["quantity"] * item["unit_price_cents"] for item in items)
    discount_cents = sum(item["discount_cents"] for item in items)
    net_cents = gross_cents - discount_cents
    result = dict(order)
    result.update(
        gross_amount=_money(gross_cents),
        discount_amount=_money(discount_cents),
        refunded_amount=_money(order["refunded_amount_cents"]),
        net_amount=_money(max(0, net_cents - order["refunded_amount_cents"])),
        items=item_details,
    )
    result.pop("refunded_amount_cents", None)
    result.pop("inventory_synced", None)
    return result


def _reserve_order_item(
    connection: sqlite3.Connection,
    order_item_id: int,
    product_id: int,
    quantity: int,
    order_no: str,
    warehouse_code: str | None = None,
) -> None:
    """按指定仓库或仓库编码顺序分配可用库存，并记录预留流水。"""
    existing = connection.execute(
        "SELECT a.warehouse_id, w.code AS warehouse_code, a.quantity "
        "FROM sales_order_item_allocations a JOIN warehouses w ON w.id = a.warehouse_id "
        "WHERE a.order_item_id = ? ORDER BY w.code",
        (order_item_id,),
    ).fetchall()
    if existing:
        # 待付款时已指定的仓库先保存分配；付款后再实际预留该仓库存。
        if sum(row["quantity"] for row in existing) != quantity:
            raise ValueError(f"订单 {order_no} 的仓库分配数量与商品数量不一致")
        for allocation in existing:
            stock = connection.execute(
                "SELECT id, on_hand, reserved FROM inventory "
                "WHERE product_id = ? AND warehouse_id = ?",
                (product_id, allocation["warehouse_id"]),
            ).fetchone()
            needed = allocation["quantity"]
            if stock is None or stock["on_hand"] - stock["reserved"] < needed:
                raise ValueError(
                    f"商品在仓库 {allocation['warehouse_code']} 的可用库存不足，"
                    f"订单 {order_no} 无法预留所需数量 {needed}"
                )
            connection.execute(
                "UPDATE inventory SET reserved = reserved + ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (needed, stock["id"]),
            )
            connection.execute(
                "INSERT INTO stock_movements "
                "(product_id, warehouse_id, movement_type, quantity, reference, note) "
                "VALUES (?, ?, 'reserve', ?, ?, ?)",
                (product_id, allocation["warehouse_id"], needed, order_no, "销售订单预留库存"),
            )
        return
    if warehouse_code:
        warehouses = connection.execute(
            "SELECT i.id, w.id AS warehouse_id, w.code AS warehouse_code, i.on_hand, i.reserved "
            "FROM inventory i JOIN warehouses w ON w.id = i.warehouse_id "
            "WHERE i.product_id = ? AND w.code = ?",
            (product_id, warehouse_code),
        ).fetchall()
    else:
        warehouses = connection.execute(
            "SELECT i.id, w.id AS warehouse_id, w.code AS warehouse_code, i.on_hand, i.reserved "
            "FROM inventory i JOIN warehouses w ON w.id = i.warehouse_id "
            "WHERE i.product_id = ? ORDER BY w.code",
            (product_id,),
        ).fetchall()
    remaining = quantity
    for warehouse in warehouses:
        available = warehouse["on_hand"] - warehouse["reserved"]
        allocated = min(remaining, available)
        if allocated <= 0:
            continue
        connection.execute(
            "UPDATE inventory SET reserved = reserved + ?, updated_at = CURRENT_TIMESTAMP "
            "WHERE id = ?",
            (allocated, warehouse["id"]),
        )
        connection.execute(
            "INSERT INTO sales_order_item_allocations "
            "(order_item_id, warehouse_id, quantity) VALUES (?, ?, ?)",
            (order_item_id, warehouse["warehouse_id"], allocated),
        )
        connection.execute(
            "INSERT INTO stock_movements "
            "(product_id, warehouse_id, movement_type, quantity, reference, note) "
            "VALUES (?, ?, 'reserve', ?, ?, ?)",
            (product_id, warehouse["warehouse_id"], allocated, order_no, "销售订单预留库存"),
        )
        remaining -= allocated
        if remaining == 0:
            return
    if warehouse_code:
        raise ValueError(
            f"商品在仓库 {warehouse_code} 的可用库存不足，订单 {order_no} 无法预留所需数量 {quantity}"
        )
    raise ValueError(f"商品库存不足，订单 {order_no} 无法预留所需数量 {quantity}")


def _record_imported_allocation(
    connection: sqlite3.Connection,
    order_item_id: int,
    product_id: int,
    quantity: int,
    order_no: str,
    warehouse_code: str,
    status: str,
) -> None:
    """为不联动库存的导入订单记录人工提供的仓库归属。"""
    warehouse = connection.execute(
        "SELECT warehouse_id FROM inventory WHERE product_id = ? "
        "AND warehouse_id = (SELECT id FROM warehouses WHERE code = ? AND is_active = 1) LIMIT 1",
        (product_id, warehouse_code),
    ).fetchone()
    if warehouse is None:
        raise ValueError(f"商品没有仓库 {warehouse_code} 的库存档案，订单 {order_no} 无法记录仓库归属")
    shipped_quantity = quantity if status in {
        "shipped", "completed", "partially_refunded", "refunded"
    } else 0
    connection.execute(
        "INSERT INTO sales_order_item_allocations "
        "(order_item_id, warehouse_id, quantity, shipped_quantity) VALUES (?, ?, ?, ?)",
        (order_item_id, warehouse["warehouse_id"], quantity, shipped_quantity),
    )


def _ship_order(connection: sqlite3.Connection, order_id: int, order_no: str) -> None:
    """扣减订单预留的现货，并记录出库和释放预留流水。"""
    allocations = connection.execute(
        "SELECT a.id, a.warehouse_id, w.code AS warehouse_code, a.quantity, a.shipped_quantity, "
        "i.product_id, i.sku_snapshot "
        "FROM sales_order_item_allocations a "
        "JOIN warehouses w ON w.id = a.warehouse_id "
        "JOIN sales_order_items i ON i.id = a.order_item_id "
        "WHERE i.order_id = ? ORDER BY a.id",
        (order_id,),
    ).fetchall()
    if not allocations:
        raise ValueError(f"订单 {order_no} 没有已预留的库存，不能发货")
    for allocation in allocations:
        quantity = allocation["quantity"] - allocation["shipped_quantity"]
        if quantity == 0:
            continue
        cursor = connection.execute(
            "UPDATE inventory SET on_hand = on_hand - ?, reserved = reserved - ?, "
            "updated_at = CURRENT_TIMESTAMP WHERE product_id = ? AND warehouse_id = ? "
            "AND on_hand >= ? AND reserved >= ?",
            (
                quantity, quantity, allocation["product_id"],
                allocation["warehouse_id"], quantity, quantity,
            ),
        )
        if cursor.rowcount != 1:
            raise ValueError(
                f"订单 {order_no} 在仓库 {allocation['warehouse_code']} 的预留库存已变化，不能发货"
            )
        connection.execute(
            "INSERT INTO stock_movements "
            "(product_id, warehouse_id, movement_type, quantity, reference, note) "
            "VALUES (?, ?, 'outbound', ?, ?, ?)",
            (
                allocation["product_id"], allocation["warehouse_id"],
                quantity, order_no, f"销售订单 {order_no} 发货（{allocation['sku_snapshot']}）",
            ),
        )
        connection.execute(
            "INSERT INTO stock_movements "
            "(product_id, warehouse_id, movement_type, quantity, reference, note) "
            "VALUES (?, ?, 'release', ?, ?, ?)",
            (
                allocation["product_id"], allocation["warehouse_id"],
                quantity, order_no, "发货时同步释放订单预留",
            ),
        )
        connection.execute(
            "UPDATE sales_order_item_allocations SET shipped_quantity = quantity WHERE id = ?",
            (allocation["id"],),
        )


def _release_order_reservations(
    connection: sqlite3.Connection, order_id: int, order_no: str
) -> None:
    """取消订单时释放尚未发货的预留库存。"""
    allocations = connection.execute(
        "SELECT a.id, a.warehouse_id, w.code AS warehouse_code, a.quantity, a.shipped_quantity, i.product_id "
        "FROM sales_order_item_allocations a "
        "JOIN warehouses w ON w.id = a.warehouse_id "
        "JOIN sales_order_items i ON i.id = a.order_item_id "
        "WHERE i.order_id = ? ORDER BY a.id",
        (order_id,),
    ).fetchall()
    for allocation in allocations:
        quantity = allocation["quantity"] - allocation["shipped_quantity"]
        if quantity == 0:
            continue
        cursor = connection.execute(
            "UPDATE inventory SET reserved = reserved - ?, updated_at = CURRENT_TIMESTAMP "
            "WHERE product_id = ? AND warehouse_id = ? AND reserved >= ?",
            (quantity, allocation["product_id"], allocation["warehouse_id"], quantity),
        )
        if cursor.rowcount != 1:
            raise ValueError(
                f"订单 {order_no} 在仓库 {allocation['warehouse_code']} 的预留库存已变化，不能取消"
            )
        connection.execute(
            "INSERT INTO stock_movements "
            "(product_id, warehouse_id, movement_type, quantity, reference, note) "
            "VALUES (?, ?, 'release', ?, ?, ?)",
            (
                allocation["product_id"], allocation["warehouse_id"],
                quantity, order_no, "取消销售订单并释放预留库存",
            ),
        )


def create_sales_orders(
    orders: list[dict[str, Any]], *, sync_inventory: bool = False
) -> dict[str, Any]:
    """在单个事务中新增一批订单，任意一条失败则整批回滚。"""
    created_ids: list[int] = []
    with connection_scope() as connection:
        for order in orders:
            line_totals = sum(
                item["quantity"] * item["unit_price_cents"] - item["discount_cents"]
                for item in order["items"]
            )
            if order["refunded_amount_cents"] > line_totals:
                raise ValueError(f"订单 {order['order_no']} 的退款金额不能超过折后金额")
            cursor = connection.execute(
                """
                INSERT INTO sales_orders
                    (order_no, channel, status, order_time, currency,
                     refunded_amount_cents, inventory_synced, memo)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    order["order_no"], order["channel"], order["status"],
                    order["order_time"], order["currency"],
                    order["refunded_amount_cents"], int(sync_inventory), order.get("memo"),
                ),
            )
            order_id = cursor.lastrowid
            created_ids.append(order_id)
            for item in order["items"]:
                product = connection.execute(
                    "SELECT id, sku, name FROM products WHERE sku = ?", (item["sku"],)
                ).fetchone()
                if product is None:
                    raise LookupError(
                        f"订单 {order['order_no']} 中的商品 SKU 不存在：{item['sku']}"
                    )
                if item["returned_quantity"] > item["quantity"]:
                    raise ValueError(
                        f"订单 {order['order_no']} 的退货数量不能超过销售数量"
                    )
                item_cursor = connection.execute(
                    """
                    INSERT INTO sales_order_items
                        (order_id, product_id, sku_snapshot, product_name_snapshot,
                         quantity, returned_quantity, unit_price_cents, discount_cents)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        order_id, product["id"], product["sku"], product["name"],
                        item["quantity"], item["returned_quantity"],
                        item["unit_price_cents"], item["discount_cents"],
                    ),
                )
                if sync_inventory and order["status"] in {
                    "paid", "shipped", "completed", "partially_refunded", "refunded"
                }:
                    _reserve_order_item(
                        connection, item_cursor.lastrowid, product["id"],
                        item["quantity"], order["order_no"], item.get("warehouse_code"),
                    )
                elif item.get("warehouse_code"):
                    _record_imported_allocation(
                        connection, item_cursor.lastrowid, product["id"],
                        item["quantity"], order["order_no"],
                        item["warehouse_code"], order["status"],
                    )
            if sync_inventory and order["status"] in {
                "shipped", "completed", "partially_refunded", "refunded"
            }:
                _ship_order(connection, order_id, order["order_no"])
    return {"created": len(created_ids), "order_ids": created_ids}


def update_sales_order(order_no: str, changes: dict[str, Any]) -> dict[str, Any] | None:
    """更新订单状态、退款金额或备注。"""
    if not changes:
        return None
    with connection_scope() as connection:
        order = connection.execute(
            "SELECT id, status, refunded_amount_cents, inventory_synced "
            "FROM sales_orders WHERE order_no = ?",
            (order_no,),
        ).fetchone()
        if order is None:
            return None
        total = connection.execute(
            """
            SELECT COALESCE(SUM(quantity * unit_price_cents - discount_cents), 0)
            FROM sales_order_items WHERE order_id = ?
            """,
            (order["id"],),
        ).fetchone()[0]
        status = changes.get("status", order["status"])
        previous_status = order["status"]
        allowed_transitions = {
            "pending": {"pending", "paid", "shipped", "cancelled"},
            "paid": {"paid", "shipped", "cancelled"},
            "shipped": {"shipped", "completed", "partially_refunded", "refunded"},
            "completed": {"completed", "partially_refunded", "refunded"},
            "partially_refunded": {"partially_refunded", "refunded"},
            "refunded": {"refunded"},
            "cancelled": {"cancelled"},
        }
        if status not in allowed_transitions[previous_status]:
            raise ValueError(f"不允许订单状态从 {previous_status} 变更为 {status}")
        refunded_cents = changes.get(
            "refunded_amount_cents", order["refunded_amount_cents"]
        )
        if refunded_cents > total:
            raise ValueError("退款金额不能超过订单折后金额")
        if status == "refunded" and refunded_cents != total:
            raise ValueError("全额退款订单的退款金额必须等于订单折后金额")
        if status == "partially_refunded" and not (0 < refunded_cents < total):
            raise ValueError("部分退款订单的退款金额必须大于 0 且小于订单折后金额")
        if status not in {"partially_refunded", "refunded"} and refunded_cents != 0:
            raise ValueError("只有退款状态的订单可以保留退款金额")

        if order["inventory_synced"] and status != previous_status:
            if status == "paid":
                items = connection.execute(
                    "SELECT id, product_id, quantity FROM sales_order_items WHERE order_id = ?",
                    (order["id"],),
                ).fetchall()
                for item in items:
                    _reserve_order_item(
                        connection, item["id"], item["product_id"],
                        item["quantity"], order_no,
                    )
            elif status == "shipped":
                if previous_status == "pending":
                    items = connection.execute(
                        "SELECT id, product_id, quantity FROM sales_order_items WHERE order_id = ?",
                        (order["id"],),
                    ).fetchall()
                    for item in items:
                        _reserve_order_item(
                            connection, item["id"], item["product_id"],
                            item["quantity"], order_no,
                        )
                _ship_order(connection, order["id"], order_no)
            elif status == "cancelled" and previous_status == "paid":
                _release_order_reservations(connection, order["id"], order_no)
        assignments = [f"{field} = ?" for field in changes]
        connection.execute(
            f"UPDATE sales_orders SET {', '.join(assignments)}, "
            "updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            [*changes.values(), order["id"]],
        )
        return _order_detail(connection, order["id"])


def get_sales_order(order_no: str) -> dict[str, Any] | None:
    """按订单号读取订单及商品明细。"""
    with connection_scope() as connection:
        row = connection.execute(
            "SELECT id FROM sales_orders WHERE order_no = ?", (order_no,)
        ).fetchone()
        return _order_detail(connection, row["id"]) if row else None


def list_sales_orders(
    start_date: date | None,
    end_date: date | None,
    status: str | None,
    limit: int,
    offset: int,
) -> dict[str, Any]:
    """按日期和状态分页查询订单。"""
    conditions: list[str] = []
    parameters: list[Any] = []
    if start_date:
        conditions.append("substr(order_time, 1, 10) >= ?")
        parameters.append(start_date.isoformat())
    if end_date:
        conditions.append("substr(order_time, 1, 10) <= ?")
        parameters.append(end_date.isoformat())
    if status:
        conditions.append("status = ?")
        parameters.append(status)
    where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    with connection_scope() as connection:
        total = connection.execute(
            f"SELECT COUNT(*) FROM sales_orders {where_clause}", parameters
        ).fetchone()[0]
        rows = connection.execute(
            f"SELECT id FROM sales_orders {where_clause} "
            "ORDER BY order_time DESC, id DESC LIMIT ? OFFSET ?",
            [*parameters, limit, offset],
        ).fetchall()
        items = [_order_detail(connection, row["id"]) for row in rows]
    return {"total": total, "items": items}


def sales_summary(start_date: date, end_date: date) -> dict[str, Any]:
    """按业务日期汇总有效订单的销售额、退款和净销量。"""
    placeholders = ", ".join("?" for _ in ACTIVE_SALE_STATUSES)
    parameters = [start_date.isoformat(), end_date.isoformat(), *ACTIVE_SALE_STATUSES]
    with connection_scope() as connection:
        rows = connection.execute(
            f"""
            WITH order_totals AS (
                SELECT o.id, substr(o.order_time, 1, 10) AS sale_date,
                       o.status, o.refunded_amount_cents,
                       SUM(i.quantity * i.unit_price_cents) AS gross_cents,
                       SUM(i.discount_cents) AS discount_cents,
                       SUM(i.quantity - i.returned_quantity) AS units
                FROM sales_orders o
                JOIN sales_order_items i ON i.order_id = o.id
                WHERE substr(o.order_time, 1, 10) BETWEEN ? AND ?
                  AND o.status IN ({placeholders})
                GROUP BY o.id
            )
            SELECT sale_date, COUNT(*) AS order_count,
                   SUM(gross_cents) AS gross_cents,
                   SUM(discount_cents) AS discount_cents,
                   SUM(refunded_amount_cents) AS refunded_cents,
                   SUM(MAX(0, gross_cents - discount_cents - refunded_amount_cents)) AS net_cents,
                   SUM(units) AS units
            FROM order_totals GROUP BY sale_date ORDER BY sale_date
            """,
            parameters,
        ).fetchall()
        product_rows = connection.execute(
            f"""
            SELECT i.sku_snapshot AS sku, i.product_name_snapshot AS product_name,
                   SUM(i.quantity - i.returned_quantity) AS units,
                   SUM(i.quantity * i.unit_price_cents - i.discount_cents) AS amount_cents
            FROM sales_orders o JOIN sales_order_items i ON i.order_id = o.id
            WHERE substr(o.order_time, 1, 10) BETWEEN ? AND ?
              AND o.status IN ({placeholders})
            GROUP BY i.sku_snapshot, i.product_name_snapshot
            ORDER BY amount_cents DESC, units DESC LIMIT 10
            """,
            parameters,
        ).fetchall()

    daily = [
        {
            "date": row["sale_date"],
            "order_count": row["order_count"],
            "gross_sales": _money(row["gross_cents"]),
            "discount_amount": _money(row["discount_cents"]),
            "refund_amount": _money(row["refunded_cents"]),
            "net_sales": _money(row["net_cents"]),
            "units_sold": row["units"],
        }
        for row in rows
    ]
    return {
        "start_date": start_date.isoformat(),
        "end_date": end_date.isoformat(),
        "currency": "CNY",
        "totals": {
            "order_count": sum(row["order_count"] for row in daily),
            "gross_sales": _money(sum(row["gross_cents"] for row in rows)),
            "discount_amount": _money(sum(row["discount_cents"] for row in rows)),
            "refund_amount": _money(sum(row["refunded_cents"] for row in rows)),
            "net_sales": _money(sum(row["net_cents"] for row in rows)),
            "units_sold": sum(row["units_sold"] for row in daily),
        },
        "daily": daily,
        "top_products": [
            {
                "sku": row["sku"],
                "product_name": row["product_name"],
                "units_sold": row["units"],
                "sales_after_discount_before_refunds": _money(row["amount_cents"]),
            }
            for row in product_rows
        ],
        "included_statuses": list(ACTIVE_SALE_STATUSES),
    }


def get_promotion_price_candidates(
    *, as_of_date: date | None = None, limit: int = 10
) -> dict[str, Any]:
    """只依据本地订单价格，筛选近期成交单价低于前一周的自有商品。"""
    as_of_date = as_of_date or datetime.now(ZoneInfo("Asia/Shanghai")).date()
    recent_end = as_of_date - timedelta(days=1)
    recent_start = recent_end - timedelta(days=6)
    previous_end = recent_start - timedelta(days=1)
    previous_start = previous_end - timedelta(days=6)
    placeholders = ", ".join("?" for _ in ACTIVE_SALE_STATUSES)
    with connection_scope() as connection:
        rows = connection.execute(
            f"""
            WITH own_sales AS (
                SELECT p.sku, p.name AS product_name,
                       substr(o.order_time, 1, 10) AS sale_date,
                       MAX(i.quantity - i.returned_quantity, 0) AS net_quantity,
                       CASE WHEN i.quantity > 0 THEN CAST(
                           (i.quantity * i.unit_price_cents - i.discount_cents)
                           * MAX(i.quantity - i.returned_quantity, 0) / i.quantity
                           AS INTEGER
                       ) ELSE 0 END AS net_amount_cents
                FROM sales_orders o
                JOIN sales_order_items i ON i.order_id = o.id
                JOIN products p ON p.id = i.product_id
                WHERE substr(o.order_time, 1, 10) BETWEEN ? AND ?
                  AND o.status IN ({placeholders})
                  AND p.is_active = 1
            ),
            period_prices AS (
                SELECT sku, product_name,
                       SUM(CASE WHEN sale_date BETWEEN ? AND ? THEN net_amount_cents ELSE 0 END) AS recent_amount,
                       SUM(CASE WHEN sale_date BETWEEN ? AND ? THEN net_quantity ELSE 0 END) AS recent_quantity,
                       SUM(CASE WHEN sale_date BETWEEN ? AND ? THEN net_amount_cents ELSE 0 END) AS previous_amount,
                       SUM(CASE WHEN sale_date BETWEEN ? AND ? THEN net_quantity ELSE 0 END) AS previous_quantity
                FROM own_sales
                GROUP BY sku, product_name
            )
            SELECT sku, product_name,
                   ROUND(1.0 * recent_amount / recent_quantity) AS current_unit_price_cents,
                   ROUND(1.0 * previous_amount / previous_quantity) AS previous_unit_price_cents,
                   ROUND((1.0 * recent_amount / recent_quantity - 1.0 * previous_amount / previous_quantity)
                         * 100.0 / (1.0 * previous_amount / previous_quantity), 2) AS change_percent
            FROM period_prices
            WHERE recent_quantity > 0 AND previous_quantity > 0
              AND recent_amount * previous_quantity < previous_amount * recent_quantity
            ORDER BY change_percent ASC, sku COLLATE NOCASE
            LIMIT ?
            """,
            [
                previous_start.isoformat(), recent_end.isoformat(), *ACTIVE_SALE_STATUSES,
                recent_start.isoformat(), recent_end.isoformat(),
                recent_start.isoformat(), recent_end.isoformat(),
                previous_start.isoformat(), previous_end.isoformat(),
                previous_start.isoformat(), previous_end.isoformat(),
                limit,
            ],
        ).fetchall()

    candidates = [
        {
            "sku": row["sku"],
            "product_name": row["product_name"],
            "current_unit_price": _money(int(row["current_unit_price_cents"])),
            "previous_unit_price": _money(int(row["previous_unit_price_cents"])),
            "change_percent": float(row["change_percent"]),
            "currency": "CNY",
        }
        for row in rows
    ]
    return {
        "as_of_date": as_of_date.isoformat(),
        "recent_period": {"start_date": recent_start.isoformat(), "end_date": recent_end.isoformat()},
        "previous_period": {"start_date": previous_start.isoformat(), "end_date": previous_end.isoformat()},
        "pricing_basis": "本地销售订单的折后实际成交单价均值；仅返回近 7 天低于前 7 天的在售商品",
        "items": candidates,
        "total": len(candidates),
    }
