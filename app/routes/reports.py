"""经营报表 API。"""

from __future__ import annotations

from datetime import date
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse

from app.auth import require_permission
from app.services.reporting import (
    build_daily_report,
    build_weekly_report,
    add_forecast_dates_to_inventory_alerts,
    get_inventory_alerts,
    render_daily_report_markdown,
    render_weekly_report_markdown,
)
from app.services.report_images import (
    generate_daily_report_image,
    generate_inventory_alert_image,
    generate_procurement_alert_image,
    generate_weekly_report_image,
)
from app.services import agent_decisions

router = APIRouter()


@router.get(
    "/reports/daily",
    dependencies=[
        Depends(require_permission("reports", "read")),
        Depends(require_permission("inventory", "read")),
        Depends(require_permission("sales", "read")),
        Depends(require_permission("mall_prices", "read")),
    ],
)
def preview_daily_report(
    report_date: date | None = Query(default=None, description="日报日期；省略时使用上海时区今天"),
    low_stock_threshold: int | None = Query(default=None, ge=0),
) -> dict[str, Any]:
    """预览结构化日报及固定格式文本；不调用 Agent 或发送消息。"""
    report = build_daily_report(report_date, low_stock_threshold=low_stock_threshold)
    return {"report": report, "markdown": render_daily_report_markdown(report)}


@router.get(
    "/reports/daily/image",
    dependencies=[
        Depends(require_permission("reports", "read")),
        Depends(require_permission("inventory", "read")),
        Depends(require_permission("sales", "read")),
        Depends(require_permission("mall_prices", "read")),
    ],
)
def generate_daily_report_image_response(
    report_date: date | None = Query(default=None, description="日报日期；省略时使用上海时区今天"),
) -> FileResponse:
    """生成并返回固定格式日报图片，供页面预览或下载。"""
    report = build_daily_report(report_date)
    image_path = generate_daily_report_image(report)
    return FileResponse(
        image_path,
        media_type="image/png",
        filename=f"daily-report-{report['report_date']}.png",
        headers={"Cache-Control": "no-store"},
    )


@router.get(
    "/reports/inventory-alerts/image",
    dependencies=[
        Depends(require_permission("reports", "read")),
        Depends(require_permission("inventory", "read")),
    ],
)
def generate_inventory_alert_image_response(
    threshold: int | None = Query(default=None, ge=0, description="可选统一覆盖各仓位警戒线"),
) -> FileResponse:
    """生成当前库存告急与预警图片，供页面预览或下载。"""
    alerts = add_forecast_dates_to_inventory_alerts(get_inventory_alerts(threshold))
    image_path = generate_inventory_alert_image(alerts)
    return FileResponse(
        image_path,
        media_type="image/png",
        filename=image_path.name,
        headers={"Cache-Control": "no-store"},
    )


@router.get(
    "/reports/procurement-alerts/image",
    dependencies=[
        Depends(require_permission("reports", "read")),
        Depends(require_permission("procurement", "read")),
    ],
)
def generate_procurement_alert_image_response(
    decision_id: int | None = Query(default=None, ge=1, description="可选决策记录编号；省略时使用最近一次建议推送的采购决策"),
) -> FileResponse:
    """生成最近一次采购报价推送建议图片，供报表预览或下载。"""
    if decision_id is not None:
        decision = agent_decisions.get_decision(decision_id)
        if decision is None or decision.get("topic") != "procurement":
            raise HTTPException(status_code=404, detail="未找到对应的采购报价决策记录")
    else:
        records = agent_decisions.list_decisions(topic="procurement", limit=200).get("items") or []
        decision = next(
            (
                item for item in records
                if item.get("verdict") == "push"
                and (item.get("action") or {}).get("selected_skus")
            ),
            None,
        )
        if decision is None:
            raise HTTPException(status_code=404, detail="暂无可预览的采购报价推送建议，请先运行采购报价扫描")

    action = decision.get("action") or {}
    image_path = generate_procurement_alert_image(
        decision.get("evidence") or {},
        {
            "headline": decision.get("headline"),
            "reason": decision.get("reason"),
            "selected_skus": action.get("selected_skus") or [],
        },
    )
    return FileResponse(
        image_path,
        media_type="image/png",
        filename=f"procurement-alert-{decision['id']}.png",
        headers={"Cache-Control": "no-store"},
    )


@router.get(
    "/reports/weekly",
    dependencies=[
        Depends(require_permission("sales", "read")),
        Depends(require_permission("mall_prices", "read")),
    ],
)
def preview_weekly_report(
    start_date: date | None = Query(default=None, description="周报开始日期；省略时使用上一完整自然周"),
    end_date: date | None = Query(default=None, description="周报结束日期；省略时使用上一完整自然周"),
) -> dict[str, Any]:
    """预览结构化周报及固定格式文本；未传日期时生成上一完整自然周。"""
    try:
        report = build_weekly_report(start_date, end_date, include_market_price=True)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    return {"report": report, "markdown": render_weekly_report_markdown(report)}


@router.get(
    "/reports/weekly/image",
    dependencies=[
        Depends(require_permission("reports", "read")),
        Depends(require_permission("sales", "read")),
        Depends(require_permission("mall_prices", "read")),
    ],
)
def generate_weekly_report_image_response(
    start_date: date | None = Query(default=None, description="周报开始日期；省略时使用上一完整自然周"),
    end_date: date | None = Query(default=None, description="周报结束日期；省略时使用上一完整自然周"),
) -> FileResponse:
    """生成并返回固定格式周报图片，供页面预览或下载。"""
    try:
        report = build_weekly_report(start_date, end_date, include_market_price=True)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    image_path = generate_weekly_report_image(report)
    return FileResponse(
        image_path,
        media_type="image/png",
        filename=f"weekly-report-{report['start_date']}-{report['end_date']}.png",
        headers={"Cache-Control": "no-store"},
    )

