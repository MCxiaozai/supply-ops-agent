"""平台商品页面档案的新增、查询和修改服务。"""

from __future__ import annotations

from typing import Any

from app.storage.database import connection_scope


def _listing_record(connection: Any, listing_id: int) -> dict[str, Any] | None:
    """读取页面档案，并附带商家及统一商品的便于查看字段。"""
    row = connection.execute(
        """
        SELECT l.id, l.supplier_id, s.supplier_code, s.name AS supplier_name,
               l.product_id, p.sku AS product_sku, p.name AS product_name,
               l.platform_code, l.platform_product_id, l.seller_sku, l.title,
               l.specification_text, l.listing_url, l.listing_status,
               l.last_seen_at, l.created_at, l.updated_at
        FROM platform_listings l
        JOIN suppliers s ON s.id = l.supplier_id
        LEFT JOIN products p ON p.id = l.product_id
        WHERE l.id = ?
        """,
        (listing_id,),
    ).fetchone()
    return dict(row) if row else None


def create_platform_listing(data: dict[str, Any]) -> dict[str, Any]:
    """新建平台页面档案，可暂不关联统一商品。"""
    with connection_scope() as connection:
        supplier = connection.execute(
            "SELECT id FROM suppliers WHERE id = ?", (data["supplier_id"],)
        ).fetchone()
        if supplier is None:
            raise LookupError(f"未找到商家 ID：{data['supplier_id']}")
        product_id = None
        product_sku = data.get("product_sku")
        if product_sku:
            product = connection.execute(
                "SELECT id FROM products WHERE sku = ? AND is_active = 1",
                (product_sku,),
            ).fetchone()
            if product is None:
                raise LookupError(f"未找到启用中的统一商品 SKU：{product_sku}")
            product_id = product["id"]
        cursor = connection.execute(
            """
            INSERT INTO platform_listings
                (supplier_id, product_id, platform_code, platform_product_id,
                 seller_sku, title, specification_text, listing_url,
                 listing_status, last_seen_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            """,
            (
                data["supplier_id"], product_id, data["platform_code"],
                data.get("platform_product_id"), data.get("seller_sku"),
                data["title"], data.get("specification_text"),
                data["listing_url"], data["listing_status"],
            ),
        )
        return _listing_record(connection, cursor.lastrowid)  # type: ignore[return-value]


def list_platform_listings(
    *,
    supplier_id: int | None = None,
    product_sku: str | None = None,
    platform_code: str | None = None,
    listing_status: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    """按商家、统一商品、平台或页面状态筛选并分页。"""
    conditions: list[str] = []
    parameters: list[Any] = []
    if supplier_id is not None:
        conditions.append("l.supplier_id = ?")
        parameters.append(supplier_id)
    if product_sku:
        conditions.append("p.sku = ?")
        parameters.append(product_sku)
    if platform_code:
        conditions.append("l.platform_code = ?")
        parameters.append(platform_code)
    if listing_status:
        conditions.append("l.listing_status = ?")
        parameters.append(listing_status)
    where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    joins = (
        "FROM platform_listings l JOIN suppliers s ON s.id = l.supplier_id "
        "LEFT JOIN products p ON p.id = l.product_id "
    )
    with connection_scope() as connection:
        total = connection.execute(
            f"SELECT COUNT(*) {joins} {where_clause}", parameters
        ).fetchone()[0]
        listing_ids = connection.execute(
            f"SELECT l.id {joins} {where_clause} "
            "ORDER BY l.updated_at DESC, l.id DESC LIMIT ? OFFSET ?",
            [*parameters, limit, offset],
        ).fetchall()
        items = [_listing_record(connection, row["id"]) for row in listing_ids]
    return {"total": total, "items": items}


def update_platform_listing(
    listing_id: int, changes: dict[str, Any]
) -> dict[str, Any] | None:
    """修改页面资料或补充、调整统一商品匹配。"""
    with connection_scope() as connection:
        if connection.execute(
            "SELECT 1 FROM platform_listings WHERE id = ?", (listing_id,)
        ).fetchone() is None:
            return None
        if "product_sku" in changes:
            product_sku = changes.pop("product_sku")
            if product_sku is None:
                changes["product_id"] = None
            else:
                product = connection.execute(
                    "SELECT id FROM products WHERE sku = ? AND is_active = 1",
                    (product_sku,),
                ).fetchone()
                if product is None:
                    raise LookupError(f"未找到启用中的统一商品 SKU：{product_sku}")
                changes["product_id"] = product["id"]
        if changes:
            assignments = [f"{field} = ?" for field in changes]
            connection.execute(
                f"UPDATE platform_listings SET {', '.join(assignments)}, "
                "updated_at = CURRENT_TIMESTAMP, last_seen_at = CURRENT_TIMESTAMP "
                "WHERE id = ?",
                [*changes.values(), listing_id],
            )
        return _listing_record(connection, listing_id)
