"""统一构造对话推广邮件和定时优惠邮件的固定正文。"""

from __future__ import annotations

from typing import Any

from app.agent.email_config import promotion_contact_settings


def build_promotion_email(
    items: list[dict[str, Any]],
    recent_period: dict[str, Any] | None = None,
    previous_period: dict[str, Any] | None = None,
) -> tuple[str, str, list[dict[str, str]]]:
    """按统一模板列出自有商品的近期和前期实际成交单价。"""
    if not items:
        raise ValueError("没有可用于推广的降价商品")

    contact = promotion_contact_settings()
    recent = recent_period or {}
    previous = previous_period or {}

    def format_period(period: dict[str, Any]) -> str:
        start = str(period.get("start_date") or "").strip()
        end = str(period.get("end_date") or "").strip()
        if start and end:
            return start if start == end else f"{start} 至 {end}"
        return start or end

    recent_range = format_period(recent)
    previous_range = format_period(previous)
    lines = [
        "您好！",
        "",
        "以下自有商品近期实际成交单价有所下调，供您采购参考：",
        "",
    ]
    for index, item in enumerate(items, start=1):
        try:
            current_price = f"{float(item['current_unit_price']):,.2f}"
            previous_price = f"{float(item['previous_unit_price']):,.2f}"
            decrease = abs(float(item["change_percent"]))
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError(f"商品 {item.get('sku')} 的价格数据不完整，无法生成推广内容") from error

        currency = str(item.get("currency") or "CNY")
        symbol = "¥" if currency == "CNY" else f"{currency} "
        name = str(item.get("product_name") or item.get("sku") or "商品")
        sku = str(item.get("sku") or "")
        lines.append(f"{index}. {name}（{sku}）")
        lines.append(
            f"   近 7 天实际成交单价均值：{symbol}{current_price}/件"
            + (f"（{recent_range}）" if recent_range else "")
        )
        lines.append(
            f"   前 7 天实际成交单价均值：{symbol}{previous_price}/件"
            + (f"（{previous_range}）" if previous_range else "")
            + f"；下降 {decrease:.2f}%"
        )
        lines.append("")

    lines.append("以上价格为对应统计区间内的实际成交单价均值，仅供参考；具体供货价格和库存以采购确认时为准。")
    if contact["phone"]:
        lines.append(f"如需采购或询价，请联系：{contact['phone']}。")
    else:
        lines.append("如需采购或询价，欢迎直接回复此邮件。")

    links: list[dict[str, str]] = []
    website = contact["website"]
    if website:
        if not website.startswith(("https://", "http://")):
            raise ValueError("推广邮件官网地址必须使用 http 或 https")
        link_name = "官方采购网站（演示）" if ".example" in website else "官方网站"
        lines.append(f"官方网站：{website}")
        links.append({"name": link_name, "url": website})

    lines.extend(["", "如不希望继续接收优惠邮件，请回复告知，我们会更新订阅状态。"])
    subject = f"自有商品价格更新：{len(items)} 款商品近期成交单价下调"
    return subject, "\n".join(lines), links
