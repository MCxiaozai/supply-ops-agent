"""商家档案、平台商品页面与价格历史 API。"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query

from app.api_models import (
    MallPriceCreate, PlatformListingCreate, PlatformListingUpdate,
    PriceObservationCreate, SupplierCreate, SupplierQuoteCreate,
)
from app.auth import current_user, require_permission
from app.api_support import _local_timestamp
from app.permissions import has_permission
from app.services.merchants import create_supplier
from app.services.market_analysis import build_market_price_summary
from app.services.platform_listings import create_platform_listing, list_platform_listings, update_platform_listing
from app.services.price_history import (
    compare_supplier_quotes,
    create_price_observation,
    list_price_history,
    scan_supplier_quote_changes,
)
from app.storage.database import connection_scope

router = APIRouter()


@router.post("/suppliers", status_code=201, dependencies=[Depends(require_permission("suppliers", "write"))])
def add_supplier(supplier: SupplierCreate) -> dict[str, Any]:
    """新增商家档案；商家可标记为零售商、进口商等类型。"""
    data = supplier.model_dump()
    for field_name in (
        "contact_name", "contact_email", "contact_phone", "country", "notes"
    ):
        if isinstance(data.get(field_name), str):
            data[field_name] = data[field_name].strip() or None
    try:
        return create_supplier(data)
    except sqlite3.IntegrityError as error:
        raise HTTPException(status_code=409, detail="商家编码已存在") from error


@router.get("/suppliers", dependencies=[Depends(require_permission("suppliers", "read"))])
def list_suppliers(
    keyword: str | None = Query(default=None, description="按供应商编码或名称搜索"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    """分页查询供应商及已记录的联系方式。"""
    where_clause = "WHERE supplier_code LIKE ? OR name LIKE ?" if keyword else ""
    parameters: list[Any] = []
    if keyword:
        pattern = f"%{keyword.strip()}%"
        parameters.extend([pattern, pattern])
    with connection_scope() as connection:
        total = connection.execute(
            f"SELECT COUNT(*) FROM suppliers {where_clause}", parameters
        ).fetchone()[0]
        rows = connection.execute(
            f"SELECT * FROM suppliers {where_clause} ORDER BY supplier_code LIMIT ? OFFSET ?",
            [*parameters, limit, offset],
        ).fetchall()
    return {"total": total, "items": [dict(row) for row in rows]}


@router.post("/platform-listings", status_code=201, dependencies=[Depends(require_permission("listings", "write"))])
def add_platform_listing(listing: PlatformListingCreate) -> dict[str, Any]:
    """新增一个具体商家商品页面，可先不匹配统一商品 SKU。"""
    data = listing.model_dump()
    data["listing_url"] = str(data["listing_url"])
    try:
        return create_platform_listing(data)
    except LookupError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except sqlite3.IntegrityError as error:
        raise HTTPException(
            status_code=409,
            detail="该商家在此平台的商品页面链接已存在，或页面数据不符合约束",
        ) from error


@router.get("/platform-listings", dependencies=[Depends(require_permission("listings", "read"))])
def query_platform_listings(
    supplier_id: int | None = Query(default=None, gt=0),
    product_sku: str | None = Query(default=None),
    platform_code: str | None = Query(default=None),
    listing_status: Literal["active", "out_of_stock", "unavailable", "unknown"] | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    """按商家、统一商品、平台和页面状态查询。"""
    return list_platform_listings(
        supplier_id=supplier_id,
        product_sku=product_sku.strip() if product_sku else None,
        platform_code=platform_code.strip().casefold() if platform_code else None,
        listing_status=listing_status,
        limit=limit,
        offset=offset,
    )


@router.patch("/platform-listings/{listing_id}", dependencies=[Depends(require_permission("listings", "write"))])
def edit_platform_listing(
    listing_id: int, changes: PlatformListingUpdate
) -> dict[str, Any]:
    """更新页面档案，或补充、调整该页面对应的统一商品。"""
    values = changes.model_dump(exclude_unset=True)
    if not values:
        raise HTTPException(status_code=422, detail="至少提供一个要修改的字段")
    if values.get("listing_url") is not None:
        values["listing_url"] = str(values["listing_url"])
    for field_name in ("platform_product_id", "seller_sku", "specification_text"):
        if isinstance(values.get(field_name), str):
            values[field_name] = values[field_name].strip()
    try:
        result = update_platform_listing(listing_id, values)
    except LookupError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except sqlite3.IntegrityError as error:
        raise HTTPException(status_code=409, detail="平台商品页面链接已存在") from error
    if result is None:
        raise HTTPException(status_code=404, detail="未找到平台商品页面")
    return result


@router.post("/price-history", status_code=201)
def add_price_observation(
    observation: PriceObservationCreate,
    user: dict[str, Any] = Depends(current_user),
) -> dict[str, Any]:
    """追加一次价格快照；历史记录不提供覆盖更新接口。"""
    permission_module = "procurement" if observation.quote_type == "procurement" else "mall_prices"
    if not has_permission(user, permission_module, "write"):
        raise HTTPException(status_code=403, detail="当前账号没有该类价格记录的写入权限")
    data = observation.model_dump()
    for field_name in (
        "price_amount", "list_price_amount", "shipping_amount",
        "tax_amount", "other_fees",
    ):
        if data.get(field_name) is not None:
            data[field_name] = format(data[field_name], "f")
    data["quote_valid_until"] = (
        data["quote_valid_until"].isoformat() if data["quote_valid_until"] else None
    )
    data["observed_at"] = _local_timestamp(data["observed_at"])
    for field_name in ("promotion_details", "source_reference", "notes"):
        if isinstance(data.get(field_name), str):
            data[field_name] = data[field_name].strip() or None
    try:
        return create_price_observation(data)
    except LookupError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except sqlite3.IntegrityError as error:
        raise HTTPException(status_code=422, detail="报价数据不符合数据库约束") from error


@router.post("/supplier-quotes", status_code=201, dependencies=[Depends(require_permission("procurement", "write"))])
def add_supplier_quote(
    quote: SupplierQuoteCreate, user: dict[str, Any] = Depends(current_user)
) -> dict[str, Any]:
    """新增一条独立的供应商采购报价。"""
    return add_price_observation(quote, user)


@router.post("/mall-price-history", status_code=201, dependencies=[Depends(require_permission("mall_prices", "write"))])
def add_mall_price(
    price: MallPriceCreate, user: dict[str, Any] = Depends(current_user)
) -> dict[str, Any]:
    """新增一条独立的商城零售价格快照。"""
    return add_price_observation(price, user)


@router.get("/price-history")
def query_price_history(
    product_sku: str | None = Query(default=None),
    supplier_id: int | None = Query(default=None, gt=0),
    platform_listing_id: int | None = Query(default=None, gt=0),
    quote_type: Literal["retail", "procurement"] | None = Query(default=None),
    start_at: datetime | None = Query(default=None),
    end_at: datetime | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user: dict[str, Any] = Depends(current_user),
) -> dict[str, Any]:
    """按商品、商家、页面、报价类型和采集时间查询价格历史。"""
    normalized_start = _local_timestamp(start_at) if start_at else None
    normalized_end = _local_timestamp(end_at) if end_at else None
    if normalized_start and normalized_end and normalized_start > normalized_end:
        raise HTTPException(status_code=422, detail="开始时间不能晚于结束时间")
    if quote_type is None:
        can_read_procurement = has_permission(user, "procurement", "read")
        can_read_retail = has_permission(user, "mall_prices", "read")
        if can_read_procurement and not can_read_retail:
            quote_type = "procurement"
        elif can_read_retail and not can_read_procurement:
            quote_type = "retail"
        elif not can_read_procurement and not can_read_retail:
            raise HTTPException(status_code=403, detail="当前账号没有价格历史读取权限")
    elif not has_permission(
        user, "procurement" if quote_type == "procurement" else "mall_prices", "read"
    ):
        raise HTTPException(status_code=403, detail="当前账号没有该类价格记录的读取权限")
    return list_price_history(
        product_sku=product_sku.strip() if product_sku else None,
        supplier_id=supplier_id,
        platform_listing_id=platform_listing_id,
        quote_type=quote_type,
        start_at=normalized_start,
        end_at=normalized_end,
        limit=limit,
        offset=offset,
    )


@router.get("/supplier-quotes", dependencies=[Depends(require_permission("procurement", "read"))])
def query_supplier_quotes(
    product_sku: str | None = Query(default=None),
    supplier_id: int | None = Query(default=None, gt=0),
    start_at: datetime | None = Query(default=None),
    end_at: datetime | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    """查询供应商采购报价，不包含商城零售价。"""
    return list_price_history(
        product_sku=product_sku.strip() if product_sku else None,
        supplier_id=supplier_id,
        quote_type="procurement",
        start_at=_local_timestamp(start_at) if start_at else None,
        end_at=_local_timestamp(end_at) if end_at else None,
        limit=limit,
        offset=offset,
    )


@router.get("/supplier-quotes/changes", dependencies=[Depends(require_permission("procurement", "read"))])
def query_supplier_quote_changes(
    min_drop_percent: float = Query(default=0, ge=0, le=100),
    product_sku: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=100),
) -> dict[str, Any]:
    """一次汇总所有商品的有效采购报价降幅，供 Agent 快速筛选明显降价。"""
    scan = scan_supplier_quote_changes(limit=500)
    sku_filter = product_sku.strip().casefold() if product_sku else None
    # 只保留有效、有货、同口径可比较的降价记录，避免把过期报价或口径变化当成机会。
    drops = [
        item for item in scan["items"]
        if item.get("change_status") == "降价"
        and not item.get("is_expired")
        and item.get("availability") != "out_of_stock"
        and item.get("change_percent") is not None
        and abs(float(item["change_percent"])) >= min_drop_percent
        and (sku_filter is None or str(item.get("product_sku", "")).casefold() == sku_filter)
    ]
    drops.sort(key=lambda item: (float(item["change_percent"]), item.get("product_sku", "")))
    selected = drops[:limit]
    # 只返回判断降幅所需字段，避免将完整报价快照塞进模型上下文。
    fields = (
        "product_sku", "product_name", "supplier_name", "price_amount",
        "previous_price_amount", "change_percent", "currency", "price_basis",
        "comparison_terms", "minimum_order_quantity", "available_quantity",
        "lead_time_days", "observed_at", "quote_valid_until", "is_lowest_in_group",
    )
    return {
        "as_of_date": scan["as_of_date"],
        "comparison_basis": scan["comparison_basis"],
        "min_drop_percent": min_drop_percent,
        "scanned_quote_count": scan["quote_count"],
        "matching_drop_count": len(drops),
        "returned_count": len(selected),
        "truncated": len(drops) > len(selected),
        "items": [{key: item.get(key) for key in fields} for item in selected],
    }


@router.get("/supplier-quotes/compare/{product_sku}", dependencies=[Depends(require_permission("procurement", "read"))])
def compare_product_supplier_quotes(product_sku: str) -> dict[str, Any]:
    """返回每家供应商最新采购报价及同口径最低价标记。"""
    result = compare_supplier_quotes(product_sku.strip())
    if result is None:
        raise HTTPException(status_code=404, detail="未找到启用中的统一商品 SKU")
    return result


@router.get("/mall-price-history", dependencies=[Depends(require_permission("mall_prices", "read"))])
def query_mall_price_history(
    product_sku: str | None = Query(default=None),
    supplier_id: int | None = Query(default=None, gt=0),
    platform_listing_id: int | None = Query(default=None, gt=0),
    start_at: datetime | None = Query(default=None),
    end_at: datetime | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    """查询商城页面零售价，不包含供应商采购报价。"""
    return list_price_history(
        product_sku=product_sku.strip() if product_sku else None,
        supplier_id=supplier_id,
        platform_listing_id=platform_listing_id,
        quote_type="retail",
        start_at=_local_timestamp(start_at) if start_at else None,
        end_at=_local_timestamp(end_at) if end_at else None,
        limit=limit,
        offset=offset,
    )


@router.get("/price-history/market-summary/{product_sku}")
def market_price_summary(
    product_sku: str, user: dict[str, Any] = Depends(current_user)
) -> dict[str, Any]:
    """汇总各平台页面最新零售价，不调用外部平台也不换算币种。"""
    if not has_permission(user, "mall_prices", "read"):
        raise HTTPException(status_code=403, detail="当前账号没有商城零售价格读取权限")
    summary = build_market_price_summary(product_sku.strip())
    if summary["total"] == 0:
        with connection_scope() as connection:
            exists = connection.execute(
                "SELECT 1 FROM products WHERE sku = ? AND is_active = 1",
                (product_sku.strip(),),
            ).fetchone()
        if exists is None:
            raise HTTPException(status_code=404, detail="未找到启用中的统一商品 SKU")
    if not has_permission(user, "suppliers", "read"):
        public_fields = {
            "platform_code", "title", "listing_url", "price_amount",
            "currency", "availability", "observed_at",
        }
        summary["items"] = [
            {key: value for key, value in item.items() if key in public_fields}
            for item in summary["items"]
        ]
    return summary

