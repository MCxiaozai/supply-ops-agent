"""价格历史兼容服务；新数据分别写入采购报价表和商城价格表。"""

from __future__ import annotations

from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from app.storage.database import connection_scope


# 兼容旧查询接口的统一只读视图，由两个独立事实表临时组合而成。
PRICE_UNION = """
    SELECT q.id, 'procurement' AS quote_type,
           printf('%.2f', q.price_cents / 100.0) AS price_amount,
           NULL AS list_price_amount, q.currency,
           CASE WHEN q.shipping_cents IS NULL THEN NULL ELSE printf('%.2f', q.shipping_cents / 100.0) END AS shipping_amount,
           CASE WHEN q.tax_cents IS NULL THEN NULL ELSE printf('%.2f', q.tax_cents / 100.0) END AS tax_amount,
           CASE WHEN q.other_fees_cents IS NULL THEN NULL ELSE printf('%.2f', q.other_fees_cents / 100.0) END AS other_fees,
           q.shipping_included, q.tax_included, q.price_basis,
           q.minimum_order_quantity, q.available_quantity, q.lead_time_days,
           q.availability, NULL AS promotion_details, q.quote_valid_until,
           q.observed_at, q.recorded_via, q.source_reference, q.notes,
           q.supplier_id, s.supplier_code, s.name AS supplier_name,
           q.product_id, p.sku AS product_sku, p.name AS product_name,
           NULL AS platform_listing_id, NULL AS platform_code, NULL AS listing_title,
           NULL AS listing_url
    FROM supplier_quotes q JOIN suppliers s ON s.id = q.supplier_id
    JOIN products p ON p.id = q.product_id
    UNION ALL
    SELECT m.id, 'retail' AS quote_type,
           printf('%.2f', m.price_cents / 100.0) AS price_amount,
           CASE WHEN m.list_price_cents IS NULL THEN NULL ELSE printf('%.2f', m.list_price_cents / 100.0) END AS list_price_amount,
           m.currency,
           CASE WHEN m.shipping_cents IS NULL THEN NULL ELSE printf('%.2f', m.shipping_cents / 100.0) END AS shipping_amount,
           CASE WHEN m.tax_cents IS NULL THEN NULL ELSE printf('%.2f', m.tax_cents / 100.0) END AS tax_amount,
           CASE WHEN m.other_fees_cents IS NULL THEN NULL ELSE printf('%.2f', m.other_fees_cents / 100.0) END AS other_fees,
           m.shipping_included, m.tax_included, NULL AS price_basis,
           m.minimum_order_quantity, m.available_quantity, NULL AS lead_time_days,
           m.availability, m.promotion_details, NULL AS quote_valid_until,
           m.observed_at, m.recorded_via, m.source_reference, m.notes,
           m.supplier_id, s.supplier_code, s.name AS supplier_name,
           m.product_id, p.sku AS product_sku, p.name AS product_name,
           m.platform_listing_id, l.platform_code, l.title AS listing_title,
           l.listing_url
    FROM mall_price_snapshots m JOIN suppliers s ON s.id = m.supplier_id
    JOIN products p ON p.id = m.product_id
    LEFT JOIN platform_listings l ON l.id = m.platform_listing_id
"""


