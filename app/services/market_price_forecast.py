"""基于商城零售快照计算指定型号或周销型号的价格走势与中位价外推。"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
from statistics import median
from typing import Any

from app.services.sales import ACTIVE_SALE_STATUSES
from app.storage.database import connection_scope

PRICE_WINDOW_DAYS = 21
LOW_PRICE_TREND_DAYS = 7
PRICE_FORECAST_HORIZON_DAYS = 7
MIN_PRICE_SAMPLE_DAYS = 5


def build_weekly_top_seller_market_price_forecast(
    start_date: date | None = None,
    end_date: date | None = None,
    *,
    sku: str | None = None,
    as_of_date: date | None = None,
    fit_days: int = PRICE_WINDOW_DAYS,
    trend_days: int = LOW_PRICE_TREND_DAYS,
    horizon_days: int = PRICE_FORECAST_HORIZON_DAYS,
) -> dict[str, Any]:
    """可直接分析指定 SKU，也可按销售区间自动选择销量最高的 SKU。"""
    if start_date and end_date and end_date < start_date:
        raise ValueError("统计结束日期不能早于开始日期")
    if (start_date is None) != (end_date is None):
        raise ValueError("销售统计开始日期和结束日期必须同时提供")

    fit_days = max(MIN_PRICE_SAMPLE_DAYS, min(int(fit_days), 90))
    trend_days = max(1, min(int(trend_days), 31))
    horizon_days = max(1, min(int(horizon_days), 30))
    sales_period = None
    if sku:
        # 指定型号时直接查商城价格，不额外读取销售订单或要求销售区间。
        with connection_scope() as connection:
            product_row = connection.execute(
                "SELECT name FROM products WHERE sku = ? AND is_active = 1",
                (sku,),
            ).fetchone()
        product = {"sku": sku, "name": product_row["name"] if product_row else sku}
        effective_date = as_of_date or end_date or date.today()
        method = "specified_sku_daily_supplier_median_linear_regression"
    else:
        if start_date is None or end_date is None:
            raise ValueError("按销量选择型号时必须提供销售统计日期范围")
        placeholders = ", ".join("?" for _ in ACTIVE_SALE_STATUSES)

        # 先用净销量选出本期销量最高的 SKU，并以销售额和 SKU 稳定打破并列。
        with connection_scope() as connection:
            best_seller = connection.execute(
                f"""
                SELECT i.sku_snapshot AS sku,
                       MAX(i.product_name_snapshot) AS product_name,
                       SUM(i.quantity - i.returned_quantity) AS units_sold,
                       SUM(i.quantity * i.unit_price_cents - i.discount_cents) AS sales_cents
                FROM sales_orders o
                JOIN sales_order_items i ON i.order_id = o.id
                WHERE substr(o.order_time, 1, 10) BETWEEN ? AND ?
                  AND o.status IN ({placeholders})
                  AND i.quantity > i.returned_quantity
                GROUP BY i.sku_snapshot
                ORDER BY units_sold DESC, sales_cents DESC, i.sku_snapshot ASC
                LIMIT 1
                """,
                [start_date.isoformat(), end_date.isoformat(), *ACTIVE_SALE_STATUSES],
            ).fetchone()

        sales_period = {"start_date": start_date.isoformat(), "end_date": end_date.isoformat()}
        if best_seller is None:
            return {
                "status": "no_sales",
                "sales_period": sales_period,
                "product": None,
                "price_forecast": None,
                "note": "统计期间没有有效销量，无法选择用于价格分析的商品。",
            }

        product = {
            "sku": best_seller["sku"],
            "name": best_seller["product_name"],
            "units_sold": int(best_seller["units_sold"] or 0),
        }
        effective_date = end_date
        method = "weekly_top_seller_daily_supplier_median_linear_regression"

    forecast = _forecast_product_prices(
        product["sku"],
        product["name"],
        as_of_date=effective_date,
        fit_days=fit_days,
        trend_days=trend_days,
        horizon_days=horizon_days,
    )
    return {
        "status": forecast["status"],
        "sales_period": sales_period,
        "product": product,
        "price_forecast": forecast,
        "method": method,
        "caveat": (
            "价格走势基于已记录的 CNY 商城标价；每个商家每天只取最新一条有效报价。"
            "运费和税费不纳入标价，未覆盖未记录的平台或商家。线性外推是假设近期趋势延续，"
            "不代表实际未来价格。"
        ),
    }


def _forecast_product_prices(
    product_sku: str,
    product_name: str,
    *,
    as_of_date: date,
    fit_days: int,
    trend_days: int,
    horizon_days: int,
) -> dict[str, Any]:
    """按商家每日最新报价生成最低价走势和每日中位价线性外推。"""
    fit_start = as_of_date - timedelta(days=fit_days - 1)
    trend_start = as_of_date - timedelta(days=trend_days - 1)
    with connection_scope() as connection:
        product_row = connection.execute(
            "SELECT id FROM products WHERE sku = ? AND is_active = 1",
            (product_sku,),
        ).fetchone()
        if product_row is None:
            return {
                "status": "product_unavailable",
                "sku": product_sku,
                "product_name": product_name,
                "note": "销量最高的商品已不在启用商品档案中，无法关联商城价格记录。",
            }

        # 一次读取拟合窗口与展示窗口内的快照，避免把原始明细返回给调用方。
        rows = connection.execute(
            """
            SELECT m.supplier_id, s.name AS supplier_name,
                   m.price_cents, m.currency, m.availability,
                   date(m.observed_at) AS price_date, m.observed_at, m.id
            FROM mall_price_snapshots m
            JOIN suppliers s ON s.id = m.supplier_id
            WHERE m.product_id = ?
              AND date(m.observed_at) BETWEEN ? AND ?
              AND m.currency = 'CNY'
              AND m.price_cents > 0
            ORDER BY price_date, m.supplier_id, m.observed_at DESC, m.id DESC
            """,
            (product_row["id"], fit_start.isoformat(), as_of_date.isoformat()),
        ).fetchall()

    # 每家商家每天只取最新快照，避免采集频率较高的商家在中位数中权重过大。
    latest_by_supplier_day: dict[tuple[str, int], dict[str, Any]] = {}
    for row in rows:
        key = (str(row["price_date"]), int(row["supplier_id"]))
        latest_by_supplier_day.setdefault(key, dict(row))

    # 最新快照已明确缺货时，不回退使用同日更早的可售价格。
    daily_quotes: dict[str, list[dict[str, Any]]] = {}
    for row in latest_by_supplier_day.values():
        if row["availability"] == "out_of_stock":
            continue
        daily_quotes.setdefault(str(row["price_date"]), []).append(row)

    # 为展示窗口补齐无价格记录的日期，明确显示数据缺口而不插值。
    trend: list[dict[str, Any]] = []
    day = trend_start
    while day <= as_of_date:
        quotes = daily_quotes.get(day.isoformat(), [])
        cents = [int(item["price_cents"]) for item in quotes]
        lowest_quote = min(quotes, key=lambda item: int(item["price_cents"])) if quotes else None
        trend.append(
            {
                "date": day.isoformat(),
                "lowest_price": _format_cents(min(cents)) if cents else None,
                "lowest_supplier": lowest_quote["supplier_name"] if lowest_quote else None,
                "median_price": _format_cents(_round_cents(median(cents))) if cents else None,
                "supplier_count": len(cents),
            }
        )
        day += timedelta(days=1)

    # 拟合仅使用有商家报价的日期；横坐标采用真实日历间隔，不把缺失日压缩掉。
    points = [
        (date.fromisoformat(day_key), _round_cents(median(int(item["price_cents"]) for item in quotes)))
        for day_key, quotes in daily_quotes.items()
        if quotes
    ]
    points.sort(key=lambda item: item[0])
    base = {
        "sku": product_sku,
        "product_name": product_name,
        "as_of_date": as_of_date.isoformat(),
        "trend_days": trend_days,
        "trend": trend,
        "fit_window_days": fit_days,
        "fit_window_start": fit_start.isoformat(),
        "fit_window_end": as_of_date.isoformat(),
        "sample_days": len(points),
        "minimum_sample_days": MIN_PRICE_SAMPLE_DAYS,
        "horizon_days": horizon_days,
        "status": "insufficient_data",
        "note": "有效价格日期不足，暂不生成中位价预测。",
    }
    if not points:
        return {**base, "status": "no_price_data", "note": "该商品在统计窗口内没有有效的 CNY 商城报价。"}
    if len(points) < MIN_PRICE_SAMPLE_DAYS:
        return base

    xs = [(point_date - fit_start).days for point_date, _ in points]
    ys = [float(price_cents) for _, price_cents in points]
    slope, intercept = _least_squares(xs, ys)
    target_x = (as_of_date + timedelta(days=horizon_days) - fit_start).days
    predicted_cents = max(0, _round_cents(slope * target_x + intercept))
    latest_median_cents = int(points[-1][1])
    change_pct = (
        (predicted_cents - latest_median_cents) * 100 / latest_median_cents
        if latest_median_cents > 0
        else None
    )

    average = sum(ys) / len(ys)
    total_variance = sum((value - average) ** 2 for value in ys)
    residual_variance = sum(
        (value - (slope * x + intercept)) ** 2 for x, value in zip(xs, ys)
    )
    # 恒定价格序列视为完全贴合的水平线，避免把稳定价格误报成零拟合度。
    r_squared = (
        1.0 if total_variance == 0 and residual_variance < 1e-9
        else max(0.0, 1 - residual_variance / total_variance) if total_variance > 0
        else 0.0
    )
    if change_pct is None or abs(change_pct) < 1.0:
        direction = "flat"
    else:
        direction = "up" if change_pct > 0 else "down"
    if len(points) >= 15 and r_squared >= 0.5:
        confidence = "high"
    elif len(points) >= 10 and r_squared >= 0.3:
        confidence = "medium"
    else:
        confidence = "low"

    # 输出从今天到预测期末的每日拟合值，供同一条中位价曲线连续展示。
    median_forecast: list[dict[str, Any]] = []
    today_actual = next(
        (item["median_price"] for item in trend if item["date"] == as_of_date.isoformat()),
        None,
    )
    for offset in range(horizon_days + 1):
        forecast_date = as_of_date + timedelta(days=offset)
        fitted_cents = max(0, _round_cents(slope * (forecast_date - fit_start).days + intercept))
        median_forecast.append(
            {
                "date": forecast_date.isoformat(),
                "offset": offset,
                "median_price": today_actual if offset == 0 and today_actual is not None else _format_cents(fitted_cents),
                "is_forecast": offset > 0 or today_actual is None,
            }
        )

    return {
        **base,
        "status": "predicted",
        "median_forecast": median_forecast,
        "latest_median_price": _format_cents(latest_median_cents),
        "latest_median_date": points[-1][0].isoformat(),
        "predicted_median_price": _format_cents(predicted_cents),
        "predicted_date": (as_of_date + timedelta(days=horizon_days)).isoformat(),
        "change_pct": round(change_pct, 2) if change_pct is not None else None,
        "direction": direction,
        "daily_slope": _format_signed_cents(slope),
        "r_squared": round(r_squared, 3),
        "confidence": confidence,
        "note": _prediction_note(direction, confidence, change_pct),
    }


def _least_squares(xs: list[float], ys: list[float]) -> tuple[float, float]:
    """计算一元线性回归斜率和截距。"""
    mean_x = sum(xs) / len(xs)
    mean_y = sum(ys) / len(ys)
    denominator = sum((value - mean_x) ** 2 for value in xs)
    if denominator == 0:
        return 0.0, mean_y
    slope = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys)) / denominator
    return slope, mean_y - slope * mean_x


def _format_cents(cents: int) -> str:
    """将整数分格式化为两位小数金额。"""
    return format(Decimal(cents) / Decimal(100), ".2f")


def _round_cents(value: float) -> int:
    """按常规四舍五入规则将拟合金额取整到分。"""
    return int(Decimal(str(value)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _format_signed_cents(cents: float) -> str:
    """将每日斜率以元为单位格式化，保留正负方向。"""
    return format(Decimal(str(cents)) / Decimal(100), "+.4f")


def _prediction_note(direction: str, confidence: str, change_pct: float | None) -> str:
    """生成明确区分估算方向与置信等级的简短说明。"""
    if change_pct is None:
        return "样本中位价为零，无法计算涨跌幅。"
    direction_text = {"up": "预计上涨", "down": "预计下降", "flat": "预计基本持平"}[direction]
    confidence_text = {"high": "拟合度较高", "medium": "拟合度一般", "low": "拟合度较低"}[confidence]
    return f"{direction_text} {change_pct:+.2f}%，{confidence_text}；结果仅为趋势外推。"
