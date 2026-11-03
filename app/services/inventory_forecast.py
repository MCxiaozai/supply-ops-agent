"""按商品和仓库近期已发货销量估算库存可支撑天数及逐日库存。"""

from __future__ import annotations

from datetime import datetime, timedelta
from math import ceil
from typing import Any
from zoneinfo import ZoneInfo

from app.storage.database import connection_scope


FORECAST_CAVEAT = (
    "这是按商品和仓库的近期已发货订单估算；没有仓库归属的历史订单不会分摊到各仓，"
    "退货按订单明细比例分摊。促销、大单、缺货或需求变化都会影响结果。"
)
MIN_SALES_DAYS = 3
SHIPPED_STATUSES = ("shipped", "completed", "partially_refunded", "refunded")


def build_inventory_forecast(
    *,
    days: int = 30,
    horizon: int = 14,
    sku: str | None = None,
    limit: int = 50,
    only_risky: bool = False,
) -> dict[str, Any]:
    """按商品 × 仓库统计有归属的已发货销量，并与该仓可用库存比较。"""
    days = max(7, min(int(days), 90))
    horizon = max(1, min(int(horizon), 60))
    limit = max(1, min(int(limit), 200))

    timezone = ZoneInfo("Asia/Shanghai")
    as_of = datetime.now(timezone).date()
    # 只统计完整自然日，避免把今天尚未结束的销量当成全天需求。
    window_end = as_of - timedelta(days=1)
    start_date = window_end - timedelta(days=days - 1)
    sku_filter = "AND p.sku = ?" if sku and sku.strip() else ""
    with connection_scope() as connection:
        stock_rows = connection.execute(
            f"""
            SELECT p.id AS product_id, p.sku, p.name AS product_name,
                   w.code AS warehouse_code, i.on_hand, i.reserved, i.in_transit,
                   i.safety_stock, (i.on_hand - i.reserved) AS available
            FROM inventory i
            JOIN products p ON p.id = i.product_id
            JOIN warehouses w ON w.id = i.warehouse_id
            WHERE p.is_active = 1 {sku_filter}
            ORDER BY available ASC, p.sku, w.code
            """,
            [sku.strip()] if sku_filter else [],
        ).fetchall()

        # 分配表同时覆盖实时订单的自动仓库分配和 CSV 中明确提供的仓库。
        sales_rows = connection.execute(
            """
            SELECT i.product_id, w.code AS warehouse_code,
                   SUM(a.shipped_quantity * (i.quantity - i.returned_quantity) * 1.0
                       / i.quantity) AS net_units,
                   COUNT(DISTINCT CASE WHEN a.shipped_quantity > 0
                       THEN substr(o.order_time, 1, 10) END) AS sales_days
            FROM sales_orders o
            JOIN sales_order_items i ON i.order_id = o.id
            JOIN sales_order_item_allocations a ON a.order_item_id = i.id
            JOIN warehouses w ON w.id = a.warehouse_id
            WHERE o.status IN (?, ?, ?, ?)
              AND substr(o.order_time, 1, 10) BETWEEN ? AND ?
              AND a.shipped_quantity > 0
            GROUP BY i.product_id, a.warehouse_id, w.code
            """,
            [*SHIPPED_STATUSES, start_date.isoformat(), window_end.isoformat()],
        ).fetchall()

        # 没有分配记录的历史销量不能安全地归到某个仓库，因此单独统计并标为数据缺口。
        unmapped_rows = connection.execute(
            f"""
            SELECT i.product_id, p.sku,
                   SUM(i.quantity - i.returned_quantity) AS units,
                   COUNT(DISTINCT i.id) AS item_count
            FROM sales_orders o
            JOIN sales_order_items i ON i.order_id = o.id
            JOIN products p ON p.id = i.product_id
            WHERE o.status IN (?, ?, ?, ?)
              AND substr(o.order_time, 1, 10) BETWEEN ? AND ?
              AND i.quantity > i.returned_quantity
              AND NOT EXISTS (
                  SELECT 1 FROM sales_order_item_allocations a WHERE a.order_item_id = i.id
              )
              {sku_filter}
            GROUP BY i.product_id, p.sku
            """,
            [*SHIPPED_STATUSES, start_date.isoformat(), window_end.isoformat(),
             *([sku.strip()] if sku_filter else [])],
        ).fetchall()

    sales = {
        (row["product_id"], row["warehouse_code"]): {
            "units": max(0, round(float(row["net_units"] or 0))),
            "sales_days": int(row["sales_days"] or 0),
        }
        for row in sales_rows
    }
    unmapped = {row["product_id"]: row for row in unmapped_rows}

    items: list[dict[str, Any]] = []
    for row in stock_rows:
        available = int(row["available"] or 0)
        sale = sales.get((row["product_id"], row["warehouse_code"]), {})
        units_shipped = int(sale.get("units", 0))
        sales_days = int(sale.get("sales_days", 0))
        missing = unmapped.get(row["product_id"])
        daily_demand = round(units_shipped / days, 2)
        days_of_cover: float | None = None
        estimated_stockout_date: str | None = None
        estimated_safety_stock_date: str | None = None
        days_until_safety_stock: int | None = None
        safety_stock = int(row["safety_stock"] or 0)
        daily_projection: list[dict[str, Any]] = []

        # 当前已到警戒线时，直接使用今天作为首次告警日期。
        if safety_stock > 0 and available <= safety_stock:
            estimated_safety_stock_date = as_of.isoformat()
            days_until_safety_stock = 0

        if available <= 0:
            status = "out_of_stock"
        elif missing:
            # 未归属销量可能来自该 SKU 的任一仓，暂停该 SKU 的分仓耗尽日期估算。
            status = "warehouse_data_incomplete"
        elif sales_days < MIN_SALES_DAYS:
            status = "no_recent_sales" if units_shipped == 0 else "insufficient_data"
        else:
            days_of_cover = round(available / daily_demand, 1) if daily_demand > 0 else None
            if days_of_cover is not None:
                estimated_stockout_date = (
                    as_of + timedelta(days=max(0, ceil(available / daily_demand)))
                ).isoformat()
            if days_of_cover is None:
                status = "no_recent_sales"
            elif days_of_cover <= 7:
                status = "urgent"
            elif days_of_cover <= horizon:
                status = "watch"
            else:
                status = "healthy"

            # 按同一日均需求逐日递减可用库存，保留小数代表统计期望值。
            for days_ahead in range(1, horizon + 1):
                projected_available = round(max(0.0, available - daily_demand * days_ahead), 1)
                projection_date = as_of + timedelta(days=days_ahead)
                below_safety_stock = safety_stock > 0 and projected_available <= safety_stock
                daily_projection.append({
                    "days_ahead": days_ahead,
                    "date": projection_date.isoformat(),
                    "projected_available": projected_available,
                    "safety_stock": safety_stock,
                    "below_safety_stock": below_safety_stock,
                })
                if below_safety_stock and estimated_safety_stock_date is None:
                    estimated_safety_stock_date = projection_date.isoformat()
                    days_until_safety_stock = days_ahead

        items.append(
            {
                "sku": row["sku"],
                "product_name": row["product_name"],
                "warehouse_code": row["warehouse_code"],
                "on_hand": int(row["on_hand"] or 0),
                "reserved": int(row["reserved"] or 0),
                "available": available,
                "in_transit": int(row["in_transit"] or 0),
                "units_shipped": units_shipped,
                "sales_days": sales_days,
                "unmapped_sales_units": int(missing["units"] or 0) if missing else 0,
                "unmapped_sales_items": int(missing["item_count"] or 0) if missing else 0,
                "daily_demand": daily_demand,
                "days_of_cover": days_of_cover,
                "estimated_stockout_date": estimated_stockout_date,
                "safety_stock": safety_stock,
                "estimated_safety_stock_date": estimated_safety_stock_date,
                "days_until_safety_stock": days_until_safety_stock,
                "daily_projection": daily_projection,
                "status": status,
            }
        )

    status_priority = {
        "out_of_stock": 0, "urgent": 1, "watch": 2, "warehouse_data_incomplete": 3,
        "healthy": 4, "insufficient_data": 5, "no_recent_sales": 6,
    }
    items.sort(
        key=lambda item: (
            status_priority.get(item["status"], 7),
            item["days_of_cover"] if item["days_of_cover"] is not None else float("inf"),
            item["available"], item["sku"], item["warehouse_code"],
        )
    )
    risk_statuses = {"out_of_stock", "urgent", "watch"}
    risky_items = [item for item in items if item["status"] in risk_statuses]
    shown = risky_items if only_risky else items
    unmapped_units = sum(int(row["units"] or 0) for row in unmapped_rows)

    return {
        "method": "warehouse_allocated_shipped_units_rolling_average",
        "as_of_date": as_of.isoformat(),
        "window_start": start_date.isoformat(),
        "window_end": window_end.isoformat(),
        "window_days": days,
        "horizon_days": horizon,
        "minimum_sales_days": MIN_SALES_DAYS,
        "summary": {
            "product_count": len({item["sku"] for item in items}),
            "warehouse_item_count": len(items),
            "risky_count": len(risky_items),
            "urgent_count": sum(item["status"] in {"out_of_stock", "urgent"} for item in items),
            "watch_count": sum(item["status"] == "watch" for item in items),
            "incomplete_warehouse_count": sum(
                item["status"] == "warehouse_data_incomplete" for item in items
            ),
            "insufficient_data_count": sum(
                item["status"] in {"no_recent_sales", "insufficient_data"} for item in items
            ),
            "unmapped_sales_units": unmapped_units,
            "unmapped_sales_item_count": sum(int(row["item_count"] or 0) for row in unmapped_rows),
        },
        "items": shown[:limit],
        "caveat": FORECAST_CAVEAT,
        "calculation_notes": [
            f"日均销量 = 近 {days} 个完整自然日内分配到该仓的已发货数量，按订单日期统计后除以 {days} 天。",
            "退货按订单明细的未退货比例分摊到出库仓；可用库存 = 现货 - 预留，在途不计入。",
            "没有仓库归属的历史订单列入数据缺口，不参与分仓预测；该 SKU 标记为仓库数据不完整。",
            f"至少需要 {MIN_SALES_DAYS} 个有销量的日期才估算可售天数。",
            f"逐日库存 = 当前可用库存 - 日均销量 × 未来天数，最低按 0 计，最多展开未来 {horizon} 天。",
            "预计低于警戒线日期为首次达到或低于对应仓位安全库存的日期；样本不足时不生成未来逐日估算。",
        ],
    }
