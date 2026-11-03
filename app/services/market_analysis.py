"""基于已保存的平台零售价格快照生成市场价格概览。"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from app.storage.database import connection_scope


def build_market_price_summary(product_sku: str) -> dict[str, Any]:
    """比较某个统一商品在各平台页面上的最新可售价格。"""
    with connection_scope() as connection:
        rows = connection.execute(
            """
            WITH ranked_prices AS (
                SELECT h.id, h.supplier_id, h.platform_listing_id, h.price_cents,
                       h.currency, h.availability, h.observed_at,
                       ROW_NUMBER() OVER (
                           PARTITION BY h.platform_listing_id
                   ORDER BY h.observed_at DESC, h.id DESC
                       ) AS price_rank
                FROM mall_price_snapshots h
                JOIN products p ON p.id = h.product_id
                WHERE p.sku = ?
                  AND h.platform_listing_id IS NOT NULL
            )
            SELECT r.supplier_id, s.supplier_code, s.name AS supplier_name,
                   l.id AS platform_listing_id, l.platform_code, l.title,
                   l.listing_url, r.price_cents, r.currency, r.availability,
                   r.observed_at
            FROM ranked_prices r
            JOIN suppliers s ON s.id = r.supplier_id
            JOIN platform_listings l ON l.id = r.platform_listing_id
            WHERE r.price_rank = 1 AND r.availability != 'out_of_stock'
            ORDER BY r.currency, r.price_cents, r.observed_at DESC
            """,
            (product_sku,),
        ).fetchall()

    items = [dict(row) for row in rows]
    for item in items:
        cents = item.pop("price_cents")
        item["price_amount"] = format(Decimal(cents) / 100, ".2f")
    currencies = sorted({item["currency"] for item in items})
    currency_summaries: list[dict[str, Any]] = []
    for currency in currencies:
        currency_items = [item for item in items if item["currency"] == currency]
        amounts = [Decimal(item["price_amount"]) for item in currency_items]
        currency_summaries.append(
            {
                "currency": currency,
                "count": len(amounts),
                "lowest_price": format(min(amounts), "f"),
                "highest_price": format(max(amounts), "f"),
                "average_price": format(sum(amounts) / len(amounts), ".2f"),
            }
        )

    return {
        "product_sku": product_sku,
        "total": len(items),
        "currencies": currency_summaries,
        "items": items,
    }
