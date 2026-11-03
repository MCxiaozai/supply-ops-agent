"""独立生成日报数据和库存预警，不负责调度、Agent 决策或消息发送。"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from app.services.sales import sales_summary
from app.services.inventory_forecast import build_inventory_forecast
from app.services.market_price_forecast import build_weekly_top_seller_market_price_forecast
from app.storage.database import connection_scope


def get_low_stock_alerts(threshold: int | None = None) -> dict[str, Any]:
    """读取低于各仓位警戒线的库存；传入阈值时统一按该值覆盖。"""
    if threshold is not None and threshold < 0:
        raise ValueError("库存阈值不能小于 0")
    threshold_expression = (
        "?"
        if threshold is not None
        else "i.safety_stock AND i.safety_stock > 0"
    )
    parameters = (threshold,) if threshold is not None else ()
    with connection_scope() as connection:
        rows = connection.execute(
            f"""
            SELECT p.sku, p.name, p.category, p.brand, p.manufacturer_part_number,
                   w.code AS warehouse_code, i.on_hand, i.reserved, i.in_transit,
                   i.safety_stock, i.on_hand - i.reserved AS available,
                   i.updated_at AS updated_at
            FROM inventory i
            JOIN products p ON p.id = i.product_id
            JOIN warehouses w ON w.id = i.warehouse_id
            WHERE p.is_active = 1 AND i.on_hand - i.reserved <= {threshold_expression}
            ORDER BY available, p.sku, w.code
            """,
            parameters,
        ).fetchall()
    return {
        "threshold": threshold,
        "threshold_mode": "override" if threshold is not None else "per_inventory_row",
        "total": len(rows),
        "items": [dict(row) for row in rows],
    }


def get_inventory_alerts(threshold: int | None = None) -> dict[str, Any]:
    """读取警戒线 1.5 倍范围内的仓位，并区分告急与预警。"""
    if threshold is not None and threshold < 0:
        raise ValueError("库存阈值不能小于 0")
    safety_line = "i.safety_stock" if threshold is None else "?"
    range_condition = (
        "i.safety_stock > 0 AND (i.on_hand - i.reserved) <= i.safety_stock * 1.5"
        if threshold is None
        else "(i.on_hand - i.reserved) <= ? * 1.5"
    )
    parameters: tuple[int, ...] = () if threshold is None else (threshold, threshold, threshold, threshold)
    with connection_scope() as connection:
        rows = connection.execute(
            f"""
            SELECT p.sku, p.name, w.code AS warehouse_code,
                   i.on_hand, i.reserved, i.in_transit,
                   {safety_line} AS safety_stock,
                   i.on_hand - i.reserved AS available,
                   CASE WHEN i.on_hand - i.reserved <= {safety_line}
                        THEN 'urgent' ELSE 'watch' END AS severity
            FROM inventory i
            JOIN products p ON p.id = i.product_id
            JOIN warehouses w ON w.id = i.warehouse_id
            WHERE p.is_active = 1 AND {range_condition}
            ORDER BY CASE WHEN i.on_hand - i.reserved <= {safety_line} THEN 0 ELSE 1 END,
                     available, p.sku, w.code
            """,
            parameters,
        ).fetchall()
    items = [dict(row) for row in rows]
    return {
        "threshold": threshold,
        "threshold_mode": "override" if threshold is not None else "per_inventory_row",
        "warning_multiplier": 1.5,
        "total": len(items),
        "urgent_total": sum(item["severity"] == "urgent" for item in items),
        "watch_total": sum(item["severity"] == "watch" for item in items),
        "items": items,
    }


def add_forecast_dates_to_inventory_alerts(
    alerts: dict[str, Any], *, days: int = 30, horizon: int = 60
) -> dict[str, Any]:
    """将预测日期按商品和仓库补入告警结果，不改变告警分级口径。"""
    forecast = build_inventory_forecast(days=days, horizon=horizon, limit=200, only_risky=False)
    forecast_by_key = {
        (item["sku"], item["warehouse_code"]): item
        for item in forecast.get("items", [])
    }
    enriched_items = []
    for alert in alerts.get("items", []):
        item = dict(alert)
        prediction = forecast_by_key.get((item.get("sku"), item.get("warehouse_code")))
        if prediction:
            safety_date = prediction.get("estimated_safety_stock_date")
            # 临时统一阈值与商品仓位警戒线不同，需按当前查询阈值重新定位首次越线日期。
            if alerts.get("threshold") is not None:
                override = int(alerts["threshold"])
                safety_date = forecast.get("as_of_date") if int(item.get("available") or 0) <= override else None
                for point in prediction.get("daily_projection", []):
                    if float(point.get("projected_available") or 0) <= override:
                        safety_date = point.get("date")
                        break
            item.update({
                "estimated_safety_stock_date": safety_date,
                "estimated_stockout_date": prediction.get("estimated_stockout_date"),
                "forecast_status": prediction.get("status"),
                "forecast_as_of_date": forecast.get("as_of_date"),
                "forecast_horizon_days": forecast.get("horizon_days", horizon),
            })
        enriched_items.append(item)
    return {**alerts, "items": enriched_items, "forecast_as_of_date": forecast.get("as_of_date"),
            "forecast_horizon_days": forecast.get("horizon_days", horizon)}


def build_daily_report(
    report_date: date | None = None, *, low_stock_threshold: int | None = None
) -> dict[str, Any]:
    """生成指定日期的结构化日报数据；不发送消息，也不触发任何写操作。"""
    local_zone = ZoneInfo("Asia/Shanghai")
    report_date = report_date or datetime.now(local_zone).date()
    sales = sales_summary(report_date, report_date)
    low_stock = get_low_stock_alerts(low_stock_threshold)
    inventory_alerts = get_inventory_alerts(low_stock_threshold)
    forecast = build_inventory_forecast(days=30, horizon=14, limit=8, only_risky=True)
    hot_product = (sales.get("top_products") or [None])[0]
    price_forecast = (
        build_weekly_top_seller_market_price_forecast(
            sku=str(hot_product["sku"]),
            as_of_date=datetime.now(local_zone).date(),
            trend_days=21,
            horizon_days=1,
        )
        if hot_product and hot_product.get("sku")
        else {
            "status": "no_sales",
            "product": None,
            "price_forecast": None,
            "note": "当日没有有效销量，暂无法从日报热销商品中选择型号。",
        }
    )

    with connection_scope() as connection:
        inventory = connection.execute(
            """
            SELECT COUNT(DISTINCT p.id) AS stocked_product_count,
                   COALESCE(SUM(i.on_hand), 0) AS on_hand,
                   COALESCE(SUM(i.reserved), 0) AS reserved,
                   COALESCE(SUM(i.on_hand - i.reserved), 0) AS available,
                   COALESCE(SUM(i.in_transit), 0) AS in_transit
            FROM inventory i JOIN products p ON p.id = i.product_id
            WHERE p.is_active = 1
            """
        ).fetchone()

    return {
        "report_date": report_date.isoformat(),
        "generated_at": datetime.now(local_zone).isoformat(timespec="seconds"),
        "currency": "CNY",
        "sales": sales,
        "inventory": dict(inventory),
        "low_stock": low_stock,
        "inventory_alerts": inventory_alerts,
        "inventory_forecast": forecast,
        "market_price_forecast": price_forecast,
        "data_notes": [
            "销售汇总不包含未支付和已取消订单。",
            "库存为日报生成时的当前快照，不是指定日期的历史库存。",
            "商城价格预测以日报热销型号为对象，按日报生成时已记录的近期商城报价线性估算次日价格。",
        ],
    }


def render_daily_report_markdown(report: dict[str, Any]) -> str:
    """将结构化日报渲染为稳定格式的 Markdown 文本。"""
    totals = report["sales"]["totals"]
    inventory = report["inventory"]
    low_stock = report["low_stock"]
    inventory_alerts = report.get("inventory_alerts") or {
        "items": low_stock.get("items", []),
        "total": low_stock.get("total", 0),
        "urgent_total": low_stock.get("total", 0),
        "watch_total": 0,
        "warning_multiplier": 1.5,
    }
    low_stock_label = (
        "各仓位警戒线"
        if low_stock["threshold"] is None
        else f"可用量 ≤ {low_stock['threshold']}"
    )
    lines = [
        f"# 供货业务日报（{report['report_date']}）",
        "",
        f"> 生成时间：{report['generated_at']}",
        "",
        "## 销售汇总",
        "| 指标 | 数值 |",
        "| --- | ---: |",
        f"| 净销售额 | ¥{totals['net_sales']} |",
        f"| 有效订单数 | {totals['order_count']} 笔 |",
        f"| 销售数量 | {totals['units_sold']} 件 |",
        f"| 退款金额 | ¥{totals['refund_amount']} |",
        "",
        "## 当前库存（日报生成时快照）",
        "| 指标 | 数量 |",
        "| --- | ---: |",
        f"| 有库存记录的商品数 | {inventory['stocked_product_count']} 种 |",
        f"| 现货 | {inventory['on_hand']} 件 |",
        f"| 预留 | {inventory['reserved']} 件 |",
        f"| 可用 | {inventory['available']} 件 |",
        f"| 在途 | {inventory['in_transit']} 件 |",
        "",
        f"## 库存预警与告急（{low_stock_label}；预警范围至警戒线的 1.5 倍）",
    ]
    if inventory_alerts["items"]:
        lines.extend([
            "| 状态 | SKU | 商品 | 仓库 | 可用 | 警戒线 | 现货 | 预留 | 在途 |",
            "| --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: |",
        ])
        lines.extend(
            f"| {'告急' if item.get('severity') == 'urgent' else '预警'} | "
            f"{item['sku']} | {item['name']} | {item['warehouse_code']} | "
            f"{item['available']} | {item['safety_stock']} | {item['on_hand']} | "
            f"{item['reserved']} | {item['in_transit']} |"
            for item in inventory_alerts["items"]
        )
    else:
        lines.extend(["", "当前没有处于警戒线 1.5 倍范围内的库存项。"])
    forecast = report.get("inventory_forecast") or {}
    forecast_items = forecast.get("items") or []
    lines.extend([
        "",
        "## 库存消耗预测（估算）",
        f"统计窗口：{forecast.get('window_start', '—')} 至 {forecast.get('window_end', '—')}；"
        f"按商品和仓库归属汇总已发货销量，日均统计 {forecast.get('window_days', 30)} 天；"
        f"告急 ≤ 7 天，观察 ≤ {forecast.get('horizon_days', 14)} 天；可用库存不含在途。",
    ])
    if forecast_items:
        lines.extend([
            "| SKU | 商品 | 仓库 | 可用库存 | 日均销量 | 预计可售天数 | 预计低于警戒线 | 预计见底日期 | 状态 |",
            "| --- | --- | --- | ---: | ---: | ---: | --- | --- | --- |",
        ])
        for item in forecast_items:
            cover = f"{item['days_of_cover']} 天" if item.get("days_of_cover") is not None else "—"
            status_labels = {
                "out_of_stock": "无可用库存", "urgent": "告急", "watch": "需关注",
                "healthy": "正常", "no_recent_sales": "近期无销量", "insufficient_data": "样本不足",
                "warehouse_data_incomplete": "仓库销量归属不完整",
            }
            lines.append(
                f"| {item['sku']} | {item['product_name']} | {item['warehouse_code']} | {item['available']} 件 | "
                f"{item['daily_demand']} 件/天 | {cover} | "
                f"{item.get('estimated_safety_stock_date') or '—'} | "
                f"{item.get('estimated_stockout_date') or '—'} | "
                f"{status_labels.get(item['status'], item['status'])} |"
            )
    else:
        insufficient = (forecast.get("summary") or {}).get("insufficient_data_count", 0)
        if insufficient:
            lines.append(f"没有发现可确认的告急项；另有 {insufficient} 项商品销量样本不足，暂不估算可售天数。")
        else:
            lines.append("近 30 天没有发现达到告急或观察阈值的库存项。")
    forecast_summary = forecast.get("summary") or {}
    if forecast_summary.get("unmapped_sales_item_count", 0):
        lines.append(
            f"另有 {forecast_summary['unmapped_sales_item_count']} 条历史订单明细（"
            f"{forecast_summary.get('unmapped_sales_units', 0)} 件销量）没有仓库归属，"
            "无法用于分仓预测；相关仓位的断货日期暂不估算。"
        )
    lines.append(f"预测说明：{forecast.get('caveat', '估算结果仅供参考。')}")
    lines.extend([
        "",
        "## 热销商品",
        "| SKU | 商品 | 销量 | 折后金额（未分摊退款） |",
        "| --- | --- | ---: | ---: |",
    ])
    if report["sales"]["top_products"]:
        lines.extend(
            f"| {item['sku']} | {item['product_name']} | {item['units_sold']} 件 | "
            f"¥{item['sales_after_discount_before_refunds']} |"
            for item in report["sales"]["top_products"]
        )
    else:
        lines.append("| — | 当日暂无有效销售订单 | 0 件 | ¥0.00 |")
    market_result = report.get("market_price_forecast") or {}
    price_result = market_result.get("price_forecast") or {}
    product = market_result.get("product") or {}
    lines.extend(["", "## 热销型号次日商城价格预测（估算）"])
    if market_result.get("status") == "no_sales" or not product.get("sku"):
        lines.append(market_result.get("note") or "当日没有有效销量，暂无法选择用于价格预测的型号。")
    elif price_result.get("status") != "predicted":
        lines.append(price_result.get("note") or "近期有效商城报价样本不足，暂无法预测次日价格。")
    else:
        change_pct = price_result.get("change_pct")
        change_text = f"{float(change_pct):+.2f}%" if change_pct is not None else "—"
        fit_score = price_result.get("r_squared")
        fit_text = f"{float(fit_score) * 100:.1f}%" if fit_score is not None else "—"
        lines.extend([
            f"预测型号：**{product.get('sku')} {product.get('name', '')}**（按 {report['report_date']} 的销量选取）。",
            "价格基于日报生成时可查到的商城报价；历史日报中的预测也是以本次生成时的最新价格数据计算。",
            "",
            "| 最新商城中位价 | 最新报价日期 | 预测日期 | 预测商城中位价 | 预计波动 | 拟合度（R²） |",
            "| ---: | --- | --- | ---: | ---: | ---: |",
            f"| ¥{price_result.get('latest_median_price', '—')} | {price_result.get('latest_median_date') or '—'} | "
            f"{price_result.get('predicted_date') or '—'} | ¥{price_result.get('predicted_median_price', '—')} | "
            f"{change_text} | {fit_text} |",
            "",
            f"拟合样本：近 {price_result.get('fit_window_days', '—')} 天内 {price_result.get('sample_days', 0)} 个有效报价日；"
            "拟合度表示线性模型对历史样本的贴合程度，不代表预测准确率。",
        ])
    lines.extend([
        "",
        "## 统计口径",
        "- 销售汇总不包含未支付和已取消订单。",
        "- 库存为日报生成时的当前快照，不代表指定日期的历史库存。",
        "- 热销商品金额为折后金额，尚未按商品分摊订单退款。",
        "- 商城价格是已记录的平台零售价；次日价格为线性趋势估算，不代表本地成交价或采购价。",
    ])
    return "\n".join(lines)


def build_weekly_report(
    start_date: date | None = None,
    end_date: date | None = None,
    *,
    include_market_price: bool = False,
) -> dict[str, Any]:
    """生成指定日期范围的结构化周报；未指定时取上一完整自然周。"""
    local_zone = ZoneInfo("Asia/Shanghai")
    if start_date is None and end_date is None:
        today = datetime.now(local_zone).date()
        this_monday = today - timedelta(days=today.weekday())
        start_date = this_monday - timedelta(days=7)
        end_date = this_monday - timedelta(days=1)
    elif start_date is None or end_date is None:
        raise ValueError("周报开始日期和结束日期必须同时提供")
    if end_date < start_date:
        raise ValueError("周报结束日期不能早于开始日期")

    sales = sales_summary(start_date, end_date)
    report = {
        "start_date": start_date.isoformat(),
        "end_date": end_date.isoformat(),
        "generated_at": datetime.now(local_zone).isoformat(timespec="seconds"),
        "currency": "CNY",
        "sales": sales,
        "data_notes": [
            "销售汇总不包含未支付和已取消订单。",
            "热销商品金额为折后金额，尚未按商品分摊订单退款。",
            "每日销售表会补齐日期范围内没有有效订单的日期，并以 0 展示。",
        ],
    }
    if include_market_price:
        top_product = (sales.get("top_products") or [None])[0]
        if top_product:
            # 复用周报已算出的热销 SKU；价格曲线以报告生成当天为 0 点。
            as_of_date = datetime.now(local_zone).date()
            report["market_price"] = build_weekly_top_seller_market_price_forecast(
                sku=str(top_product["sku"]),
                as_of_date=as_of_date,
                trend_days=8,
            )
        else:
            report["market_price"] = {
                "status": "no_sales",
                "product": None,
                "price_forecast": None,
                "note": "本周没有有效销售商品，无法确定热销型号。",
            }
    return report


def render_weekly_report_markdown(report: dict[str, Any]) -> str:
    """按固定章节和表格格式渲染周报，供页面、Agent 和定时任务复用。"""
    sales = report["sales"]
    totals = sales["totals"]
    start_date = date.fromisoformat(report["start_date"])
    end_date = date.fromisoformat(report["end_date"])
    daily_rows = {item["date"]: item for item in sales["daily"]}
    lines = [
        f"# 供货业务周报（{report['start_date']} 至 {report['end_date']}）",
        "",
        f"> 生成时间：{report['generated_at']}",
        "",
        "## 销售汇总",
        "| 指标 | 数值 |",
        "| --- | ---: |",
        f"| 净销售额 | ¥{totals['net_sales']} |",
        f"| 有效订单数 | {totals['order_count']} 笔 |",
        f"| 销售数量 | {totals['units_sold']} 件 |",
        f"| 退款金额 | ¥{totals['refund_amount']} |",
        "",
        "## 每日销售",
        "| 日期 | 净销售额 | 订单数 | 销量 |",
        "| --- | ---: | ---: | ---: |",
    ]
    # 每天都列出，避免无订单日期从周报趋势中消失。
    day = start_date
    while day <= end_date:
        key = day.isoformat()
        item = daily_rows.get(key)
        if item:
            lines.append(
                f"| {key} | ¥{item['net_sales']} | {item['order_count']} 笔 | {item['units_sold']} 件 |"
            )
        else:
            lines.append(f"| {key} | ¥0.00 | 0 笔 | 0 件 |")
        day += timedelta(days=1)

    lines.extend([
        "",
        "## 热销商品（按销量）",
        "| 排名 | SKU | 商品 | 销量 | 折后金额（未分摊退款） |",
        "| ---: | --- | --- | ---: | ---: |",
    ])
    if sales["top_products"]:
        lines.extend(
            f"| {index} | {item['sku']} | {item['product_name']} | {item['units_sold']} 件 | "
            f"¥{item['sales_after_discount_before_refunds']} |"
            for index, item in enumerate(sales["top_products"], start=1)
        )
    else:
        lines.append("| — | — | 本周暂无有效销售订单 | 0 件 | ¥0.00 |")

    market_result = report.get("market_price")
    if isinstance(market_result, dict):
        lines.extend(["", "## 热销型号商城价格走势与预测"])
        product = market_result.get("product") or {}
        forecast = market_result.get("price_forecast") or {}
        if market_result.get("status") == "no_sales" or not product.get("sku"):
            lines.append("本周没有有效销售商品，暂无法确定需要分析价格的型号。")
        elif market_result.get("status") == "product_unavailable":
            lines.append(f"本周热销型号 {product.get('sku')} 已不在启用商品档案中，无法关联商城报价。")
        else:
            lines.extend([
                f"热销型号：**{product.get('sku')} {product.get('name', '')}**",
                f"时间口径：销量按本报告统计周期（{report['start_date']} 至 {report['end_date']}）选出热销型号；价格走势读取该型号截至 {forecast.get('as_of_date', '周报生成日')} 的近期商城报价，预测从该日期向后 7 天，不代表销售统计周期结束时作出的历史预测。表格使用相对天数，折线图横坐标显示具体日期并将基准日标为“今天”。",
                "",
                "| 相对日期 | 实际日期 | 最低价 | 中位价 / 预测中位价 | 数据 |",
                "| ---: | --- | ---: | ---: | --- |",
            ])
            trend_by_date = {item["date"]: item for item in forecast.get("trend", [])}
            median_forecast_by_date = {
                item["date"]: item for item in forecast.get("median_forecast", [])
            }
            anchor_date = date.fromisoformat(forecast.get("as_of_date") or report["generated_at"][:10])
            chart_labels: list[str] = []
            low_values: list[float | None] = []
            median_values: list[float | None] = []
            predicted_values: list[float | None] = []
            for offset in range(-7, 8):
                current_date = (anchor_date + timedelta(days=offset)).isoformat()
                relative_label = "0" if offset == 0 else (f"+{offset}" if offset > 0 else str(offset))
                chart_labels.append("今天" if offset == 0 else current_date[5:])
                history = trend_by_date.get(current_date)
                median_projection = median_forecast_by_date.get(current_date)
                low_value = history.get("lowest_price") if history else None
                actual_median = history.get("median_price") if history else None
                projected_median = median_projection.get("median_price") if median_projection else None
                low_values.append(float(low_value) if low_value is not None else None)
                median_values.append(float(actual_median) if actual_median is not None else None)
                predicted_values.append(float(projected_median) if projected_median is not None else None)

                if offset <= 0:
                    shown_median = actual_median or "—"
                    data_type = "历史商城报价" if history and actual_median is not None else "无报价记录"
                    shown_low = low_value or "—"
                else:
                    shown_median = projected_median or "—"
                    data_type = "中位价线性预测" if projected_median is not None and forecast.get("status") == "predicted" else "样本不足，未预测"
                    shown_low = "—"
                lines.append(
                    f"| {relative_label} | {current_date} | {('¥' + shown_low) if shown_low != '—' else '—'} | "
                    f"{('¥' + shown_median) if shown_median != '—' else '—'} | {data_type} |"
                )

            # 让实际中位价与预测中位价在今天相接，使用不同图例颜色区分预测段。
            forecast_series: dict[str, Any] = {
                "name": "预测中位价",
                "values": predicted_values,
                "color": 4,
                "dashed": True,
            }
            if forecast.get("status") == "predicted":
                today_index = 7
                predicted_values[today_index] = median_values[today_index] or predicted_values[today_index]
                historical_medians = [
                    (index, value)
                    for index, value in enumerate(median_values[:today_index + 1])
                    if value is not None
                ]
                if historical_medians:
                    latest_index, latest_value = historical_medians[-1]
                    if latest_index < today_index:
                        forecast_series["bridge_from"] = {
                            "index": latest_index,
                            "value": latest_value,
                        }
            chart = {
                "type": "line",
                "title": f"{product.get('sku')} 商城价格：历史与未来 7 天预测",
                "unit": "元",
                "labels": chart_labels,
                "series": [
                    {"name": "历史最低价", "values": low_values, "color": 0},
                    {"name": "历史中位价", "values": median_values, "color": 1},
                    forecast_series,
                ],
            }
            chart_point_count = sum(
                any(series_value is not None for series_value in values)
                for values in zip(low_values, median_values, predicted_values)
            )
            if chart_point_count >= 3:
                lines.extend(["", "```chart", json.dumps(chart, ensure_ascii=False), "```"])
            else:
                lines.append("有效价格日期少于 3 天，暂不绘制折线图。")
            lines.append(
                f"价格口径：每家商家每天取最新一条有效 CNY 商城标价；最低价和中位价仅基于有记录的商家，"
                f"不含运费税费；缺失日期不补造数值，折线跨过缺失日期连接相邻记录。"
                f"{'预测虚线从最近的历史中位价接至今天。' if forecast.get('status') == 'predicted' else ''}"
                f"{forecast.get('note', market_result.get('caveat', ''))}"
            )

    lines.extend([
        "",
        "## 统计口径",
        "- 销售汇总不包含未支付和已取消订单。",
        "- 净销售额和退款金额按订单统计口径计算。",
        "- 热销商品按销量排序；金额为折后金额，尚未按商品分摊订单退款。",
    ])
    return "\n".join(lines)
