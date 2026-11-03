"""库存消耗预测 API。"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query

from app.auth import current_user, require_permission
from app.permissions import has_permission
from app.services.inventory_forecast import build_inventory_forecast
from app.services.market_price_forecast import build_weekly_top_seller_market_price_forecast


router = APIRouter(prefix="/forecast", tags=["预测"])


@router.get(
    "/inventory",
    dependencies=[
        Depends(require_permission("inventory", "read")),
        Depends(require_permission("sales", "read")),
    ],
    summary="库存消耗预测：逐日预计可用库存、警戒线日期、可售天数和预计见底日期",
)
def forecast_inventory(
    days: int = Query(default=30, ge=7, le=90, description="统计近期已发货销量的天数"),
    horizon: int = Query(default=14, ge=1, le=60, description="风险观察天数"),
    sku: str | None = Query(default=None, min_length=1, max_length=100, description="按 SKU 筛选"),
    limit: int = Query(default=50, ge=1, le=200),
    only_risky: bool = Query(default=False, description="是否只返回缺货、告急或观察项"),
) -> dict[str, Any]:
    """返回逐日可用库存估算，以及预计达到警戒线和见底的日期。"""
    return build_inventory_forecast(
        days=days,
        horizon=horizon,
        sku=sku,
        limit=limit,
        only_risky=only_risky,
    )


@router.get(
    "/weekly-top-seller-market-price",
    dependencies=[Depends(require_permission("mall_prices", "read"))],
    summary="查询指定商品或周销量最高商品的商城价格走势",
)
def forecast_weekly_top_seller_market_price(
    sku: str | None = Query(default=None, min_length=1, max_length=100, description="指定 SKU；提供后直接分析该型号，无需销售数据权限"),
    as_of_date: date | None = Query(default=None, description="指定价格走势截止日期；仅指定 SKU 时使用，默认今天"),
    start_date: date | None = Query(default=None, description="销量统计开始日期；省略时取上一完整自然周"),
    end_date: date | None = Query(default=None, description="销量统计结束日期；省略时取上一完整自然周"),
    user: dict[str, Any] = Depends(current_user),
) -> dict[str, Any]:
    """指定 SKU 时直接分析；未指定时按上一个完整自然周的销量选择型号。"""
    if sku:
        if start_date is not None or end_date is not None:
            raise HTTPException(status_code=422, detail="指定 SKU 时请使用 as_of_date，不要传销售统计日期")
        local_today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
        return build_weekly_top_seller_market_price_forecast(
            sku=sku,
            as_of_date=as_of_date or local_today,
        )

    if as_of_date is not None:
        raise HTTPException(status_code=422, detail="未指定 SKU 时不能使用 as_of_date")
    if not has_permission(user, "sales", "read"):
        raise HTTPException(status_code=403, detail="自动选择热销型号需要销售数据读取权限")
    if start_date is None and end_date is None:
        local_today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
        this_monday = local_today - timedelta(days=local_today.weekday())
        start_date = this_monday - timedelta(days=7)
        end_date = this_monday - timedelta(days=1)
    elif start_date is None or end_date is None:
        raise HTTPException(status_code=422, detail="销量统计开始日期和结束日期必须同时提供")
    if end_date < start_date:
        raise HTTPException(status_code=422, detail="销量统计结束日期不能早于开始日期")
    return build_weekly_top_seller_market_price_forecast(start_date, end_date)