def create_price_observation(data: dict[str, Any]) -> dict[str, Any]:
    """兼容旧录入格式，并按报价类型写入对应的专用表。"""
    quote_type = data["quote_type"]
    table = "supplier_quotes" if quote_type == "procurement" else "mall_price_snapshots"
    if quote_type == "retail":
        api_to_db = (
            ("supplier_id", "supplier_id"), ("product_id", "product_id"),
            ("platform_listing_id", "platform_listing_id"), ("price_amount", "price_cents"),
            ("list_price_amount", "list_price_cents"), ("currency", "currency"),
            ("shipping_amount", "shipping_cents"), ("tax_amount", "tax_cents"),
            ("other_fees", "other_fees_cents"), ("shipping_included", "shipping_included"),
            ("tax_included", "tax_included"), ("minimum_order_quantity", "minimum_order_quantity"),
            ("available_quantity", "available_quantity"), ("availability", "availability"),
            ("promotion_details", "promotion_details"), ("observed_at", "observed_at"),
            ("recorded_via", "recorded_via"), ("source_reference", "source_reference"),
            ("notes", "notes"),
        )
    else:
        api_to_db = (
            ("supplier_id", "supplier_id"), ("product_id", "product_id"),
            ("price_amount", "price_cents"), ("currency", "currency"),
            ("shipping_amount", "shipping_cents"), ("tax_amount", "tax_cents"),
            ("other_fees", "other_fees_cents"), ("shipping_included", "shipping_included"),
            ("tax_included", "tax_included"), ("price_basis", "price_basis"),
            ("minimum_order_quantity", "minimum_order_quantity"),
            ("available_quantity", "available_quantity"), ("lead_time_days", "lead_time_days"),
            ("availability", "availability"), ("quote_valid_until", "quote_valid_until"),
            ("observed_at", "observed_at"), ("recorded_via", "recorded_via"),
            ("source_reference", "source_reference"), ("notes", "notes"),
        )
    with connection_scope() as connection:
        supplier = connection.execute(
            "SELECT id FROM suppliers WHERE id = ?", (data["supplier_id"],)
        ).fetchone()
        if supplier is None:
            raise LookupError(f"未找到商家 ID：{data['supplier_id']}")
        product = connection.execute(
            "SELECT id FROM products WHERE sku = ? AND is_active = 1", (data["product_sku"],)
        ).fetchone()
        if product is None:
            raise LookupError(f"未找到启用中的统一商品 SKU：{data['product_sku']}")
        listing_id = data.get("platform_listing_id") if quote_type == "retail" else None
        if listing_id is not None:
            listing = connection.execute(
                "SELECT supplier_id, product_id FROM platform_listings WHERE id = ?", (listing_id,)
            ).fetchone()
            if listing is None:
                raise LookupError(f"未找到平台商品页面 ID：{listing_id}")
            if listing["supplier_id"] != data["supplier_id"]:
                raise ValueError("价格记录商家必须与平台页面所属商家一致")
            if listing["product_id"] != product["id"]:
                raise ValueError("平台页面必须先匹配到该统一商品，才能关联价格记录")
        columns: list[str] = []
        values: list[Any] = []
        for api_field, db_field in api_to_db:
            columns.append(db_field)
            value = product["id"] if api_field == "product_id" else (
                listing_id if api_field == "platform_listing_id" else data.get(api_field)
            )
            if db_field.endswith("_cents") and value is not None:
                value = int((Decimal(str(value)) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
            values.append(value)
        cursor = connection.execute(
            f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)})",
            values,
        )
        row = connection.execute(
            f"SELECT * FROM ({PRICE_UNION}) WHERE quote_type = ? AND id = ?",
            (quote_type, cursor.lastrowid),
        ).fetchone()
    return dict(row)


def list_price_history(
    *, product_sku: str | None = None, supplier_id: int | None = None,
    platform_listing_id: int | None = None, quote_type: str | None = None,
    start_at: str | None = None, end_at: str | None = None,
    limit: int = 50, offset: int = 0,
) -> dict[str, Any]:
    """兼容查询采购与商城价格；新业务查询应使用各自的专用接口。"""
    conditions: list[str] = []
    parameters: list[Any] = []
    for expression, value in (
        ("product_sku = ?", product_sku), ("supplier_id = ?", supplier_id),
        ("platform_listing_id = ?", platform_listing_id), ("quote_type = ?", quote_type),
        ("observed_at >= ?", start_at), ("observed_at <= ?", end_at),
    ):
        if value is not None:
            conditions.append(expression)
            parameters.append(value)
    where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    with connection_scope() as connection:
        total = connection.execute(
            f"SELECT COUNT(*) FROM ({PRICE_UNION}) {where_clause}", parameters
        ).fetchone()[0]
        rows = connection.execute(
            f"SELECT * FROM ({PRICE_UNION}) {where_clause} "
            "ORDER BY observed_at DESC, id DESC LIMIT ? OFFSET ?",
            [*parameters, limit, offset],
        ).fetchall()
    return {"total": total, "items": [dict(row) for row in rows]}


def list_supplier_quotes(**filters: Any) -> dict[str, Any]:
    """只查询采购报价记录。"""
    return list_price_history(**filters, quote_type="procurement")


