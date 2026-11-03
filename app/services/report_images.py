"""将结构化业务日报绘制为固定版式 PNG 图片。"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

from PIL import Image, ImageDraw, ImageFont

from app.storage.database import PROJECT_ROOT


_COLORS = {
    "background": "#F4F7FB",
    "card": "#FFFFFF",
    "ink": "#1F2937",
    "muted": "#667085",
    "line": "#E4EAF2",
    "blue": "#3973D6",
    "blue_light": "#EAF1FF",
    "green": "#21845A",
    "green_light": "#E8F6EE",
    "yellow": "#9A6500",
    "yellow_light": "#FFF4D6",
    "red": "#B93838",
    "red_light": "#FDE9E8",
}


def _font_paths() -> tuple[Path, Path]:
    """按常见系统位置查找可渲染中文的字体。"""
    candidates = (
        (Path("C:/Windows/Fonts/msyh.ttc"), Path("C:/Windows/Fonts/msyhbd.ttc")),
        (Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"), Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc")),
        (Path("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc"), Path("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc")),
    )
    for regular, bold in candidates:
        if regular.exists():
            return regular, bold if bold.exists() else regular
    raise RuntimeError("未找到中文字体；请安装微软雅黑、思源黑体或文泉驿正黑字体。")


def _money(value: Any, currency: str) -> str:
    """格式化日报金额；输入金额仍以日报服务提供的数据为准。"""
    try:
        amount = float(value)
    except (TypeError, ValueError):
        return "—"
    symbol = "¥" if currency == "CNY" else f"{currency} "
    return f"{symbol}{amount:,.2f}"


def _short_text(value: Any, limit: int) -> str:
    text = str(value if value is not None else "—").replace("\n", " ").strip()
    return text if len(text) <= limit else f"{text[: limit - 1]}…"


def _fit_text(draw: ImageDraw.ImageDraw, value: Any, font: ImageFont.FreeTypeFont, max_width: int) -> str:
    """按字体实际像素宽度截断文本，避免中英文字符宽度差异造成误截。"""
    text = str(value if value is not None else "—").replace("\n", " ").strip()
    if draw.textbbox((0, 0), text, font=font)[2] <= max_width:
        return text
    while text and draw.textbbox((0, 0), f"{text}…", font=font)[2] > max_width:
        text = text[:-1]
    return f"{text}…" if text else "…"


def _wrap_text(
    draw: ImageDraw.ImageDraw,
    value: Any,
    font: ImageFont.FreeTypeFont,
    max_width: int,
) -> list[str]:
    """按实际像素宽度换行，适配中英文混排说明。"""
    text = str(value if value is not None else "").replace("\n", " ").strip()
    lines: list[str] = []
    current = ""
    for character in text:
        candidate = current + character
        if current and draw.textbbox((0, 0), candidate, font=font)[2] > max_width:
            lines.append(current)
            current = character
        else:
            current = candidate
    if current:
        lines.append(current)
    return lines or [""]


def _draw_weekly_market_price_card(
    draw: ImageDraw.ImageDraw,
    report: dict[str, Any],
    fonts: dict[str, ImageFont.FreeTypeFont],
    *,
    x: int,
    y: int,
    width: int,
) -> int:
    """绘制周报热销型号的当前商城价格走势与未来中位价预测。"""
    market = report.get("market_price") or {}
    product = market.get("product") or {}
    forecast = market.get("price_forecast") or {}
    card_height = 470 if product.get("sku") and market.get("status") != "product_unavailable" else 174
    right = x + width
    draw.rounded_rectangle((x, y, right, y + card_height), radius=18, fill=_COLORS["card"])
    draw.text((x + 24, y + 18), "热销型号商城价格走势与预测", font=fonts["section"], fill=_COLORS["ink"])

    if not product.get("sku"):
        message = "本周没有有效销售商品，暂无法确定需要分析价格的型号。"
        draw.text((x + 24, y + 66), message, font=fonts["body"], fill=_COLORS["muted"])
        return card_height
    if market.get("status") == "product_unavailable":
        message = f"本周热销型号 {product.get('sku')} 已不在启用商品档案中，无法关联商城报价。"
        draw.text((x + 24, y + 66), _fit_text(draw, message, fonts["body"], width - 48), font=fonts["body"], fill=_COLORS["muted"])
        return card_height

    sku_name = f"{product.get('sku')}  {product.get('name', '')}"
    draw.text((x + 24, y + 56), _fit_text(draw, sku_name, fonts["body_bold"], width - 48), font=fonts["body_bold"], fill=_COLORS["ink"])
    as_of_date = forecast.get("as_of_date") or report.get("generated_at", "")[:10]
    time_note = (
        f"销售型号按 {report['start_date']} 至 {report['end_date']} 周销量选出；价格走势截至 {as_of_date}，"
        "预测从该日向后 7 天，不代表销售周期结束时作出的历史预测。横轴“今天”为价格基准日。"
    )
    note_lines = _wrap_text(draw, time_note, fonts["small"], width - 48)
    note_y = y + 84
    for line in note_lines[:2]:
        draw.text((x + 24, note_y), line, font=fonts["small"], fill=_COLORS["muted"])
        note_y += 20

    trend_by_date = {item["date"]: item for item in forecast.get("trend", [])}
    median_by_date = {item["date"]: item for item in forecast.get("median_forecast", [])}
    if not as_of_date:
        as_of_date = date.today().isoformat()
    anchor = date.fromisoformat(as_of_date)
    offsets = list(range(-7, 8))
    labels: list[str] = []
    lowest_values: list[float | None] = []
    actual_median_values: list[float | None] = []
    predicted_median_values: list[float | None] = []
    for offset in offsets:
        key = (anchor + timedelta(days=offset)).isoformat()
        labels.append("今天" if offset == 0 else key[5:])
        history = trend_by_date.get(key) or {}
        projected = median_by_date.get(key) or {}
        low_value = history.get("lowest_price")
        actual_median = history.get("median_price")
        predicted_median = projected.get("median_price")
        lowest_values.append(float(low_value) if low_value is not None else None)
        actual_median_values.append(float(actual_median) if actual_median is not None else None)
        predicted_median_values.append(float(predicted_median) if predicted_median is not None else None)

    if forecast.get("status") == "predicted":
        predicted_median_values[7] = actual_median_values[7] or predicted_median_values[7]
    bridge_from = next(
        (
            (index, actual_median_values[index])
            for index in range(6, -1, -1)
            if actual_median_values[index] is not None
        ),
        None,
    ) if forecast.get("status") == "predicted" and actual_median_values[7] is None else None

    series = [
        ("历史最低价", lowest_values, _COLORS["blue"], False),
        ("历史中位价", actual_median_values, _COLORS["green"], False),
        ("预测中位价", predicted_median_values, _COLORS["red"], True),
    ]
    chart_values = [value for _, values, _, _ in series for value in values if value is not None]
    legend_y = y + 145
    legend_x = x + 26
    for title, _, color, dashed in series:
        if dashed:
            for dash_start in range(0, 18, 8):
                draw.line((legend_x + dash_start, legend_y + 8, min(legend_x + dash_start + 5, legend_x + 18), legend_y + 8), fill=color, width=3)
        else:
            draw.line((legend_x, legend_y + 8, legend_x + 18, legend_y + 8), fill=color, width=3)
        draw.text((legend_x + 24, legend_y), title, font=fonts["small"], fill=_COLORS["muted"])
        legend_x += 150

    if chart_values:
        plot_left, plot_right = x + 82, right - 28
        plot_top, plot_bottom = y + 178, y + 352
        raw_min, raw_max = min(chart_values), max(chart_values)
        padding = (raw_max - raw_min) * 0.16 or max(1, abs(raw_max) * 0.03)
        axis_min = max(0.0, raw_min - padding)
        axis_max = raw_max + padding
        axis_span = max(axis_max - axis_min, 1.0)
        x_at = lambda index: plot_left + (plot_right - plot_left) * index / (len(offsets) - 1)
        y_at = lambda value: plot_bottom - (value - axis_min) / axis_span * (plot_bottom - plot_top)
        for tick in range(4):
            value = axis_max - axis_span * tick / 3
            tick_y = y_at(value)
            draw.line((plot_left, tick_y, plot_right, tick_y), fill=_COLORS["line"], width=1)
            draw.text((x + 18, tick_y - 8), f"{value:.2f}", font=fonts["small"], fill=_COLORS["muted"])

        for title, values, color, dashed in series:
            prior: tuple[int, float] | None = None
            if title == "预测中位价" and bridge_from is not None:
                prior = (int(x_at(bridge_from[0])), y_at(float(bridge_from[1])))
            for index, value in enumerate(values):
                if value is None:
                    continue
                center = (int(x_at(index)), int(y_at(value)))
                if prior is not None:
                    if dashed:
                        _draw_dashed_line(draw, prior, center, color, width=3)
                    else:
                        draw.line((prior, center), fill=color, width=3)
                radius = 4
                draw.ellipse((center[0] - radius, center[1] - radius, center[0] + radius, center[1] + radius), fill=_COLORS["card"], outline=color, width=3)
                prior = center

        # 日期刻度保留首尾、中间的今天以及隔日标签，避免横向拥挤。
        for index in (0, 2, 4, 6, 7, 8, 10, 12, 14):
            label = labels[index]
            box = draw.textbbox((0, 0), label, font=fonts["small"])
            draw.text((int(x_at(index) - (box[2] - box[0]) / 2), y + 357), label, font=fonts["small"], fill=_COLORS["muted"])
    else:
        draw.text((x + 24, y + 220), "近期没有足够的商城价格记录，暂无法绘制走势。", font=fonts["body"], fill=_COLORS["muted"])

    if forecast.get("status") == "predicted":
        summary = (
            f"未来 7 天中位价：¥{forecast.get('predicted_median_price', '—')}（{forecast.get('note', '趋势外推')}）"
        )
    elif forecast.get("status") == "no_price_data":
        summary = "近 8 天没有有效商城报价；价格预测暂不可用。"
    else:
        summary = f"有效价格日期不足 {forecast.get('minimum_sample_days', 5)} 天；暂不生成中位价预测。"
    summary_y = y + 390
    draw.text((x + 24, summary_y), _fit_text(draw, summary, fonts["body_bold"], width - 48), font=fonts["body_bold"], fill=_COLORS["ink"])
    bridge_note = "预测虚线从最近历史中位价接至今天；" if forecast.get("status") == "predicted" else ""
    caveat = f"口径：每日取商家最新有效 CNY 商城标价，不含运费和税费；缺失日期不补值，{bridge_note}线性外推仅作参考。"
    caveat_lines = _wrap_text(draw, caveat, fonts["small"], width - 48)
    for index, line in enumerate(caveat_lines[:2]):
        draw.text((x + 24, summary_y + 27 + index * 19), line, font=fonts["small"], fill=_COLORS["muted"])
    return card_height


def _draw_dashed_line(
    draw: ImageDraw.ImageDraw,
    start: tuple[int, int],
    end: tuple[int, int],
    color: str,
    *,
    width: int = 3,
    dash_length: int = 8,
    gap_length: int = 5,
) -> None:
    """沿两点连线绘制虚线，用于区分预测价格段。"""
    dx, dy = end[0] - start[0], end[1] - start[1]
    distance = (dx * dx + dy * dy) ** 0.5
    if distance <= 0:
        return
    step = dash_length + gap_length
    for offset in range(0, int(distance), step):
        stop = min(offset + dash_length, distance)
        first_ratio, last_ratio = offset / distance, stop / distance
        draw.line(
            (
                (round(start[0] + dx * first_ratio), round(start[1] + dy * first_ratio)),
                (round(start[0] + dx * last_ratio), round(start[1] + dy * last_ratio)),
            ),
            fill=color,
            width=width,
        )


def generate_daily_report_image(
    report: dict[str, Any], output_path: str | Path | None = None
) -> Path:
    """将 build_daily_report 返回的数据绘制为固定格式日报 PNG。"""
    regular_path, bold_path = _font_paths()
    fonts = {
        "title": ImageFont.truetype(str(bold_path), 34),
        "section": ImageFont.truetype(str(bold_path), 23),
        "body_bold": ImageFont.truetype(str(bold_path), 17),
        "body": ImageFont.truetype(str(regular_path), 17),
        "small": ImageFont.truetype(str(regular_path), 14),
        "metric": ImageFont.truetype(str(bold_path), 28),
    }
    width, margin, gap = 1200, 56, 18
    inner_width = width - margin * 2
    sales = report.get("sales") or {}
    totals = sales.get("totals") or {}
    inventory = report.get("inventory") or {}
    low_stock = report.get("low_stock") or {}
    inventory_alerts = report.get("inventory_alerts") or low_stock
    forecast = report.get("inventory_forecast") or {}
    currency = str(report.get("currency") or "CNY")
    hot_products = sales.get("top_products") or []
    low_items = inventory_alerts.get("items") or []
    forecast_items = forecast.get("items") or []
    market_result = report.get("market_price_forecast") or {}
    market_prediction = market_result.get("price_forecast") or {}
    market_product = market_result.get("product") or {}

    # 依据实际行数计算画布高度，限制列表长度以适配手机阅读。
    shown_low = low_items[:6]
    shown_forecast = forecast_items[:6]
    shown_hot = hot_products[:5]
    sections_height = 238 + 132
    sections_height += 74 + max(1, len(shown_low)) * 43 + 82
    sections_height += 74 + max(1, len(shown_forecast)) * 43 + 82
    sections_height += 74 + max(1, len(shown_hot)) * 45 + 90
    sections_height += 184
    height = sections_height + margin * 2
    image = Image.new("RGB", (width, height), _COLORS["background"])
    draw = ImageDraw.Draw(image)

    def rounded_box(box: tuple[int, int, int, int], fill: str, radius: int = 18, outline: str | None = None) -> None:
        draw.rounded_rectangle(box, radius=radius, fill=fill, outline=outline)

    def section_title(y: int, title: str, subtitle: str | None = None) -> int:
        draw.text((margin + 24, y + 20), title, font=fonts["section"], fill=_COLORS["ink"])
        if subtitle:
            draw.text((margin + 24, y + 53), subtitle, font=fonts["small"], fill=_COLORS["muted"])
        return y + 76

    # 顶部标题和日期醒目展示，便于截图或在微信会话里快速识别。
    y = margin
    header_height = 142
    rounded_box((margin, y, width - margin, y + header_height), _COLORS["card"])
    draw.rounded_rectangle((margin, y, margin + 10, y + header_height), radius=5, fill=_COLORS["blue"])
    draw.text((margin + 30, y + 25), "供货业务日报", font=fonts["title"], fill=_COLORS["ink"])
    draw.text((margin + 32, y + 79), str(report.get("report_date") or "日期未提供"), font=fonts["body"], fill=_COLORS["muted"])
    generated_at = str(report.get("generated_at") or "")
    if generated_at:
        draw.text((width - margin - 300, y + 88), f"生成于 {generated_at[:16].replace('T', ' ')}", font=fonts["small"], fill=_COLORS["muted"])
    y += header_height + gap

    # 销售核心指标采用等宽卡片，金额及计数均直接取结构化日报。
    metric_values = [
        ("净销售额", _money(totals.get("net_sales"), currency), _COLORS["blue"], _COLORS["blue_light"]),
        ("有效订单", f"{totals.get('order_count', 0)} 笔", _COLORS["green"], _COLORS["green_light"]),
        ("销售数量", f"{totals.get('units_sold', 0)} 件", _COLORS["blue"], _COLORS["blue_light"]),
        ("退款金额", _money(totals.get("refund_amount"), currency), _COLORS["yellow"], _COLORS["yellow_light"]),
    ]
    metric_width = (inner_width - gap * 3) // 4
    for index, (label, value, accent, tint) in enumerate(metric_values):
        left = margin + index * (metric_width + gap)
        rounded_box((left, y, left + metric_width, y + 112), _COLORS["card"])
        draw.rounded_rectangle((left + 18, y + 19, left + 53, y + 54), radius=10, fill=tint)
        draw.ellipse((left + 30, y + 31, left + 41, y + 42), fill=accent)
        draw.text((left + 18, y + 64), label, font=fonts["small"], fill=_COLORS["muted"])
        draw.text((left + 18, y + 82), value, font=fonts["body_bold"], fill=_COLORS["ink"])
    y += 112 + gap

    # 库存总览为日报生成时的快照，不伪装成历史库存。
    rounded_box((margin, y, width - margin, y + 116), _COLORS["card"])
    draw.text((margin + 24, y + 18), "当前库存快照", font=fonts["section"], fill=_COLORS["ink"])
    stock_metrics = [
        ("商品种数", f"{inventory.get('stocked_product_count', 0)} 种"),
        ("现货", f"{inventory.get('on_hand', 0)} 件"),
        ("预留", f"{inventory.get('reserved', 0)} 件"),
        ("可用", f"{inventory.get('available', 0)} 件"),
        ("在途", f"{inventory.get('in_transit', 0)} 件"),
    ]
    stock_width = (inner_width - 48) // len(stock_metrics)
    for index, (label, value) in enumerate(stock_metrics):
        x = margin + 24 + index * stock_width
        draw.text((x, y + 62), label, font=fonts["small"], fill=_COLORS["muted"])
        draw.text((x, y + 83), value, font=fonts["body_bold"], fill=_COLORS["ink"])
    y += 116 + gap

    def draw_table_section(
        title: str,
        rows: list[dict[str, Any]],
        columns: list[tuple[str, int, Any]],
        empty_text: str,
        status_key: str | Callable[[dict[str, Any]], str] | None = None,
        footer_note: str | None = None,
    ) -> None:
        nonlocal y
        # 有补充说明时在卡片内预留空间，避免后续卡片覆盖文字。
        box_height = 84 + max(1, len(rows)) * 43 + 20 + (25 if footer_note else 0)
        rounded_box((margin, y, width - margin, y + box_height), _COLORS["card"])
        content_y = section_title(y, title)
        col_x = margin + 24
        for label, col_width, _getter in columns:
            draw.text((col_x, content_y), label, font=fonts["small"], fill=_COLORS["muted"])
            col_x += col_width
        content_y += 28
        if not rows:
            draw.text((margin + 24, content_y + 6), empty_text, font=fonts["body"], fill=_COLORS["muted"])
        for row_index, row in enumerate(rows):
            row_y = content_y + row_index * 43
            if status_key:
                # 可通过字段名或回调统一决定告警颜色，支持库存阈值等业务规则。
                status = status_key(row) if callable(status_key) else row.get(status_key)
                if status in {"urgent", "out_of_stock"}:
                    fill, ink = _COLORS["red_light"], _COLORS["red"]
                else:
                    fill, ink = _COLORS["yellow_light"], _COLORS["yellow"]
                draw.rounded_rectangle((margin + 16, row_y - 3, width - margin - 16, row_y + 34), radius=8, fill=fill)
            else:
                ink = _COLORS["ink"]
                if row_index % 2:
                    draw.rectangle((margin + 16, row_y - 3, width - margin - 16, row_y + 34), fill="#F8FAFD")
            col_x = margin + 24
            for _label, col_width, getter in columns:
                text = _fit_text(draw, getter(row), fonts["small"], col_width - 10)
                draw.text((col_x, row_y + 4), text, font=fonts["small"], fill=ink)
                col_x += col_width
        if footer_note:
            note_y = content_y + max(1, len(rows)) * 43 + 3
            draw.text((margin + 24, note_y), footer_note, font=fonts["small"], fill=_COLORS["muted"])
        y += box_height + gap

    low_label = "各仓位警戒线" if low_stock.get("threshold") is None else f"统一阈值 ≤ {low_stock.get('threshold')} 件"
    draw_table_section(
        f"库存预警与告急 · {inventory_alerts.get('total', len(low_items))} 项",
        shown_low,
        [
            ("SKU / 商品", 455, lambda r: f"{r.get('sku', '—')}  {r.get('name', '—')}"),
            ("仓库", 130, lambda r: r.get("warehouse_code", "—")),
            ("可用", 130, lambda r: f"{r.get('available', '—')} 件"),
            ("警戒线", 150, lambda r: f"{r.get('safety_stock', '—')} 件"),
            ("状态", 145, lambda r: "告急" if r.get("severity") == "urgent" or int(r.get("available") or 0) <= int(r.get("safety_stock") or 0) else "预警"),
        ],
        f"当前没有处于预警范围的库存项（{low_label}；预警范围至警戒线的 1.5 倍）。",
        status_key=lambda row: row.get("severity") or (
            "urgent" if int(row.get("available") or 0) <= int(row.get("safety_stock") or 0) else "watch"
        ),
        footer_note=(
            f"另有 {len(low_items) - len(shown_low)} 项未在图片中展开。"
            if len(low_items) > len(shown_low) else None
        ),
    )

    status_labels = {"out_of_stock": "无库存", "urgent": "告急", "watch": "需关注"}
    draw_table_section(
        "库存消耗预测",
        shown_forecast,
        [
            ("SKU / 商品", 340, lambda r: f"{r.get('sku', '—')}  {r.get('product_name', '—')}"),
            ("仓库", 90, lambda r: r.get("warehouse_code", "—")),
            ("可用", 75, lambda r: f"{r.get('available', '—')} 件"),
            ("可售天数", 105, lambda r: f"{r['days_of_cover']} 天" if r.get("days_of_cover") is not None else "—"),
            ("低于警戒线", 160, lambda r: r.get("estimated_safety_stock_date") or "—"),
            ("预计见底", 150, lambda r: r.get("estimated_stockout_date") or "—"),
            ("状态", 90, lambda r: status_labels.get(r.get("status"), r.get("status", "—"))),
        ],
        "近期没有达到告急或观察阈值的库存项。",
        status_key="status",
        footer_note=(
            f"另有 {len(forecast_items) - len(shown_forecast)} 项未在图片中展开。"
            if len(forecast_items) > len(shown_forecast) else None
        ),
    )

    # 热销商品按销量画水平条形图，并保留明确数字，避免只靠长度判断。
    hot_height = 92 + max(1, len(shown_hot)) * 52 + 26
    rounded_box((margin, y, width - margin, y + hot_height), _COLORS["card"])
    draw.text((margin + 24, y + 20), "当日热销商品", font=fonts["section"], fill=_COLORS["ink"])
    max_units = max((int(item.get("units_sold") or 0) for item in shown_hot), default=0)
    if not shown_hot:
        draw.text((margin + 24, y + 66), "当日暂无有效销售订单。", font=fonts["body"], fill=_COLORS["muted"])
    for index, item in enumerate(shown_hot):
        row_y = y + 66 + index * 52
        label = _short_text(f"{item.get('sku', '—')}  {item.get('product_name', '—')}", 28)
        draw.text((margin + 24, row_y), label, font=fonts["small"], fill=_COLORS["ink"])
        bar_left, bar_right = margin + 500, width - margin - 100
        draw.rounded_rectangle((bar_left, row_y + 3, bar_right, row_y + 22), radius=9, fill="#E9EEF5")
        units = int(item.get("units_sold") or 0)
        bar_width = max(3, int((bar_right - bar_left) * units / max_units)) if max_units else 3
        draw.rounded_rectangle((bar_left, row_y + 3, bar_left + bar_width, row_y + 22), radius=9, fill=_COLORS["blue"])
        draw.text((bar_right + 14, row_y + 1), f"{units} 件", font=fonts["body_bold"], fill=_COLORS["ink"])
    y += hot_height + gap

    # 日报热销型号的次日价格预测沿用价格服务数据，并标清拟合度只是历史贴合程度。
    price_height = 168
    rounded_box((margin, y, width - margin, y + price_height), _COLORS["card"])
    draw.text((margin + 24, y + 18), "热销型号次日商城价格预测（估算）", font=fonts["section"], fill=_COLORS["ink"])
    if market_result.get("status") == "no_sales" or not market_product.get("sku"):
        price_note = market_result.get("note") or "当日没有有效销量，暂无法选择价格预测型号。"
        draw.text((margin + 24, y + 76), _fit_text(draw, price_note, fonts["body"], inner_width - 48), font=fonts["body"], fill=_COLORS["muted"])
    elif market_prediction.get("status") != "predicted":
        price_note = market_prediction.get("note") or "近期有效商城报价样本不足，暂无法预测次日价格。"
        draw.text((margin + 24, y + 76), _fit_text(draw, price_note, fonts["body"], inner_width - 48), font=fonts["body"], fill=_COLORS["muted"])
        draw.text((margin + 24, y + 108), f"型号：{market_product.get('sku')}  {market_product.get('name', '')}", font=fonts["small"], fill=_COLORS["muted"])
    else:
        change_pct = market_prediction.get("change_pct")
        fit_score = market_prediction.get("r_squared")
        direction = market_prediction.get("direction")
        if direction == "down" and change_pct is not None:
            change_text, change_color = f"↓ {abs(float(change_pct)):.2f}%", _COLORS["red"]
        elif direction == "up" and change_pct is not None:
            change_text, change_color = f"↑ {abs(float(change_pct)):.2f}%", _COLORS["green"]
        else:
            change_text, change_color = "—", _COLORS["ink"]
        fit_text = f"{float(fit_score) * 100:.1f}%" if fit_score is not None else "—"
        columns = [
            ("型号 / 商品", 270, f"{market_product.get('sku')}  {market_product.get('name', '')}"),
            ("当前中位价", 140, f"¥{market_prediction.get('latest_median_price', '—')}"),
            ("报价日期", 120, market_prediction.get("latest_median_date") or "—"),
            ("预测日期", 120, market_prediction.get("predicted_date") or "—"),
            ("预测中位价", 155, f"¥{market_prediction.get('predicted_median_price', '—')}"),
            ("预计波动", 130, change_text),
            ("拟合度（R²）", 96, fit_text),
        ]
        table_left, table_top = margin + 20, y + 54
        table_width = sum(column[1] for column in columns)
        header_height, row_height = 30, 37
        draw.rectangle((table_left, table_top, table_left + table_width, table_top + header_height), fill=_COLORS["blue_light"])
        draw.rectangle((table_left, table_top + header_height, table_left + table_width, table_top + header_height + row_height), fill="#F8FAFD")
        draw.rectangle(
            (table_left, table_top, table_left + table_width, table_top + header_height + row_height),
            outline=_COLORS["line"], width=1,
        )
        column_x = table_left
        for label, column_width, value in columns:
            draw.text((column_x + 8, table_top + 7), _fit_text(draw, label, fonts["small"], column_width - 14), font=fonts["small"], fill=_COLORS["muted"])
            value_color = change_color if label == "预计波动" else _COLORS["ink"]
            draw.text((column_x + 8, table_top + header_height + 9), _fit_text(draw, str(value), fonts["small"], column_width - 14), font=fonts["small"], fill=value_color)
            column_x += column_width
            if column_x < table_left + table_width:
                draw.line((column_x, table_top, column_x, table_top + header_height + row_height), fill=_COLORS["line"], width=1)
        draw.line((table_left, table_top + header_height, table_left + table_width, table_top + header_height), fill=_COLORS["line"], width=1)
        draw.text((margin + 24, y + 132), f"使用近 {market_prediction.get('fit_window_days', '—')} 天内 {market_prediction.get('sample_days', 0)} 个有效报价日；拟合度表示历史贴合程度，不代表预测准确率。", font=fonts["small"], fill=_COLORS["muted"])
    y += price_height + gap

    # 口径说明始终保留，强调日报内库存是快照、商城价格是估算。
    note = "销售不含未支付和已取消订单；库存为生成时快照；商城价格基于已记录零售价线性估算。"
    draw.text((margin + 4, y + 4), note, font=fonts["small"], fill=_COLORS["muted"])

    if output_path is None:
        output_dir = PROJECT_ROOT / "data" / "generated" / "reports"
        output_dir.mkdir(parents=True, exist_ok=True)
        output_path = output_dir / f"daily_report_{report.get('report_date', 'unknown')}.png"
    destination = Path(output_path)
    if not destination.is_absolute():
        destination = PROJECT_ROOT / destination
    destination.parent.mkdir(parents=True, exist_ok=True)
    image.save(destination, format="PNG", optimize=True)
    return destination


def generate_weekly_report_image(
    report: dict[str, Any], output_path: str | Path | None = None
) -> Path:
    """将周报结构化数据绘制为固定格式图片，供页面预览和下载。"""
    regular_path, bold_path = _font_paths()
    fonts = {
        "title": ImageFont.truetype(str(bold_path), 34),
        "section": ImageFont.truetype(str(bold_path), 23),
        "body_bold": ImageFont.truetype(str(bold_path), 17),
        "body": ImageFont.truetype(str(regular_path), 16),
        "small": ImageFont.truetype(str(regular_path), 14),
    }
    width, margin, gap = 1200, 56, 18
    inner_width = width - margin * 2
    sales = report.get("sales") or {}
    totals = sales.get("totals") or {}
    start_date = date.fromisoformat(report["start_date"])
    end_date = date.fromisoformat(report["end_date"])
    daily_by_date = {row["date"]: row for row in sales.get("daily", [])}
    total_day_count = max(0, (end_date - start_date).days) + 1
    shown_dates = [
        (start_date + timedelta(days=offset)).isoformat()
        for offset in range(min(total_day_count, 31))
    ]
    extra_note_height = 28 if total_day_count > len(shown_dates) else 0
    products = sorted(
        sales.get("top_products") or [],
        key=lambda item: int(item.get("units_sold") or 0),
        reverse=True,
    )[:8]
    # 每日销售改用固定高度柱状图，避免周报图片随日期行数过度拉长。
    daily_card_height = 286
    product_card_height = 78 + max(1, len(products)) * 50 + extra_note_height
    market_price = report.get("market_price")
    market_price_card_height = (
        470 if market_price and (market_price.get("product") or {}).get("sku")
        and market_price.get("status") != "product_unavailable" else 174
    ) if isinstance(market_price, dict) else 0
    height = (
        margin * 2 + 128 + gap + 112 + gap + daily_card_height + gap + product_card_height
        + (gap + market_price_card_height if isinstance(market_price, dict) else 0)
    )
    image = Image.new("RGB", (width, height), _COLORS["background"])
    draw = ImageDraw.Draw(image)

    # 周报标题区展示统计范围与生成时间，避免和日报日期混淆。
    y = margin
    card_right = width - margin
    draw.rounded_rectangle((margin, y, card_right, y + 128), radius=18, fill=_COLORS["card"])
    draw.rounded_rectangle((margin, y, margin + 10, y + 128), radius=5, fill=_COLORS["blue"])
    draw.text((margin + 30, y + 22), "供货业务周报", font=fonts["title"], fill=_COLORS["ink"])
    draw.text((margin + 32, y + 78), f"统计周期：{report['start_date']} 至 {report['end_date']}", font=fonts["body"], fill=_COLORS["muted"])
    generated_at = str(report.get("generated_at") or "")
    if generated_at:
        draw.text((width - margin - 330, y + 90), f"生成于 {generated_at[:16].replace('T', ' ')}", font=fonts["small"], fill=_COLORS["muted"])
    y += 128 + gap

    # 核心指标使用等宽卡片，金额与数量直接读取周报汇总。
    metric_values = [
        ("净销售额", f"¥{totals.get('net_sales', '0.00')}", _COLORS["blue"], _COLORS["blue_light"]),
        ("有效订单", f"{totals.get('order_count', 0)} 笔", _COLORS["green"], _COLORS["green_light"]),
        ("销售数量", f"{totals.get('units_sold', 0)} 件", _COLORS["blue"], _COLORS["blue_light"]),
        ("退款金额", f"¥{totals.get('refund_amount', '0.00')}", _COLORS["yellow"], _COLORS["yellow_light"]),
    ]
    metric_gap = 16
    metric_width = (inner_width - metric_gap * 3) // 4
    for index, (label, value, accent, tint) in enumerate(metric_values):
        left = margin + index * (metric_width + metric_gap)
        draw.rounded_rectangle((left, y, left + metric_width, y + 112), radius=14, fill=_COLORS["card"])
        draw.rounded_rectangle((left + 16, y + 16, left + 48, y + 48), radius=9, fill=tint)
        draw.ellipse((left + 27, y + 27, left + 37, y + 37), fill=accent)
        draw.text((left + 16, y + 60), label, font=fonts["small"], fill=_COLORS["muted"])
        draw.text((left + 16, y + 81), value, font=fonts["body_bold"], fill=_COLORS["ink"])
    y += 112 + gap

    # 按日期补齐零销售日，并用柱高直观展示每天净销售额。
    daily_height = daily_card_height
    draw.rounded_rectangle((margin, y, card_right, y + daily_height), radius=18, fill=_COLORS["card"])
    draw.text((margin + 24, y + 17), "每日净销售额", font=fonts["section"], fill=_COLORS["ink"])
    draw.text((margin + 220, y + 27), "单位：元", font=fonts["small"], fill=_COLORS["muted"])
    daily_rows = [daily_by_date.get(day_key) or {} for day_key in shown_dates]
    daily_amounts: list[float] = []
    for row in daily_rows:
        try:
            daily_amounts.append(float(row.get("net_sales") or 0))
        except (TypeError, ValueError):
            daily_amounts.append(0.0)

    plot_left, plot_right = margin + 24, card_right - 24
    plot_top, plot_bottom = y + 72, y + 208
    plot_height = plot_bottom - plot_top
    max_amount = max([0.0, *daily_amounts])
    min_amount = min([0.0, *daily_amounts])
    amount_span = max(max_amount - min_amount, 1.0)
    zero_y = plot_top + round(plot_height * max_amount / amount_span)
    draw.line((plot_left, zero_y, plot_right, zero_y), fill=_COLORS["line"], width=2)

    day_count = max(1, len(shown_dates))
    slot_width = (plot_right - plot_left) / day_count
    bar_width = max(8, min(38, int(slot_width * 0.56)))
    date_label_step = max(1, (day_count + 9) // 10)
    for index, (day_key, row, amount) in enumerate(zip(shown_dates, daily_rows, daily_amounts)):
        center_x = plot_left + slot_width * (index + 0.5)
        amount_y = zero_y - round(plot_height * amount / amount_span)
        bar_top, bar_bottom = min(zero_y, amount_y), max(zero_y, amount_y)
        if bar_bottom - bar_top < 2:
            bar_top = max(plot_top, zero_y - 2) if amount >= 0 else zero_y
            bar_bottom = min(plot_bottom, zero_y + 2) if amount < 0 else zero_y
        bar_color = _COLORS["blue"] if index == day_count - 1 else _COLORS["blue_light"]
        draw.rounded_rectangle(
            (int(center_x - bar_width / 2), int(bar_top), int(center_x + bar_width / 2), int(bar_bottom)),
            radius=min(8, bar_width // 2),
            fill=bar_color,
        )

        # 默认周报每天都标注金额；日期范围较长时减少金额标签，避免互相遮挡。
        if day_count <= 14:
            if abs(amount) >= 10000:
                amount_label = f"{amount / 10000:.1f}万"
            else:
                amount_label = f"{amount:,.0f}"
            label_width = max(26, int(slot_width - 4))
            amount_label = _fit_text(draw, amount_label, fonts["small"], label_width)
            label_box = draw.textbbox((0, 0), amount_label, font=fonts["small"])
            label_x = int(center_x - (label_box[2] - label_box[0]) / 2)
            label_y = int(bar_top - 20) if amount >= 0 else int(bar_bottom + 2)
            label_y = max(y + 52, min(label_y, plot_bottom - 17))
            draw.text((label_x, label_y), amount_label, font=fonts["small"], fill=_COLORS["ink"])

        # 日期标签控制在约十个以内，范围较长时仍保留首尾日期。
        if index % date_label_step == 0 or index == day_count - 1:
            date_label = day_key[5:]
            date_box = draw.textbbox((0, 0), date_label, font=fonts["small"])
            draw.text(
                (int(center_x - (date_box[2] - date_box[0]) / 2), y + 218),
                date_label,
                font=fonts["small"],
                fill=_COLORS["muted"],
            )

        # 一周内保留订单数和销量，补充柱状图无法直接表达的数量信息。
        if day_count <= 14:
            detail = f"{row.get('order_count', 0)}单 · {row.get('units_sold', 0)}件"
            detail = _fit_text(draw, detail, fonts["small"], max(28, int(slot_width - 4)))
            detail_box = draw.textbbox((0, 0), detail, font=fonts["small"])
            draw.text(
                (int(center_x - (detail_box[2] - detail_box[0]) / 2), y + 246),
                detail,
                font=fonts["small"],
                fill=_COLORS["muted"],
            )
    y += daily_height + gap

    # 热销排行使用横向条形图，并在条尾保留销量数字。
    product_height = 78 + max(1, len(products)) * 50 + (extra_note_height or 0)
    draw.rounded_rectangle((margin, y, card_right, y + product_height), radius=18, fill=_COLORS["card"])
    draw.text((margin + 24, y + 18), "热销商品（按销量）", font=fonts["section"], fill=_COLORS["ink"])
    max_units = max((int(item.get("units_sold") or 0) for item in products), default=0)
    if not products:
        draw.text((margin + 24, y + 62), "统计周期内暂无有效销售商品。", font=fonts["body"], fill=_COLORS["muted"])
    for index, item in enumerate(products):
        row_y = y + 62 + index * 50
        label = _fit_text(draw, f"{item.get('sku', '—')}  {item.get('product_name', '—')}", fonts["small"], 390)
        draw.text((margin + 24, row_y), label, font=fonts["small"], fill=_COLORS["ink"])
        bar_left, bar_right = margin + 440, width - margin - 130
        draw.rounded_rectangle((bar_left, row_y + 2, bar_right, row_y + 20), radius=9, fill="#E9EEF5")
        units = int(item.get("units_sold") or 0)
        bar_width = max(3, int((bar_right - bar_left) * units / max_units)) if max_units else 3
        draw.rounded_rectangle((bar_left, row_y + 2, bar_left + bar_width, row_y + 20), radius=9, fill=_COLORS["blue"])
        draw.text((bar_right + 12, row_y), f"{units} 件", font=fonts["small"], fill=_COLORS["ink"])
    if total_day_count > len(shown_dates):
        draw.text((margin + 24, y + product_height - 24), f"日期范围较长，图片仅展示前 {len(shown_dates)} 天。", font=fonts["small"], fill=_COLORS["muted"])
    if isinstance(market_price, dict):
        y += product_height + gap
        _draw_weekly_market_price_card(
            draw,
            report,
            fonts,
            x=margin,
            y=y,
            width=inner_width,
        )

    if output_path is None:
        output_dir = PROJECT_ROOT / "data" / "generated" / "reports"
        output_dir.mkdir(parents=True, exist_ok=True)
        output_path = output_dir / f"weekly_report_{report['start_date']}_{report['end_date']}.png"
    destination = Path(output_path)
    if not destination.is_absolute():
        destination = PROJECT_ROOT / destination
    destination.parent.mkdir(parents=True, exist_ok=True)
    image.save(destination, format="PNG", optimize=True)
    return destination


def generate_inventory_alert_image(
    alerts: dict[str, Any],
    output_path: str | Path | None = None,
    *,
    items: list[dict[str, Any]] | None = None,
    notice_label: str = "当前库存扫描",
) -> Path:
    """将低库存告急与预警绘制为适合微信和邮件查看的 PNG 图片。"""
    regular_path, bold_path = _font_paths()
    fonts = {
        "title": ImageFont.truetype(str(bold_path), 34),
        "section": ImageFont.truetype(str(bold_path), 22),
        "body_bold": ImageFont.truetype(str(bold_path), 18),
        "body": ImageFont.truetype(str(regular_path), 17),
        "small": ImageFont.truetype(str(regular_path), 15),
    }
    width, margin = 1200, 48
    content_items = list(alerts.get("items") or []) if items is None else list(items)
    shown_items = content_items[:30]
    row_height = 62
    header_height = 285
    table_header_height = 66
    footer_height = 76 if len(content_items) > len(shown_items) else 48
    height = margin * 2 + header_height + table_header_height + max(1, len(shown_items)) * row_height + footer_height
    image = Image.new("RGB", (width, height), _COLORS["background"])
    draw = ImageDraw.Draw(image)

    # 标题卡突出告急和预警数量，日期使用生成时的本地时间。
    y = margin
    card_right = width - margin
    draw.rounded_rectangle((margin, y, card_right, y + header_height), radius=20, fill=_COLORS["card"])
    draw.rounded_rectangle((margin, y, margin + 10, y + header_height), radius=5, fill=_COLORS["red"])
    draw.text((margin + 30, y + 24), "库存告急与预警", font=fonts["title"], fill=_COLORS["ink"])
    local_now = datetime.now(ZoneInfo("Asia/Shanghai"))
    draw.text((margin + 32, y + 76), f"{notice_label} · {local_now:%Y-%m-%d %H:%M}", font=fonts["small"], fill=_COLORS["muted"])

    urgent_total = int(alerts.get("urgent_total") or 0)
    watch_total = int(alerts.get("watch_total") or 0)
    notice_count = len(content_items)
    metric_y = y + 116
    metric_width = 315
    metric_gap = 20
    metrics = [
        ("当前告急", f"{urgent_total} 项", _COLORS["red"], _COLORS["red_light"]),
        ("当前预警", f"{watch_total} 项", _COLORS["yellow"], _COLORS["yellow_light"]),
        ("本次列出", f"{notice_count} 项", _COLORS["blue"], _COLORS["blue_light"]),
    ]
    for index, (label, value, ink, fill) in enumerate(metrics):
        left = margin + 30 + index * (metric_width + metric_gap)
        draw.rounded_rectangle((left, metric_y, left + metric_width, metric_y + 74), radius=12, fill=fill)
        draw.text((left + 16, metric_y + 11), label, font=fonts["small"], fill=ink)
        draw.text((left + 16, metric_y + 36), value, font=fonts["body_bold"], fill=ink)

    multiplier = alerts.get("warning_multiplier", 1.5)
    forecast_days = alerts.get("forecast_horizon_days", 60)
    draw.text(
        (margin + 32, y + 218),
        f"日期按近 30 天已发货销量估算；观察未来 {forecast_days} 天，不计入在途库存。",
        font=fonts["small"], fill=_COLORS["muted"],
    )
    rule_y = y + header_height - 25
    draw.text(
        (margin + 32, rule_y),
        f"规则：可用库存 ≤ 警戒线为告急；高于警戒线且 ≤ 警戒线的 {multiplier} 倍为预警。",
        font=fonts["small"], fill=_COLORS["muted"],
    )

    # 表格每行按风险等级着色，较长的商品名称按实际像素宽度截断。
    table_y = y + header_height + 18
    draw.rounded_rectangle((margin, table_y, card_right, height - margin), radius=18, fill=_COLORS["card"])
    columns = [
        ("SKU", 145),
        ("商品", 230),
        ("仓库", 85),
        ("可用库存", 95),
        ("警戒线", 95),
        ("低于警戒线日期", 145),
        ("预计见底日期", 145),
        ("状态", 90),
    ]
    x = margin + 24
    label_y = table_y + 20
    for label, column_width in columns:
        draw.text((x, label_y), label, font=fonts["small"], fill=_COLORS["muted"])
        x += column_width

    row_start = table_y + table_header_height
    if not shown_items:
        empty_text = "当前没有处于告急或预警范围内的库存项。"
        draw.text((margin + 24, row_start + 12), empty_text, font=fonts["body"], fill=_COLORS["muted"])

    def forecast_date_label(item: dict[str, Any], field: str) -> str:
        """将预测日期转换成图片中易读的日期或暂不可估说明。"""
        # 告急项已经明确标红，不再重复显示已越过警戒线的日期。
        if field == "estimated_safety_stock_date" and item.get("severity") == "urgent":
            return "已低于警戒线"
        # 当前可用库存为零时，告急状态已经表达了缺货，无需再重复描述。
        if field == "estimated_stockout_date" and int(item.get("available") or 0) <= 0:
            return "当前已无库存"
        forecast_date = item.get(field)
        if forecast_date:
            if field == "estimated_safety_stock_date" and forecast_date == item.get("forecast_as_of_date"):
                return f"{forecast_date}（已到线）"
            return str(forecast_date)
        if field == "estimated_safety_stock_date" and int(item.get("safety_stock") or 0) <= 0:
            return "未设置警戒线"
        status = item.get("forecast_status")
        if status == "warehouse_data_incomplete":
            return "仓库销量归属不全"
        if status == "no_recent_sales":
            return "近期无有效销量"
        if status == "insufficient_data":
            return "销量样本不足"
        if field == "estimated_safety_stock_date":
            return f"{item.get('forecast_horizon_days', 60)}天内未达到"
        if int(item.get("available") or 0) <= 0:
            return "当前已无库存"
        return "暂不可估"

    for index, item in enumerate(shown_items):
        row_y = row_start + index * row_height
        urgent = item.get("severity") == "urgent"
        row_fill = _COLORS["red_light"] if urgent else _COLORS["yellow_light"]
        row_ink = _COLORS["red"] if urgent else _COLORS["yellow"]
        draw.rounded_rectangle((margin + 16, row_y, card_right - 16, row_y + 44), radius=9, fill=row_fill)
        values = [
            item.get("sku", "—"),
            item.get("name", "—"),
            item.get("warehouse_code", "—"),
            f"{item.get('available', 0)} 件",
            f"{item.get('safety_stock', 0)} 件",
            forecast_date_label(item, "estimated_safety_stock_date"),
            forecast_date_label(item, "estimated_stockout_date"),
            "告急" if urgent else "预警",
        ]
        x = margin + 24
        for value, (_label, column_width) in zip(values, columns):
            font = fonts["body_bold"] if _label == "状态" else fonts["small"]
            draw.text((x, row_y + 12), _fit_text(draw, value, font, column_width - 14), font=font, fill=row_ink)
            x += column_width

    if len(content_items) > len(shown_items):
        note = f"图片展示前 {len(shown_items)} 项；另有 {len(content_items) - len(shown_items)} 项请查看文字版明细。"
        draw.text((margin + 24, height - margin - 34), note, font=fonts["small"], fill=_COLORS["muted"])
    elif not shown_items:
        draw.text((margin + 24, height - margin - 34), "可用库存为现货减预留，在途库存不计入可用量。", font=fonts["small"], fill=_COLORS["muted"])
    else:
        draw.text((margin + 24, height - margin - 34), "可用库存 = 现货 − 预留；在途库存不计入可用量。", font=fonts["small"], fill=_COLORS["muted"])

    if output_path is None:
        output_dir = PROJECT_ROOT / "data" / "generated" / "reports"
        output_dir.mkdir(parents=True, exist_ok=True)
        output_path = output_dir / f"inventory_alert_{local_now:%Y%m%d_%H%M%S}.png"
    destination = Path(output_path)
    if not destination.is_absolute():
        destination = PROJECT_ROOT / destination
    destination.parent.mkdir(parents=True, exist_ok=True)
    image.save(destination, format="PNG", optimize=True)
    return destination


def generate_procurement_alert_image(
    evidence: dict[str, Any],
    decision: dict[str, Any],
    output_path: str | Path | None = None,
) -> Path:
    """将 Agent 推荐关注的采购报价绘制为可随内容扩展的清晰图片。"""
    regular_path, bold_path = _font_paths()
    fonts = {
        "title": ImageFont.truetype(str(bold_path), 38),
        "section": ImageFont.truetype(str(bold_path), 24),
        "body_bold": ImageFont.truetype(str(bold_path), 20),
        "body": ImageFont.truetype(str(regular_path), 19),
        "small": ImageFont.truetype(str(regular_path), 17),
    }
    width, margin = 1600, 52
    selected_skus = list(dict.fromkeys(str(sku) for sku in (decision.get("selected_skus") or [])))
    selected = set(selected_skus)
    grouped: dict[str, dict[str, Any]] = {}
    for item in evidence.get("items") or []:
        sku = str(item.get("product_sku") or "")
        if not sku or (selected and sku not in selected):
            continue
        if item.get("is_expired") or item.get("availability") == "out_of_stock":
            continue
        product = grouped.setdefault(sku, {
            "name": item.get("product_name") or sku,
            "offers": [],
        })
        product["offers"].append(item)

    # 展示每个推荐型号的全部有效报价，避免隐藏可供比较的供应商信息。
    visible_products: list[dict[str, Any]] = []
    for sku in selected_skus or grouped.keys():
        product = grouped.get(sku)
        if not product:
            continue
        offers = sorted(
            product["offers"],
            key=lambda offer: (
                offer.get("change_status") != "降价",
                float(offer.get("change_percent") or 0),
                not bool(offer.get("is_lowest_in_group")),
                float(offer.get("price_amount") or 0),
            ),
        )
        visible_products.append({"sku": sku, "name": product["name"], "offers": offers})

    offer_rows = [
        (product, offer)
        for product in visible_products
        for offer in product["offers"]
    ]
    local_now = datetime.now(ZoneInfo("Asia/Shanghai"))
    card_right = width - margin
    content_width = width - margin * 2 - 64

    # 推荐理由改由图片后的文字说明承载，图片集中展示型号和报价数据。
    selected_text = "、".join(selected_skus) if selected_skus else "暂无明确推荐型号"
    dummy_draw = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    selected_lines = _wrap_text(dummy_draw, f"推荐型号：{selected_text}", fonts["body_bold"], content_width)
    line_height = 30
    selected_y = 112
    metrics_y = selected_y + len(selected_lines) * line_height + 18
    summary_height = metrics_y + 82 + 24

    columns = [
        ("推荐型号 / 商品", 360),
        ("供应商", 230),
        ("当前报价", 175),
        ("前次报价", 175),
        ("价格变化", 180),
        ("采购条件", 300),
    ]
    row_data: list[tuple[dict[str, Any], dict[str, Any], list[list[str]], int]] = []
    for product, offer in offer_rows:
        previous_price = offer.get("previous_price_amount")
        change_status = offer.get("change_status") or "变化未注明"
        change_text = change_status
        if offer.get("change_percent") is not None:
            change_text += f" {abs(float(offer['change_percent'])):.2f}%"
        if offer.get("is_lowest_in_group"):
            change_text += " · 同口径最低"

        condition_parts: list[str] = []
        if offer.get("price_basis"):
            condition_parts.append(f"价格口径：{offer['price_basis']}")
        if offer.get("tax_included") is not None:
            condition_parts.append("含税" if offer["tax_included"] else "未含税")
        if offer.get("shipping_included") is not None:
            condition_parts.append("含运费" if offer["shipping_included"] else "未含运费")
        terms = offer.get("comparison_terms") or {}
        currency = str(offer.get("currency") or "CNY")
        for key, label in (("shipping_amount", "运费"), ("tax_amount", "税费"), ("other_fees", "其他费用")):
            if terms.get(key) is not None:
                condition_parts.append(f"{label} {_money(terms[key], currency)}")
        if offer.get("minimum_order_quantity") is not None:
            condition_parts.append(f"起订量 {offer['minimum_order_quantity']} 件")
        if offer.get("lead_time_days") is not None:
            condition_parts.append(f"交期 {offer['lead_time_days']} 天")
        if offer.get("available_quantity") is not None:
            condition_parts.append(f"可供 {offer['available_quantity']} 件")
        if offer.get("quote_valid_until"):
            condition_parts.append(f"有效期至 {offer['quote_valid_until']}")

        values = [
            f"{product['sku']}  {product['name']}",
            str(offer.get("supplier_name") or "供应商未注明"),
            _money(offer.get("price_amount"), currency),
            _money(previous_price, currency) if previous_price is not None else "暂无可比历史",
            change_text,
            "；".join(condition_parts) or "采购条件未注明",
        ]
        wrapped = [
            _wrap_text(dummy_draw, value, fonts["small"], column_width - 20)
            for (_, column_width), value in zip(columns, values)
        ]
        row_height = max(76, max(len(lines) for lines in wrapped) * 25 + 22)
        row_data.append((product, offer, wrapped, row_height))

    detail_height = 110 + sum(row[3] for row in row_data) + (24 if not row_data else 18)
    height = margin * 2 + summary_height + 20 + detail_height
    image = Image.new("RGB", (width, height), _COLORS["background"])
    draw = ImageDraw.Draw(image)

    # 顶部显著列出推荐型号，图片主体留给报价比较数据。
    y = margin
    draw.rounded_rectangle((margin, y, card_right, y + summary_height), radius=20, fill=_COLORS["card"])
    draw.rounded_rectangle((margin, y, margin + 10, y + summary_height), radius=5, fill=_COLORS["blue"])
    draw.text((margin + 30, y + 22), "采购报价提醒", font=fonts["title"], fill=_COLORS["ink"])
    draw.text(
        (margin + 32, y + 76),
        f"{evidence.get('as_of_date') or local_now.date().isoformat()} · 生成于 {local_now:%Y-%m-%d %H:%M}",
        font=fonts["small"], fill=_COLORS["muted"],
    )
    for index, line in enumerate(selected_lines):
        draw.text((margin + 32, y + selected_y + index * line_height), line, font=fonts["body_bold"], fill=_COLORS["blue"])

    drop_count = sum(offer.get("change_status") == "降价" for _, offer, _, _ in row_data)
    lowest_count = sum(bool(offer.get("is_lowest_in_group")) for _, offer in offer_rows)
    metrics = [
        ("建议关注型号", f"{len(visible_products)} 款", _COLORS["blue"], _COLORS["blue_light"]),
        ("有效报价", f"{len(offer_rows)} 条", _COLORS["green"], _COLORS["green_light"]),
        ("降价 / 同口径低价", f"{drop_count} / {lowest_count} 条", _COLORS["yellow"], _COLORS["yellow_light"]),
    ]
    metric_y, metric_gap = y + metrics_y, 16
    metric_width = (width - margin * 2 - 64 - metric_gap * 2) // 3
    for index, (label, value, ink, fill) in enumerate(metrics):
        left = margin + 32 + index * (metric_width + metric_gap)
        draw.rounded_rectangle((left, metric_y, left + metric_width, metric_y + 72), radius=12, fill=fill)
        draw.text((left + 14, metric_y + 9), label, font=fonts["small"], fill=ink)
        draw.text((left + 14, metric_y + 36), value, font=fonts["body_bold"], fill=ink)
    # 报价明细按文本长度动态换行，完整展示选中型号的有效报价和采购条件。
    y += summary_height + 20
    draw.rounded_rectangle((margin, y, card_right, height - margin), radius=18, fill=_COLORS["card"])
    draw.text((margin + 24, y + 20), "推荐型号报价明细", font=fonts["section"], fill=_COLORS["ink"])
    table_x = margin + 24
    table_y = y + 70
    for label, column_width in columns:
        draw.text((table_x, table_y), label, font=fonts["small"], fill=_COLORS["muted"])
        table_x += column_width
    row_y = table_y + 42
    if not offer_rows:
        draw.text((margin + 24, row_y + 10), "当前决策没有可展示的有效报价。", font=fonts["body"], fill=_COLORS["muted"])

    for product, offer, wrapped, row_height in row_data:
        is_drop = offer.get("change_status") == "降价"
        is_lowest = bool(offer.get("is_lowest_in_group"))
        tint = _COLORS["green_light"] if is_drop else _COLORS["blue_light"] if is_lowest else _COLORS["card"]
        draw.rounded_rectangle((margin + 14, row_y, card_right - 14, row_y + row_height - 5), radius=9, fill=tint)
        table_x = margin + 24
        for index, ((_, column_width), lines) in enumerate(zip(columns, wrapped)):
            if index == 4:
                fill = _COLORS["green"] if is_drop else _COLORS["red"] if offer.get("change_status") == "涨价" else _COLORS["blue"] if is_lowest else _COLORS["ink"]
            else:
                fill = _COLORS["ink"]
            font = fonts["body_bold"] if index in {2, 3, 4} else fonts["small"]
            for line_index, line in enumerate(lines):
                draw.text((table_x, row_y + 14 + line_index * 25), line, font=font, fill=fill)
            table_x += column_width
        row_y += row_height

    if output_path is None:
        output_dir = PROJECT_ROOT / "data" / "generated" / "reports"
        output_dir.mkdir(parents=True, exist_ok=True)
        output_path = output_dir / f"procurement_alert_{local_now:%Y%m%d_%H%M%S}.png"
    destination = Path(output_path)
    if not destination.is_absolute():
        destination = PROJECT_ROOT / destination
    destination.parent.mkdir(parents=True, exist_ok=True)
    image.save(destination, format="PNG", optimize=True)
    return destination