def compare_supplier_quotes(product_sku: str) -> dict[str, Any] | None:
    """按供应商取指定商品最新报价，并仅在相同口径内标记最低价。"""
    with connection_scope() as connection:
        product = connection.execute(
            "SELECT id, sku, name FROM products WHERE sku = ? AND is_active = 1",
            (product_sku,),
        ).fetchone()
        if product is None:
            return None
        rows = connection.execute(
            f"SELECT * FROM ({PRICE_UNION}) WHERE quote_type = 'procurement' "
            "AND product_sku = ? ORDER BY observed_at DESC, id DESC",
            (product_sku,),
        ).fetchall()

    # 每家供应商只保留最新一条，避免历史报价重复参与当前比较。
    latest_by_supplier: dict[int, dict[str, Any]] = {}
    for row in rows:
        quote = dict(row)
        latest_by_supplier.setdefault(quote["supplier_id"], quote)

    quotes = list(latest_by_supplier.values())
    today = date.today().isoformat()
    groups: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
    for quote in quotes:
        expires_at = quote.get("quote_valid_until")
        quote["is_expired"] = bool(expires_at and expires_at < today)
        # 价格基础、币种、税费和运费口径不同时不能直接比较报价高低。
        group_key = (
            quote.get("currency"), quote.get("price_basis"),
            quote.get("tax_included"), quote.get("shipping_included"),
            quote.get("shipping_amount"), quote.get("tax_amount"), quote.get("other_fees"),
        )
        quote["comparison_group"] = {
            "currency": group_key[0], "price_basis": group_key[1],
            "tax_included": group_key[2], "shipping_included": group_key[3],
            "shipping_amount": group_key[4], "tax_amount": group_key[5],
            "other_fees": group_key[6],
        }
        # 区分金额字段确实录入为零与未录入，并提示费用是否计入报价的标记状态。
        quote["shipping_amount_status"] = (
            "未记录" if quote.get("shipping_amount") is None
            else "记录为0，是否已计入报价未单独标记" if Decimal(quote["shipping_amount"]) == 0
            else "已记录具体金额"
        )
        groups.setdefault(group_key, []).append(quote)

    lowest_quotes: list[dict[str, Any]] = []
    for group_quotes in groups.values():
        eligible = [
            quote for quote in group_quotes
            if not quote["is_expired"] and quote.get("availability") != "out_of_stock"
        ]
        if not eligible:
            continue
        lowest = min(eligible, key=lambda quote: (Decimal(quote["price_amount"]), quote["observed_at"]))
        lowest["is_lowest_in_group"] = True
        lowest_quotes.append(lowest)
        for quote in group_quotes:
            quote.setdefault("is_lowest_in_group", False)

    for quote in quotes:
        quote.setdefault("is_lowest_in_group", False)
    return {
        "product": {"sku": product["sku"], "name": product["name"]},
        "comparison_basis": "每家供应商最新一条采购报价；仅在币种、价格基础、含税和含运费口径一致时比较",
        "supplier_count": len(quotes),
        "comparable_group_count": len(groups),
        "lowest_quotes": [
            {"supplier_id": quote["supplier_id"], "supplier_name": quote["supplier_name"],
             "price_amount": quote["price_amount"], "currency": quote["currency"],
             "observed_at": quote["observed_at"], "comparison_group": quote["comparison_group"]}
            for quote in lowest_quotes
        ],
        "items": quotes,
    }


def scan_supplier_quote_changes(*, limit: int = 500) -> dict[str, Any]:
    """扫描每个商品与供应商的最新报价、上次报价变化和同口径最低价。"""
    today = date.today().isoformat()
    with connection_scope() as connection:
        rows = connection.execute(
            """
            WITH ranked_quotes AS (
                SELECT q.id, q.supplier_id, q.product_id, q.price_cents, q.currency,
                       q.shipping_cents, q.tax_cents, q.other_fees_cents,
                       q.shipping_included, q.tax_included, q.price_basis,
                       q.minimum_order_quantity, q.available_quantity, q.lead_time_days,
                       q.availability, q.quote_valid_until, q.observed_at,
                       s.supplier_code, s.name AS supplier_name,
                       p.sku AS product_sku, p.name AS product_name,
                       ROW_NUMBER() OVER quote_order AS quote_rank,
                       LEAD(q.price_cents) OVER quote_order AS previous_price_cents,
                       LEAD(q.currency) OVER quote_order AS previous_currency,
                       LEAD(q.shipping_cents) OVER quote_order AS previous_shipping_cents,
                       LEAD(q.tax_cents) OVER quote_order AS previous_tax_cents,
                       LEAD(q.other_fees_cents) OVER quote_order AS previous_other_fees_cents,
                       LEAD(q.shipping_included) OVER quote_order AS previous_shipping_included,
                       LEAD(q.tax_included) OVER quote_order AS previous_tax_included,
                       LEAD(q.price_basis) OVER quote_order AS previous_price_basis,
                       LEAD(q.observed_at) OVER quote_order AS previous_observed_at
                FROM supplier_quotes q
                JOIN suppliers s ON s.id = q.supplier_id
                JOIN products p ON p.id = q.product_id
                WHERE p.is_active = 1
                WINDOW quote_order AS (
                    PARTITION BY q.supplier_id, q.product_id
                    ORDER BY q.observed_at DESC, q.id DESC
                )
            )
            SELECT * FROM ranked_quotes
            WHERE quote_rank = 1
            ORDER BY product_sku COLLATE NOCASE, supplier_name COLLATE NOCASE
            LIMIT ?
            """,
            (limit,),
        ).fetchall()

    items: list[dict[str, Any]] = []
    comparable_groups: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
    price_drop_count = 0
    for row in rows:
        quote = dict(row)
        quote.pop("quote_rank", None)
        current_basis = (
            quote["currency"], quote["price_basis"], quote["tax_included"],
            quote["shipping_included"], quote["shipping_cents"],
            quote["tax_cents"], quote["other_fees_cents"],
        )
        previous_basis = (
            quote["previous_currency"], quote["previous_price_basis"], quote["previous_tax_included"],
            quote["previous_shipping_included"], quote["previous_shipping_cents"],
            quote["previous_tax_cents"], quote["previous_other_fees_cents"],
        )
        previous_cents = quote["previous_price_cents"]
        if previous_cents is None:
            change_status = "暂无历史报价"
            change_percent = None
        elif current_basis != previous_basis:
            change_status = "报价口径变化，无法直接比较"
            change_percent = None
        elif previous_cents == 0:
            change_status = "上次报价为零，无法计算变化率"
            change_percent = None
        else:
            change_percent = float(
                ((Decimal(quote["price_cents"]) - Decimal(previous_cents))
                 * Decimal(100) / Decimal(previous_cents)).quantize(Decimal("0.01"))
            )
            change_status = "降价" if change_percent < 0 else "涨价" if change_percent > 0 else "持平"
        is_expired = bool(quote["quote_valid_until"] and quote["quote_valid_until"] < today)
        quote.update({
            "price_amount": f"{Decimal(quote['price_cents']) / Decimal(100):.2f}",
            "previous_price_amount": (
                f"{Decimal(previous_cents) / Decimal(100):.2f}" if previous_cents is not None else None
            ),
            "change_percent": change_percent,
            "change_status": change_status,
            "is_expired": is_expired,
            "is_lowest_in_group": False,
            "comparison_terms": {
                "currency": quote["currency"],
                "price_basis": quote["price_basis"],
                "tax_included": quote["tax_included"],
                "shipping_included": quote["shipping_included"],
                "shipping_amount": (
                    f"{Decimal(quote['shipping_cents']) / Decimal(100):.2f}"
                    if quote["shipping_cents"] is not None else None
                ),
                "tax_amount": (
                    f"{Decimal(quote['tax_cents']) / Decimal(100):.2f}"
                    if quote["tax_cents"] is not None else None
                ),
                "other_fees": (
                    f"{Decimal(quote['other_fees_cents']) / Decimal(100):.2f}"
                    if quote["other_fees_cents"] is not None else None
                ),
            },
        })
        if change_percent is not None and change_percent < 0 and not is_expired and quote["availability"] != "out_of_stock":
            price_drop_count += 1
        group_key = (quote["product_id"], *current_basis)
        quote["comparison_group_key"] = group_key
        if not quote["is_expired"] and quote["availability"] != "out_of_stock":
            comparable_groups.setdefault(group_key, []).append(quote)
        items.append(quote)

    for group_quotes in comparable_groups.values():
        lowest = min(group_quotes, key=lambda quote: (int(quote["price_cents"]), quote["observed_at"]))
        lowest["is_lowest_in_group"] = True

    for quote in items:
        quote.pop("comparison_group_key", None)
        for field in (
            "price_cents", "previous_price_cents", "shipping_cents", "tax_cents",
            "other_fees_cents", "previous_shipping_cents", "previous_tax_cents",
            "previous_other_fees_cents", "previous_currency", "previous_shipping_included",
            "previous_tax_included", "previous_price_basis",
        ):
            quote.pop(field, None)

    return {
        "as_of_date": today,
        "comparison_basis": "同一商品、同一供应商的最新报价与上一条历史报价比较；最低价仅在币种、价格基础、税费和运费口径一致且报价有效时比较。",
        "quote_count": len(items),
        "price_drop_count": price_drop_count,
        "lowest_quote_count": sum(1 for quote in items if quote["is_lowest_in_group"]),
        "items": items,
        "sent": False,
    }


def list_mall_price_history(**filters: Any) -> dict[str, Any]:
    """只查询商城零售价记录。"""
    return list_price_history(**filters, quote_type="retail")
