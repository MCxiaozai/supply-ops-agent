"""定时任务服务：负责排程、调用业务任务并保存执行留痕。"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import sqlite3
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from app.integrations.wechat_bot import send_subscribed_image, send_subscribed_markdown
from app.integrations.wechat_formatting import format_wechat_answer
from app.integrations.rpa_mail.mcp_client import call_email_tool
from app.services.reporting import (
    build_daily_report,
    build_weekly_report,
    add_forecast_dates_to_inventory_alerts,
    get_inventory_alerts,
    render_daily_report_markdown,
    render_weekly_report_markdown,
)
from app.services import agent_decisions
from app.services.agent_decisions import record_decision
from app.services.promotion_email import build_promotion_email
from app.services.report_images import (
    generate_daily_report_image,
    generate_inventory_alert_image,
    generate_procurement_alert_image,
    generate_weekly_report_image,
)
from app.services.potential_contacts import count_promotion_subscribers, list_promotion_subscribers
from app.services.sales import get_promotion_price_candidates
from app.services.price_history import scan_supplier_quote_changes
from app.storage.database import connection_scope
from app.integrations.rpa_mail.service import ATTACHMENTS_ROOT
from app.services.user_management import list_notification_recipients

logger = logging.getLogger("supply.scheduler")
LOCAL_ZONE = ZoneInfo("Asia/Shanghai")

JOB_TITLES = {
    "daily_report": "日报生成",
    "weekly_report": "周报生成",
    "inventory_alert_scan": "库存预警扫描",
    "promotion_scan": "优惠候选扫描",
    "procurement_quote_scan": "采购报价扫描",
}

_scheduler: AsyncIOScheduler | None = None
_running_jobs: set[str] = set()


def _scheduler_instance() -> AsyncIOScheduler:
    """按上海时区延迟创建单进程调度器。"""
    global _scheduler
    if _scheduler is None:
        _scheduler = AsyncIOScheduler(timezone=LOCAL_ZONE)
    return _scheduler


def _read_jobs(connection: sqlite3.Connection) -> list[dict[str, Any]]:
    """读取全部固定任务及其持久化配置。"""
    rows = connection.execute(
        "SELECT job_name, enabled, schedule_type, time_of_day, weekday, interval_minutes, interval_days, updated_at "
        "FROM scheduled_jobs ORDER BY job_name"
    ).fetchall()
    return [dict(row) for row in rows]


def reload_jobs() -> dict[str, Any]:
    """根据数据库中的配置移除并重建 APScheduler 任务。"""
    scheduler = _scheduler_instance()
    if not scheduler.running:
        return {"running": False, "jobs": []}

    for job_name in JOB_TITLES:
        if scheduler.get_job(job_name):
            scheduler.remove_job(job_name)

    with connection_scope() as connection:
        configured_jobs = _read_jobs(connection)

    active_jobs = []
    for job in configured_jobs:
        if not job["enabled"]:
            continue
        if job["schedule_type"] == "daily":
            hour, minute = (int(part) for part in job["time_of_day"].split(":"))
            trigger = CronTrigger(hour=hour, minute=minute, timezone=LOCAL_ZONE)
            schedule_label = f"每天 {job['time_of_day']}"
        elif job["schedule_type"] == "weekly":
            hour, minute = (int(part) for part in job["time_of_day"].split(":"))
            trigger = CronTrigger(
                day_of_week=int(job["weekday"]) - 1,
                hour=hour,
                minute=minute,
                timezone=LOCAL_ZONE,
            )
            weekdays = ("一", "二", "三", "四", "五", "六", "日")
            schedule_label = f"每周{weekdays[int(job['weekday']) - 1]} {job['time_of_day']}"
        elif job["schedule_type"] == "interval_days":
            interval = int(job["interval_days"])
            trigger = IntervalTrigger(days=interval, timezone=LOCAL_ZONE)
            schedule_label = f"每 {interval} 天"
        else:
            interval = int(job["interval_minutes"])
            trigger = IntervalTrigger(minutes=interval, timezone=LOCAL_ZONE)
            schedule_label = f"每 {interval} 分钟"

        scheduler.add_job(
            run_job,
            trigger=trigger,
            id=job["job_name"],
            name=JOB_TITLES[job["job_name"]],
            args=[job["job_name"], "schedule", None],
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=3600,
        )
        active_jobs.append({"job_name": job["job_name"], "schedule": schedule_label})
    return {"running": True, "jobs": active_jobs}


def start() -> dict[str, Any]:
    """启动调度器，并按数据库中的启用状态恢复任务。"""
    scheduler = _scheduler_instance()
    if not scheduler.running:
        scheduler.start()
    return reload_jobs()


def shutdown() -> None:
    """在应用关闭时停止调度器，不等待正在运行的任务。"""
    global _scheduler
    if _scheduler is not None and _scheduler.running:
        _scheduler.shutdown(wait=False)
    _scheduler = None


def _execute_job(job_name: str) -> tuple[str, dict[str, Any]]:
    """运行单个业务任务，返回简短状态和可查看的结果。"""
    if job_name == "daily_report":
        report_date = datetime.now(LOCAL_ZONE).date() - timedelta(days=1)
        report = build_daily_report(report_date)
        markdown = render_daily_report_markdown(report)
        return (
            f"{report_date.isoformat()} 日报已生成，净销售额 ¥{report['sales']['totals']['net_sales']}。",
            {"title": f"供货业务日报（{report_date.isoformat()}）", "markdown": markdown, "report": report},
        )
    if job_name == "weekly_report":
        report = build_weekly_report(include_market_price=True)
        markdown = render_weekly_report_markdown(report)
        totals = report["sales"]["totals"]
        return (
            f"周报已生成，净销售额 ¥{totals['net_sales']}，有效订单 {totals['order_count']} 笔。",
            {
                "title": f"供货业务周报（{report['start_date']} 至 {report['end_date']}）",
                "markdown": markdown,
                "report": report,
            },
        )
    if job_name == "inventory_alert_scan":
        alerts = add_forecast_dates_to_inventory_alerts(get_inventory_alerts())
        return (
            f"扫描完成：告急 {alerts['urgent_total']} 项，预警 {alerts['watch_total']} 项。",
            alerts,
        )
    if job_name == "promotion_scan":
        candidates = get_promotion_price_candidates(limit=50)
        subscriber_count = count_promotion_subscribers()
        items = candidates.get("items") or []
        result = {
            "as_of_date": candidates["as_of_date"],
            "recent_period": candidates["recent_period"],
            "previous_period": candidates["previous_period"],
            "pricing_basis": candidates["pricing_basis"],
            "candidate_count": len(items),
            "subscriber_count": subscriber_count,
            "items": items,
            "sent": False,
        }
        return (
            f"优惠扫描完成：发现 {len(items)} 款近 7 天实际成交均价下降的自有商品，"
            f"当前有 {subscriber_count} 位可接收推广的订阅联系人；本次仅扫描并留存结果，未发送邮件。",
            result,
        )
    if job_name == "procurement_quote_scan":
        scan = scan_supplier_quote_changes(limit=500)
        scan["subscriber_counts"] = {
            channel: len(list_notification_recipients(channel, "procurement_alert"))
            for channel in ("wechat_bot", "email")
        }
        return (
            f"采购报价扫描完成：读取 {scan['quote_count']} 条最新供应商报价，"
            f"其中 {scan['price_drop_count']} 条有效报价较同供应商上一条可比报价下降，"
            f"{scan['lowest_quote_count']} 条为同口径最低价；后续由 Agent 评估是否提醒采购人员。",
            scan,
        )
    raise ValueError("未知定时任务")


def _write_run_start(job_name: str, source: str, user_id: str | None) -> int:
    """创建运行记录并返回记录编号。"""
    with connection_scope() as connection:
        cursor = connection.execute(
            "INSERT INTO scheduled_job_runs (job_name, trigger_source, triggered_by, started_at) "
            "VALUES (?, ?, ?, ?)",
            (job_name, source, user_id, datetime.now(LOCAL_ZONE).isoformat(timespec="seconds")),
        )
        return int(cursor.lastrowid)


def _write_run_end(
    run_id: int,
    status: str,
    summary: str,
    result: dict[str, Any] | None = None,
    error_text: str | None = None,
) -> None:
    """保存结束时间、状态、结果数据和错误原因。"""
    with connection_scope() as connection:
        connection.execute(
            "UPDATE scheduled_job_runs SET finished_at = ?, status = ?, summary = ?, "
            "result_json = ?, error_text = ? WHERE id = ?",
            (
                datetime.now(LOCAL_ZONE).isoformat(timespec="seconds"),
                status,
                summary[:500],
                json.dumps(result or {}, ensure_ascii=False, default=str),
                error_text[:2000] if error_text else None,
                run_id,
            ),
        )


def _previous_low_stock_items(before_run_id: int) -> list[dict[str, Any]]:
    """读取本次扫描前最近一次成功记录，用于抑制未变化预警的重复推送。"""
    with connection_scope() as connection:
        row = connection.execute(
            "SELECT result_json FROM scheduled_job_runs "
            "WHERE job_name = 'inventory_alert_scan' AND status = 'success' AND id < ? "
            "ORDER BY id DESC LIMIT 1",
            (before_run_id,),
        ).fetchone()
    if row is None:
        return []
    try:
        result = json.loads(row["result_json"] or "{}")
    except (TypeError, ValueError):
        return []
    if not isinstance(result, dict) or not result.get("low_stock_alert_delivered"):
        # 旧记录或未成功送达的运行不作为已通知状态，后续扫描继续尝试。
        return []
    items = result.get("items", []) if isinstance(result, dict) else []
    return items if isinstance(items, list) else []


def _new_or_worsened_low_stock_items(
    current_items: list[dict[str, Any]], previous_items: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """筛出新进入低库存或库存进一步下降的商品仓位。"""
    previous_by_key = {
        (item.get("sku"), item.get("warehouse_code")): item
        for item in previous_items
        if isinstance(item, dict)
    }
    changed: list[dict[str, Any]] = []
    for item in current_items:
        key = (item.get("sku"), item.get("warehouse_code"))
        previous = previous_by_key.get(key)
        if previous is None:
            changed.append(item)
            continue
        available_fell = int(item.get("available") or 0) < int(previous.get("available") or 0)
        threshold_rose = int(item.get("safety_stock") or 0) > int(previous.get("safety_stock") or 0)
        severity_rank = {"watch": 0, "urgent": 1}
        severity_worsened = severity_rank.get(item.get("severity"), 0) > severity_rank.get(
            previous.get("severity"), 0
        )
        if available_fell or threshold_rose or severity_worsened:
            changed.append(item)
    return changed


def _render_low_stock_notification(
    items: list[dict[str, Any]], current_items: list[dict[str, Any]]
) -> str:
    """构造适合企业微信推送的库存告急和预警提醒。"""
    urgent_total = sum(item.get("severity") == "urgent" for item in current_items)
    watch_total = sum(item.get("severity") == "watch" for item in current_items)
    lines = [
        "# 库存告急与预警",
        "",
        f"本次新增或加重 {len(items)} 个仓位；当前告急 {urgent_total} 项、预警 {watch_total} 项。",
        "规则：可用库存 ≤ 警戒线为告急；高于警戒线且 ≤ 警戒线的 1.5 倍为预警。",
        "",
        "| 级别 | SKU | 商品 | 仓库 | 可用库存 | 警戒线 | 预计低于警戒线 | 预计见底 |",
        "| --- | --- | --- | --- | ---: | ---: | --- | --- |",
    ]

    def forecast_label(item: dict[str, Any], field: str) -> str:
        """将预测日期转换成推送文字中的简短说明。"""
        # 告急状态已表明库存越线，不重复列出当天的越线日期。
        if field == "estimated_safety_stock_date" and item.get("severity") == "urgent":
            return "已低于警戒线"
        # 无可用库存时，告急等级已说明现状，不再重复写见底日期。
        if field == "estimated_stockout_date" and int(item.get("available") or 0) <= 0:
            return "当前已无库存"
        value = item.get(field)
        if value:
            if field == "estimated_safety_stock_date" and value == item.get("forecast_as_of_date"):
                return f"{value}（已到线）"
            return str(value)
        status = item.get("forecast_status")
        if status == "warehouse_data_incomplete":
            return "仓库销量归属不全"
        if status == "no_recent_sales":
            return "近期无有效销量"
        if status == "insufficient_data":
            return "销量样本不足"
        if field == "estimated_safety_stock_date":
            return f"{item.get('forecast_horizon_days', 60)}天内未达到"
        return "当前已无库存" if int(item.get("available") or 0) <= 0 else "暂不可估"

    lines.extend(
        f"| {'告急' if item.get('severity') == 'urgent' else '预警'} | "
        f"{item.get('sku', '—')} | {item.get('name', '—')} | "
        f"{item.get('warehouse_code', '—')} | {item.get('available', 0)} | "
        f"{item.get('safety_stock', 0)} | "
        f"{forecast_label(item, 'estimated_safety_stock_date')} | "
        f"{forecast_label(item, 'estimated_stockout_date')} |"
        for item in items
    )
    return "\n".join(lines)


def _markdown_to_email_text(markdown: str) -> str:
    """将报表 Markdown 转成邮件正文可读的纯文本。"""
    output: list[str] = []
    table_headers: list[str] = []
    in_table = False
    for raw_line in markdown.splitlines():
        line = raw_line.strip()
        if not line:
            if output and output[-1] != "":
                output.append("")
            in_table = False
            table_headers = []
            continue
        if line.startswith("|") and line.endswith("|"):
            cells = [cell.strip() for cell in line.strip("|").split("|")]
            if cells and all(re.fullmatch(r":?-{2,}:?", cell.replace(" ", "")) for cell in cells):
                in_table = True
                continue
            if not in_table:
                table_headers = cells
                in_table = True
                continue
            output.append("；".join(
                f"{header}：{value}"
                for header, value in zip(table_headers, cells)
                if header and value
            ))
            continue
        in_table = False
        table_headers = []
        if line.startswith("#"):
            output.append(f"\n【{line.lstrip('#').strip()}】")
        elif line.startswith(("- ", "* ")):
            output.append(f"• {line[2:]}")
        elif re.fullmatch(r"[-*_]{3,}", line):
            continue
        else:
            output.append(line.replace("**", "").replace("__", ""))
    return "\n".join(output).strip()


async def _generate_agent_explanation(report_title: str, report_markdown: str) -> tuple[str, str | None]:
    """用 Agent 当前模型基于已生成报表撰写简短解读，不调用查询工具。"""
    api_key = os.getenv("AGENT_LLM_API_KEY", "").strip()
    model = os.getenv("AGENT_MODEL", "").strip()
    base_url = os.getenv("AGENT_LLM_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    if not api_key or not model:
        return "", "尚未配置 Agent 模型"

    system_prompt = (
        "你是供货业务 Agent，负责为系统定时推送的经营报表撰写主动解读。"
        "只能依据用户消息中的这份已生成报表，不得调用或假设其他数据，不得编造缺失数字。"
        "用简体中文写 2 至 4 条简短要点，优先指出显著变化、经营风险和可执行建议；"
        "没有数据支撑的趋势不要推断。所有预测必须称为估算，并沿用报表中的基准日期和口径；"
        "不要重复整张表，不要输出 chart 代码块或宽表，不要输出问候语。"
    )
    user_prompt = (
        f"请解读以下定时推送报表《{report_title}》。列出 2 至 4 条单独成行的解读要点，不要重复标题；"
        "若没有足够信息给出分析，直接说明数据不足。\n\n"
        f"<report>\n{report_markdown[:30000]}\n</report>"
    )
    try:
        async with httpx.AsyncClient(timeout=45.0) as client:
            response = await client.post(
                f"{base_url}/chat/completions",
                headers={"Authorization": f"Bearer {api_key}"},
                json={
                    "model": model,
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                    "temperature": 0.2,
                    "max_tokens": 600,
                },
            )
        if response.is_error:
            return "", f"模型服务返回 {response.status_code}：{response.text[:300]}"
        choices = response.json().get("choices") or []
        explanation = str((choices[0].get("message") or {}).get("content") or "").strip() if choices else ""
        if not explanation:
            return "", "Agent 未生成解读内容"
        return explanation[:4000], None
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as error:
        logger.exception("定时报表的 Agent 解读生成失败：%s", report_title)
        return "", str(error)[:500]


async def _analyze_promotion_candidates(scan: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    """让 Agent 评估本地成交价下降的促销候选；这里只分析，不生成或发送邮件。"""
    api_key = os.getenv("AGENT_LLM_API_KEY", "").strip()
    model = os.getenv("AGENT_MODEL", "").strip()
    base_url = os.getenv("AGENT_LLM_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    if not api_key or not model:
        return None, "尚未配置 Agent 模型"

    candidates = [
        {
            "sku": str(item.get("sku") or ""),
            "product_name": item.get("product_name"),
            "currency": item.get("currency") or "CNY",
            "recent_7_day_average_unit_price": item.get("current_unit_price"),
            "previous_7_day_average_unit_price": item.get("previous_unit_price"),
            "change_percent": item.get("change_percent"),
        }
        for item in scan.get("items", [])
        if item.get("sku")
    ]
    if not candidates:
        return {
            "verdict": "skip",
            "confidence": 1.0,
            "headline": "没有本地成交价下降商品",
            "reason": "扫描区间内没有商品满足近 7 天折后实际成交单价低于前 7 天的条件。",
            "selected_skus": [],
            "decided_by": "system",
        }, None

    # 促销候选已按降幅从高到低排序，仅把最值得关注的前 20 个交给模型分析。
    candidate_limit = 20
    evidence = {
        "as_of_date": scan.get("as_of_date"),
        "recent_period": scan.get("recent_period"),
        "previous_period": scan.get("previous_period"),
        "pricing_basis": scan.get("pricing_basis"),
        "subscriber_count": scan.get("subscriber_count", 0),
        "candidate_count": len(candidates),
        "candidates": candidates[:candidate_limit],
        "truncated": len(candidates) > candidate_limit,
    }
    allowed_skus = {item["sku"] for item in evidence["candidates"]}
    system_prompt = (
        "你是供货业务 Agent，负责评估本地销售中已经确认降价的自有商品是否值得推广。"
        "输入商品已由系统按本地订单折后实际成交单价筛选：近 7 天均价低于此前 7 天；"
        "这不是商城挂牌价或竞品比价。只能引用输入中的商品、价格和变化幅度，不得编造销量、库存、"
        "利润、客户偏好或降价原因；不要输出竞品或供应商信息。"
        "按降幅是否有实际推广意义、比较区间和可联系订阅人数谨慎判断；没有明显推广价值选 skip，"
        "证据不足或暂不适合推广选 hold，值得进入后续人工审核的候选才选 push。"
        "selected_skus 只能选自输入候选，最多 5 个；只分析提供的候选，不要复述候选数量或数据处理过程。"
        "这里只做决策，不生成邮件、不发送信息。"
        "只输出一个合法 JSON 对象，字段为 verdict(push/hold/skip)、confidence(0到1)、"
        "headline(简短中文)、reason(简体中文，说明具体降幅和限制)、selected_skus(字符串数组)。"
    )
    user_prompt = (
        f"请分析 {evidence['as_of_date']} 的促销候选，判断哪些商品值得进入后续人工审核。"
        "本次不生成推销文案，也不发送信息。只根据给出的候选和订阅人数作判断。\n"
        f"证据数据：\n{json.dumps(evidence, ensure_ascii=False, separators=(',', ':'))}"
    )
    try:
        async with httpx.AsyncClient(timeout=90.0) as client:
            response = await client.post(
                f"{base_url}/chat/completions",
                headers={"Authorization": f"Bearer {api_key}"},
                json={
                    "model": model,
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                    "temperature": 0.1,
                    "max_tokens": 800,
                },
            )
        if response.is_error:
            return None, f"模型服务返回 {response.status_code}：{response.text[:300]}"
        choices = response.json().get("choices") or []
        content = str((choices[0].get("message") or {}).get("content") or "").strip() if choices else ""
        content = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", content, flags=re.IGNORECASE)
        decision = json.loads(content)
        if not isinstance(decision, dict):
            return None, "Agent 返回的促销分析不是 JSON 对象"
    except httpx.TimeoutException as error:
        logger.exception("促销候选 Agent 分析超时")
        return None, "模型服务分析超时（90 秒），请稍后重试"
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as error:
        logger.exception("促销候选 Agent 分析失败")
        return None, (str(error).strip() or type(error).__name__)[:500]

    verdict = str(decision.get("verdict") or "").strip().lower()
    if verdict not in {"push", "hold", "skip"}:
        verdict = "hold"
    try:
        confidence = max(0.0, min(1.0, float(decision.get("confidence"))))
    except (TypeError, ValueError):
        confidence = 0.0
    raw_skus = decision.get("selected_skus")
    selected_skus = list(dict.fromkeys(
        str(sku) for sku in raw_skus if str(sku) in allowed_skus
    ))[:5] if isinstance(raw_skus, list) else []
    reason = str(decision.get("reason") or "Agent 未提供分析依据。").strip()[:1500]
    if verdict == "push" and not selected_skus:
        verdict = "hold"
        reason = f"{reason}（没有选出有效商品，调整为暂缓）"
    if verdict == "push" and not evidence["subscriber_count"]:
        verdict = "hold"
        reason = f"{reason}（当前没有可联系的推广订阅人，调整为暂缓）"
    if verdict == "push" and confidence < 0.55:
        verdict = "hold"
        reason = f"{reason}（置信度不足，调整为暂缓）"
    return {
        "verdict": verdict,
        "confidence": confidence,
        "headline": str(decision.get("headline") or "促销候选分析")[:120],
        "reason": reason,
        "selected_skus": selected_skus,
        "decided_by": "agent",
    }, None


async def _analyze_procurement_quotes(scan: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    """让 Agent 判断本次采购报价是否值得通知采购人员；这里只分析，不发送。"""
    api_key = os.getenv("AGENT_LLM_API_KEY", "").strip()
    model = os.getenv("AGENT_MODEL", "").strip()
    base_url = os.getenv("AGENT_LLM_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    if not api_key or not model:
        return None, "尚未配置 Agent 模型"

    active_items = [
        item for item in scan.get("items", [])
        if not item.get("is_expired") and item.get("availability") != "out_of_stock"
    ]
    products: dict[str, dict[str, Any]] = {}
    for item in active_items:
        sku = str(item.get("product_sku") or "")
        if not sku:
            continue
        product = products.setdefault(sku, {
            "sku": sku,
            "name": item.get("product_name"),
            "offers": [],
        })
        product["offers"].append({
            "supplier": item.get("supplier_name"),
            "price": item.get("price_amount"),
            "currency": item.get("currency"),
            "previous_price": item.get("previous_price_amount"),
            "change_status": item.get("change_status"),
            "change_percent": item.get("change_percent"),
            "is_lowest_comparable": bool(item.get("is_lowest_in_group")),
            "price_basis": item.get("price_basis"),
            "tax_included": item.get("tax_included"),
            "shipping_included": item.get("shipping_included"),
            "minimum_order_quantity": item.get("minimum_order_quantity"),
            "lead_time_days": item.get("lead_time_days"),
            "available_quantity": item.get("available_quantity"),
            "quote_valid_until": item.get("quote_valid_until"),
        })

    total_quote_count = sum(len(product["offers"]) for product in products.values())
    # 优先把有明确降价或同口径低价的型号交给模型，避免无关型号挤占上下文。
    evidence_products = sorted(
        products.values(),
        key=lambda product: (
            not any(offer["change_status"] == "降价" for offer in product["offers"]),
            min((float(offer["change_percent"]) for offer in product["offers"]
                 if offer["change_status"] == "降价" and offer["change_percent"] is not None), default=0.0),
            not any(offer["is_lowest_comparable"] for offer in product["offers"]),
            product["sku"],
        ),
    )[:20]
    included_quote_count = 0
    for product in evidence_products:
        # 每个型号最多保留三条代表性报价，并优先保留降价、同口径最低价。
        product["offers"] = sorted(
            product["offers"],
            key=lambda offer: (
                offer["change_status"] != "降价",
                float(offer["change_percent"] or 0),
                not offer["is_lowest_comparable"],
                float(offer["price"] or 0),
            ),
        )[:3]
        included_quote_count += len(product["offers"])

    if not evidence_products:
        return {
            "verdict": "skip",
            "confidence": 1.0,
            "headline": "暂无有效采购报价",
            "reason": "当前没有未过期且可供货的供应商报价，无法形成采购价格建议。",
            "selected_skus": [],
            "decided_by": "system",
        }, None

    allowed_skus = {product["sku"] for product in evidence_products}
    evidence = {
        "as_of_date": scan.get("as_of_date"),
        "product_count": len(products),
        "total_quote_count": total_quote_count,
        "quote_count": scan.get("quote_count", 0),
        "price_drop_count": scan.get("price_drop_count", 0),
        "lowest_quote_count": scan.get("lowest_quote_count", 0),
        "comparison_basis": scan.get("comparison_basis"),
        "subscriber_counts": scan.get("subscriber_counts", {}),
        "products": evidence_products,
        "included_quote_count": included_quote_count,
        "truncated_products": len(products) > len(evidence_products),
        "truncated_product_count": max(0, len(products) - len(evidence_products)),
        "truncated_quotes": total_quote_count > included_quote_count,
        "truncated_quote_count": max(0, total_quote_count - included_quote_count),
    }
    system_prompt = (
        "你是供货业务 Agent，负责分析系统扫描到的供应商采购报价，判断是否值得提醒内部采购人员。"
        "只能使用提供的扫描数据，不得编造商品、供应商、价格、报价变化或节省金额。"
        "只有报价有效且比较口径一致时才能比较；区分历史价格下降与不同供应商之间的报价差异。"
        "若没有已订阅且有采购报价读取权限的内部收件人，不得建议推送。"
        "无需为了推送而推送：没有明确采购价值时选 skip；有迹象但数据不足或报价口径不一致时选 hold；"
        "存在清楚、可行动的降价或同口径采购优势时才选 push。"
        "selected_skus 只能选自证据中的 SKU，最多 5 个。"
        "headline 和 reason 只写对采购判断有帮助的变化、优势和行动建议；不要输出‘限制’段、"
        "模型输入条数、截断数量、代表性样本数量等处理过程说明。"
        "只输出一个合法 JSON 对象，字段为 verdict(push/hold/skip)、confidence(0到1)、"
        "headline(简短中文)、reason(简体中文，说明依据和建议)、selected_skus(字符串数组)。"
    )
    user_prompt = (
        f"请分析 {evidence['as_of_date']} 的采购报价扫描，判断是否值得通知内部采购人员。"
        "你只负责作出结构化判断；系统随后会根据当前策略自动发送，或交由管理员审核。"
        "内部考虑商品与报价覆盖范围，但不要向收件人复述模型输入条数、报价截断或样本限制。\n"
        f"证据数据：\n{json.dumps(evidence, ensure_ascii=False, separators=(',', ':'))}"
    )
    try:
        async with httpx.AsyncClient(timeout=90.0) as client:
            response = await client.post(
                f"{base_url}/chat/completions",
                headers={"Authorization": f"Bearer {api_key}"},
                json={
                    "model": model,
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                    "temperature": 0.1,
                    "max_tokens": 800,
                },
            )
        if response.is_error:
            return None, f"模型服务返回 {response.status_code}：{response.text[:300]}"
        choices = response.json().get("choices") or []
        content = str((choices[0].get("message") or {}).get("content") or "").strip() if choices else ""
        content = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", content, flags=re.IGNORECASE)
        decision = json.loads(content)
        if not isinstance(decision, dict):
            return None, "Agent 返回的采购分析不是 JSON 对象"
    except httpx.TimeoutException as error:
        logger.exception("采购报价 Agent 分析超时")
        return None, "模型服务分析超时（90 秒），请稍后重试"
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as error:
        logger.exception("采购报价 Agent 分析失败")
        return None, (str(error).strip() or type(error).__name__)[:500]

    verdict = str(decision.get("verdict") or "").strip().lower()
    if verdict not in {"push", "hold", "skip"}:
        verdict = "hold"
    try:
        confidence = max(0.0, min(1.0, float(decision.get("confidence"))))
    except (TypeError, ValueError):
        confidence = 0.0
    raw_skus = decision.get("selected_skus")
    selected_skus = list(dict.fromkeys(
        str(sku) for sku in raw_skus if str(sku) in allowed_skus
    ))[:5] if isinstance(raw_skus, list) else []
    reason = str(decision.get("reason") or "Agent 未提供分析依据。").strip()[:1500]
    # 清除模型可能重复描述的输入截断与样本限制，只保留采购判断本身。
    reason_parts = re.split(r"(?<=[；。])", reason)
    reason = "".join(
        part for part in reason_parts
        if not any(marker in part for marker in ("证据展示", "报价被截断", "代表性报价", "限制：", "限制:"))
    ).strip("；。 ，") or "Agent 已完成采购报价判断。"
    if verdict == "push" and not selected_skus:
        verdict = "hold"
        reason = f"{reason}（没有选出有效商品，调整为暂缓）"
    subscriber_counts = scan.get("subscriber_counts") or {}
    if verdict == "push" and sum(int(count or 0) for count in subscriber_counts.values()) == 0:
        verdict = "hold"
        reason = f"{reason}（没有已订阅的内部采购通知接收人，调整为暂缓）"
    if verdict == "push" and confidence < 0.55:
        verdict = "hold"
        reason = f"{reason}（置信度不足，调整为暂缓）"
    return {
        "verdict": verdict,
        "confidence": confidence,
        "headline": str(decision.get("headline") or "采购报价分析")[:120],
        "reason": reason,
        "selected_skus": selected_skus,
        "decided_by": "agent",
    }, None


def _save_scan_decision(
    *,
    topic: str,
    trigger_source: str,
    run_id: int,
    user_id: str | None,
    result: dict[str, Any],
    decision: dict[str, Any],
    action: dict[str, Any] | None = None,
    status_override: str | None = None,
    review_note: str | None = None,
) -> dict[str, Any]:
    """将扫描结果和 Agent 决策关联保存，供通用决策查询接口追溯。"""
    evidence = {
        key: value for key, value in result.items()
        if key not in {"agent_analysis", "agent_analysis_status", "agent_analysis_error"}
    }
    selected_skus = decision.get("selected_skus") or []
    return record_decision(
        topic=topic,
        trigger_source=trigger_source,
        scheduled_run_id=run_id,
        triggered_by=user_id,
        decision=decision,
        evidence=evidence,
        action=action or {
            "selected_skus": selected_skus,
            "intent": "promotion_review" if topic == "promotion" else "procurement_notice_review",
            "requires_human_review": decision.get("verdict") == "push",
            "automatic_sending": False,
        },
        status_override=status_override,
        review_note=review_note,
    )


def _build_promotion_notice(
    scan: dict[str, Any], decision: dict[str, Any],
) -> tuple[str, str, list[dict[str, str]]]:
    """用扫描快照和固定模板生成推广邮件，不让模型改写价格事实。"""
    selected_skus = list(dict.fromkeys(str(sku) for sku in decision.get("selected_skus") or []))
    selected = set(selected_skus)
    items_by_sku = {
        str(item.get("sku")): item
        for item in scan.get("items") or []
        if item.get("sku") and str(item.get("sku")) in selected
    }
    picked = [items_by_sku[sku] for sku in selected_skus if sku in items_by_sku]
    if not picked:
        raise ValueError("Agent 选中的商品不在本次优惠扫描结果中")

    return build_promotion_email(
        picked,
        scan.get("recent_period"),
        scan.get("previous_period"),
    )


def _build_procurement_notice(scan: dict[str, Any], decision: dict[str, Any]) -> tuple[str, str]:
    """从扫描证据构造内部采购提醒，只列出 Agent 选中的商品和有效报价。"""
    selected_skus = set(decision.get("selected_skus") or [])
    products: dict[str, dict[str, Any]] = {}
    for item in scan.get("items") or []:
        sku = str(item.get("product_sku") or "")
        if sku not in selected_skus or item.get("is_expired") or item.get("availability") == "out_of_stock":
            continue
        product = products.setdefault(sku, {
            "name": item.get("product_name") or sku,
            "offers": [],
        })
        product["offers"].append(item)

    lines = [
        f"# 采购报价提醒（{scan.get('as_of_date') or datetime.now(LOCAL_ZONE).date().isoformat()}）",
        "",
        str(decision.get("headline") or "发现值得关注的采购报价"),
        str(decision.get("reason") or ""),
        "",
        "以下报价来自本次扫描，仅展示未过期且可供货的记录：",
    ]
    for sku, product in products.items():
        offers = sorted(
            product["offers"],
            key=lambda item: (
                not bool(item.get("is_lowest_in_group")),
                float(item.get("price_amount") or 0),
            ),
        )[:3]
        lines.extend(["", f"## {sku} · {product['name']}"])
        for offer in offers:
            currency = offer.get("currency") or "CNY"
            price = offer.get("price_amount") or "—"
            change = offer.get("change_status") or "变化未注明"
            if offer.get("change_percent") is not None:
                change += f" {abs(float(offer['change_percent'])):.2f}%"
            lowest = "；同口径最低报价" if offer.get("is_lowest_in_group") else ""
            lines.append(
                f"- {offer.get('supplier_name') or '供应商未注明'}：{currency} {price}/件；{change}{lowest}"
            )
            terms: list[str] = []
            if offer.get("price_basis"):
                terms.append(f"口径 {offer['price_basis']}")
            if offer.get("tax_included") is not None:
                terms.append("含税" if offer["tax_included"] else "未含税")
            if offer.get("shipping_included") is not None:
                terms.append("含运费" if offer["shipping_included"] else "未含运费")
            comparison_terms = offer.get("comparison_terms") or {}
            for key, label in (("shipping_amount", "运费"), ("tax_amount", "税费"), ("other_fees", "其他费用")):
                if comparison_terms.get(key) is not None:
                    terms.append(f"{label} {currency} {comparison_terms[key]}")
            if offer.get("minimum_order_quantity") is not None:
                terms.append(f"起订量 {offer['minimum_order_quantity']} 件")
            if offer.get("lead_time_days") is not None:
                terms.append(f"交期 {offer['lead_time_days']} 天")
            if offer.get("available_quantity") is not None:
                terms.append(f"可供 {offer['available_quantity']} 件")
            if offer.get("quote_valid_until"):
                terms.append(f"有效期至 {offer['quote_valid_until']}")
            if terms:
                lines.append(f"  {'；'.join(terms)}")
    lines.extend(["", f"比较口径：{scan.get('comparison_basis') or '仅在相同报价口径下比较。'}"])
    return f"采购报价提醒（{scan.get('as_of_date') or '本次扫描'}）", "\n".join(lines)


def _compact_delivery(delivery: dict[str, Any]) -> dict[str, Any]:
    """保存渠道投递统计与错误摘要，不把收件地址复制进决策动作记录。"""
    errors = [str(item.get("error"))[:300] for item in delivery.get("items", []) if item.get("error")]
    return {
        "channel": delivery.get("channel"),
        "total": int(delivery.get("total") or 0),
        "sent": int(delivery.get("sent") or 0),
        "failed": int(delivery.get("failed") or 0),
        "errors": errors[:10],
    }


async def _send_procurement_notice(
    subject: str, body: str, image_path: Path | None = None,
    recommendation_text: str = "",
) -> dict[str, Any]:
    """通过采购报价订阅渠道发送文字内容及可选的报价图片。"""
    if image_path is not None:
        context_text = (
            "系统自动推送的采购报价提醒图片对应文字明细如下，供用户后续在 Bot 会话中追问：\n\n"
            f"{body}"
        )

        async def send_wechat_image() -> dict[str, Any]:
            result = await send_subscribed_image(
                "procurement_alert", image_path, context_text=context_text,
                accompanying_text=recommendation_text or "请查看采购报价提醒图片中的推荐型号与报价明细。",
            )
            if result.get("total", 0) and result.get("sent", 0) == 0 and result.get("failed", 0):
                fallback = await send_subscribed_markdown("procurement_alert", body)
                fallback["image_fallback_error"] = "图片发送失败，已尝试发送文字版"
                return fallback
            return result

        wechat_task = send_wechat_image()
    else:
        wechat_task = send_subscribed_markdown("procurement_alert", body)
    email_task = _send_subscribed_email(
        "procurement_alert", subject,
        recommendation_text if image_path is not None and recommendation_text else _markdown_to_email_text(body),
        images=[image_path.name] if image_path is not None else None,
    )
    wechat_result, email_result = await asyncio.gather(wechat_task, email_task, return_exceptions=True)
    if isinstance(wechat_result, Exception):
        wechat_result = {"channel": "wechat_bot", "total": 0, "sent": 0, "failed": 0,
                         "items": [{"status": "failed", "error": str(wechat_result)[:500]}]}
    if isinstance(email_result, Exception):
        email_result = {"channel": "email", "total": 0, "sent": 0, "failed": 0,
                        "items": [{"status": "failed", "error": str(email_result)[:500]}]}
    return {"wechat_bot": wechat_result, "email": email_result}


def _procurement_delivery_outcome(deliveries: dict[str, Any]) -> tuple[str, str | None, dict[str, Any]]:
    """判断推送整体状态，并生成适合写入审核记录的精简投递摘要。"""
    compact = {channel: _compact_delivery(item) for channel, item in deliveries.items()}
    total = sum(item["total"] for item in compact.values())
    failed = sum(item["failed"] for item in compact.values())
    sent = sum(item["sent"] for item in compact.values())
    errors = [error for item in compact.values() for error in item["errors"]]
    if total == 0:
        return "failed", "没有启用采购报价提醒订阅人。", compact
    if failed or sent == 0 or errors:
        return "failed", "；".join(errors) or f"采购提醒发送失败 {failed}/{total} 人。", compact
    return "sent", None, compact


async def _deliver_procurement_decision(decision_id: int) -> dict[str, Any]:
    """执行已批准的采购提醒；状态条件更新可阻止重复发送。"""
    record = agent_decisions.get_decision(decision_id)
    if record is None or record.get("topic") != "procurement" or record.get("verdict") != "push":
        raise ValueError("找不到可发送的采购推送决策")
    action = record.get("action") or {}
    subject = str(action.get("subject") or "采购报价提醒")
    body = str(action.get("body") or "")
    if not body:
        raise ValueError("采购推送记录缺少通知正文")
    if not agent_decisions.claim_decision_delivery(decision_id):
        raise ValueError("该采购推送已被处理，不能重复发送")
    image_path: Path | None = None
    email_status = None
    try:
        try:
            ATTACHMENTS_ROOT.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                prefix="procurement-alert-", suffix=".png",
                dir=ATTACHMENTS_ROOT, delete=False,
            ) as image_file:
                image_path = Path(image_file.name)
            await asyncio.to_thread(
                generate_procurement_alert_image,
                record.get("evidence") or {},
                {"headline": record.get("headline"), "reason": record.get("reason"), **action},
                image_path,
            )
        except Exception:
            logger.exception("采购报价提醒图片生成失败，继续发送文字通知，决策=%s", decision_id)
            if image_path is not None:
                image_path.unlink(missing_ok=True)
                image_path = None
        # 图片渠道只附一条简短推荐依据，详细数据仍保存在会话和决策记录中。
        reason = str(record.get("reason") or "").strip()
        first_reason = next(
            (part.strip() for part in re.split(r"(?<=[。！？])", reason) if part.strip()),
            "",
        )
        headline = str(record.get("headline") or "发现值得关注的采购报价").strip()
        recommendation_text = f"推荐依据：{first_reason or headline}"
        deliveries = await _send_procurement_notice(
            subject, body, image_path, recommendation_text=recommendation_text,
        )
        email_status = (deliveries.get("email") or {}).get("rpa_status")
    finally:
        if image_path is not None and email_status != "unknown":
            try:
                image_path.unlink(missing_ok=True)
            except OSError:
                logger.warning("采购报价临时图片未能清理：%s", image_path)
    final_status, error, compact = _procurement_delivery_outcome(deliveries)
    updated = agent_decisions.update_decision_status(
        decision_id,
        expected_status="approved",
        status=final_status,
        delivery=compact,
    )
    if updated is None:
        raise RuntimeError("采购推送状态更新失败")
    return {"status": final_status, "error": error, "deliveries": deliveries, "decision": updated}


async def _deliver_promotion_decision(decision_id: int) -> dict[str, Any]:
    """管理员批准后，向当前仍订阅优惠邮件的潜在客户分批发送固定文案。"""
    record = agent_decisions.get_decision(decision_id)
    if record is None or record.get("topic") != "promotion" or record.get("verdict") != "push":
        raise ValueError("找不到可发送的优惠推广决策")
    action = record.get("action") or {}
    subject = str(action.get("subject") or "").strip()
    body = str(action.get("body") or "").strip()
    links = action.get("links") if isinstance(action.get("links"), list) else []
    if not subject or not body:
        raise ValueError("优惠推广决策缺少已审核的邮件主题或正文")
    if not agent_decisions.claim_decision_delivery(decision_id):
        raise ValueError("该优惠推广已被处理，不能重复发送")

    # 审批时重新读取当前订阅名单，确保已退订联系人不会收到邮件。
    recipients: list[dict[str, Any]] = []
    offset = 0
    while True:
        page = list_promotion_subscribers(limit=100, offset=offset)
        recipients.extend(page.get("items") or [])
        offset += len(page.get("items") or [])
        if not page.get("has_more") or not page.get("items"):
            break

    delivery: dict[str, Any] = {
        "channel": "email",
        "total": len(recipients),
        "sent": 0,
        "failed": 0,
        "batch_count": 0,
        "errors": [],
    }
    if not recipients:
        delivery["errors"] = ["当前没有有效且订阅优惠邮件的潜在客户"]
    else:
        # 每批控制在 40 位收件人以内，且由 RPA 分别发送，避免相互暴露邮箱地址。
        for start in range(0, len(recipients), 40):
            batch = recipients[start : start + 40]
            delivery["batch_count"] += 1
            try:
                result = await call_email_tool({
                    "recipients": [str(item["email"]) for item in batch],
                    "subject": subject,
                    "body": body,
                    "links": links,
                    "is_send_separately": True,
                })
            except Exception as error:
                result = {"success": False, "status": "failed", "error": str(error)}
            if result.get("success"):
                delivery["sent"] += len(batch)
            else:
                delivery["failed"] += len(batch)
                # 不把收件人地址写入决策记录，只留错误、批次和 RPA 任务编号。
                delivery["errors"].append({
                    "batch": delivery["batch_count"],
                    "status": result.get("status") or "failed",
                    "task_id": result.get("task_id"),
                    "error": str(result.get("error") or "RPA 邮件发送失败")[:400],
                })

    final_status = "sent" if delivery["sent"] == delivery["total"] and delivery["total"] > 0 else "failed"
    error = None if final_status == "sent" else "；".join(
        item if isinstance(item, str) else str(item.get("error") or item.get("status"))
        for item in delivery["errors"]
    ) or f"优惠邮件发送失败 {delivery['failed']}/{delivery['total']} 位。"
    updated = agent_decisions.update_decision_status(
        decision_id,
        expected_status="approved",
        status=final_status,
        delivery={"email": delivery},
    )
    if updated is None:
        raise RuntimeError("优惠推送结果已发送，但决策状态更新失败")
    return {"status": final_status, "error": error, "deliveries": {"email": delivery}, "decision": updated}


def _sync_procurement_decision_to_run(
    record: dict[str, Any], status: str, deliveries: dict[str, Any] | None = None,
    error: str | None = None,
) -> None:
    """同步审核后的最终状态到对应定时执行记录，避免详情仍显示待审核。"""
    run_id = record.get("scheduled_run_id")
    if not run_id:
        return
    with connection_scope() as connection:
        row = connection.execute(
            "SELECT result_json, summary FROM scheduled_job_runs WHERE id = ?", (run_id,)
        ).fetchone()
        if row is None:
            return
        try:
            result = json.loads(row["result_json"] or "{}")
        except (TypeError, ValueError):
            result = {}
        analysis = result.get("agent_analysis")
        if not isinstance(analysis, dict):
            analysis = {}
            result["agent_analysis"] = analysis
        analysis["record_status"] = status
        if deliveries is not None:
            analysis["delivery_summary"] = {
                channel: {
                    "total": data.get("total", 0),
                    "sent": data.get("sent", 0),
                    "failed": data.get("failed", 0),
                }
                for channel, data in deliveries.items()
            }
            result["procurement_deliveries"] = deliveries
        summary = str(row["summary"] or "")
        if status == "rejected":
            summary = summary.replace("已创建待审核记录", "管理员已驳回推送")
        elif status == "sent":
            summary = summary.replace("已创建待审核记录", "管理员审核通过并已推送")
        elif status == "failed":
            summary = summary.replace("已创建待审核记录", "管理员审核通过，但推送失败")
        connection.execute(
            "UPDATE scheduled_job_runs SET result_json = ?, summary = ?, "
            "status = CASE WHEN ? = 'failed' THEN 'failed' ELSE status END, "
            "error_text = CASE WHEN ? = 'failed' THEN ? ELSE error_text END "
            "WHERE id = ?",
            (
                json.dumps(result, ensure_ascii=False, default=str), summary[:500],
                status, status, (error or "采购推送失败")[:2000], run_id,
            ),
        )


def _sync_promotion_decision_to_run(
    record: dict[str, Any], status: str, delivery: dict[str, Any] | None = None,
    error: str | None = None,
) -> None:
    """把优惠邮件审核与投递状态同步回原扫描记录。"""
    run_id = record.get("scheduled_run_id")
    if not run_id:
        return
    with connection_scope() as connection:
        row = connection.execute(
            "SELECT result_json, summary FROM scheduled_job_runs WHERE id = ?", (run_id,)
        ).fetchone()
        if row is None:
            return
        try:
            result = json.loads(row["result_json"] or "{}")
        except (TypeError, ValueError):
            result = {}
        analysis = result.get("agent_analysis")
        if not isinstance(analysis, dict):
            analysis = {}
            result["agent_analysis"] = analysis
        analysis["record_status"] = status
        if delivery is not None:
            analysis["delivery_summary"] = {
                "email": {
                    "total": delivery.get("total", 0),
                    "sent": delivery.get("sent", 0),
                    "failed": delivery.get("failed", 0),
                }
            }
            result["promotion_deliveries"] = {"email": delivery}
        summary = str(row["summary"] or "")
        if status == "rejected":
            summary = summary.replace("已生成待管理员审核的推广邮件", "管理员已驳回优惠邮件")
        elif status == "sent":
            summary = summary.replace("已生成待管理员审核的推广邮件", "管理员批准并已发送优惠邮件")
        elif status == "failed":
            summary = summary.replace("已生成待管理员审核的推广邮件", "优惠邮件发送失败")
        connection.execute(
            "UPDATE scheduled_job_runs SET result_json = ?, summary = ?, "
            "status = CASE WHEN ? = 'failed' THEN 'failed' ELSE status END, "
            "error_text = CASE WHEN ? = 'failed' THEN ? ELSE error_text END WHERE id = ?",
            (
                json.dumps(result, ensure_ascii=False, default=str), summary[:500],
                status, status, (error or "优惠邮件发送失败")[:2000], run_id,
            ),
        )


async def approve_procurement_decision(
    decision_id: int, reviewer_id: str, note: str | None = None
) -> dict[str, Any]:
    """管理员批准一条采购推送并立即投递到已订阅的内部渠道。"""
    record = agent_decisions.get_decision(decision_id)
    if record is None or record.get("topic") != "procurement" or record.get("verdict") != "push":
        raise LookupError("找不到可审核的采购推送决策")
    approved = agent_decisions.update_decision_status(
        decision_id,
        expected_status="pending_review",
        status="approved",
        reviewer_id=reviewer_id,
        note=note,
    )
    if approved is None:
        raise ValueError("该决策已被处理，不能重复审核")
    delivery = await _deliver_procurement_decision(decision_id)
    _sync_procurement_decision_to_run(
        record, delivery["decision"]["status"], delivery["deliveries"], delivery["error"]
    )
    return {"decision": delivery["decision"], "delivery": delivery["deliveries"], "error": delivery["error"]}


def reject_procurement_decision(
    decision_id: int, reviewer_id: str, note: str | None = None
) -> dict[str, Any] | None:
    """驳回待审核的采购推送并同步执行记录。"""
    record = agent_decisions.get_decision(decision_id)
    if record is None or record.get("topic") != "procurement" or record.get("verdict") != "push":
        return None
    updated = agent_decisions.update_decision_status(
        decision_id,
        expected_status="pending_review",
        status="rejected",
        reviewer_id=reviewer_id,
        note=note,
    )
    if updated is not None:
        _sync_procurement_decision_to_run(record, "rejected")
    return updated


async def approve_promotion_decision(
    decision_id: int, reviewer_id: str, note: str | None = None,
) -> dict[str, Any]:
    """管理员批准一条优惠推广邮件，并发送给当前有效订阅客户。"""
    record = agent_decisions.get_decision(decision_id)
    if record is None or record.get("topic") != "promotion" or record.get("verdict") != "push":
        raise LookupError("找不到可审核的优惠推广决策")
    action = record.get("action") or {}
    if not action.get("subject") or not action.get("body"):
        raise ValueError("待审核优惠记录没有固定格式邮件内容，请重新运行优惠扫描")
    approved = agent_decisions.update_decision_status(
        decision_id,
        expected_status="pending_review",
        status="approved",
        reviewer_id=reviewer_id,
        note=note,
    )
    if approved is None:
        raise ValueError("该优惠推广已被处理，不能重复审核")
    try:
        delivery = await _deliver_promotion_decision(decision_id)
    except Exception as error:
        message = str(error)[:500]
        failed_delivery = {"email": {"total": 0, "sent": 0, "failed": 0, "errors": [message]}}
        failed = agent_decisions.update_decision_status(
            decision_id, expected_status="approved", status="failed", delivery=failed_delivery,
        )
        _sync_promotion_decision_to_run(record, "failed", failed_delivery["email"], message)
        return {"decision": failed or approved, "delivery": failed_delivery, "error": message}
    _sync_promotion_decision_to_run(
        record, delivery["decision"]["status"], delivery["deliveries"].get("email"), delivery["error"]
    )
    return {
        "decision": delivery["decision"],
        "delivery": delivery["deliveries"],
        "error": delivery["error"],
    }


def reject_promotion_decision(
    decision_id: int, reviewer_id: str, note: str | None = None,
) -> dict[str, Any] | None:
    """驳回优惠推广邮件并同步原扫描记录。"""
    record = agent_decisions.get_decision(decision_id)
    if record is None or record.get("topic") != "promotion" or record.get("verdict") != "push":
        return None
    updated = agent_decisions.update_decision_status(
        decision_id,
        expected_status="pending_review",
        status="rejected",
        reviewer_id=reviewer_id,
        note=note,
    )
    if updated is not None:
        _sync_promotion_decision_to_run(record, "rejected")
    return updated


def _delivery_summary(delivery: dict[str, Any]) -> tuple[str, str | None]:
    """将 Bot 投递与会话写入结果压缩为任务摘要及失败原因。"""
    context_failed = sum(
        1 for item in delivery["items"]
        if item["status"] == "sent" and not item.get("context_saved")
    )
    commentary_failed = sum(
        1 for item in delivery["items"]
        if item["status"] == "sent" and item.get("commentary_sent") is False
    )
    if delivery["total"] == 0:
        return "没有启用的企业微信订阅人。", None
    summary = (
        f"推送 {delivery['sent']}/{delivery['total']} 人成功，"
        f"发送失败 {delivery['failed']} 人，会话记录失败 {context_failed} 人，"
        f"Agent 解读发送失败 {commentary_failed} 人。"
    )
    error_text = None
    if delivery["failed"] or context_failed or commentary_failed:
        error_text = (
            f"企业微信发送失败 {delivery['failed']} 人，"
            f"写入 Agent 会话失败 {context_failed} 人，"
            f"Agent 解读发送失败 {commentary_failed} 人。"
        )
    return summary, error_text


async def _send_subscribed_email(
    notification_type: str, subject: str, body: str,
    images: list[str] | None = None,
) -> dict[str, Any]:
    """按邮件订阅名单发送相同内容，并按用户记录投递结果。"""
    recipients = list_notification_recipients("email", notification_type)
    result: dict[str, Any] = {
        "channel": "email",
        "notification_type": notification_type,
        "total": len(recipients),
        "sent": 0,
        "failed": 0,
        "items": [],
    }
    if not recipients:
        return result
    addresses = [str(item["email"]) for item in recipients]
    try:
        delivery = await call_email_tool({
            "recipients": addresses,
            "subject": subject,
            "body": body,
            "images": images or [],
            "is_send_separately": True,
        })
    except Exception as error:
        delivery = {"success": False, "error": str(error)}
    success = bool(delivery.get("success"))
    if delivery.get("status"):
        result["rpa_status"] = delivery["status"]
    if delivery.get("task_id"):
        result["rpa_task_id"] = delivery["task_id"]
    result["sent"] = len(recipients) if success else 0
    result["failed"] = 0 if success else len(recipients)
    for recipient in recipients:
        item = {
            "user_id": recipient["user_id"],
            "username": recipient["username"],
            "email": recipient["email"],
            "status": "sent" if success else "failed",
        }
        if not success:
            item["error"] = str(delivery.get("error") or "RPA 邮件发送失败")[:500]
        result["items"].append(item)
    if delivery.get("run_id"):
        result["rpa_run_id"] = delivery["run_id"]
    return result


def _email_delivery_summary(delivery: dict[str, Any]) -> tuple[str, str | None]:
    """生成定时邮件投递摘要和失败原因。"""
    if delivery["total"] == 0:
        return "没有启用的邮箱订阅人。", None
    summary = f"邮件发送 {delivery['sent']}/{delivery['total']} 人成功，失败 {delivery['failed']} 人。"
    errors = [item.get("error") for item in delivery["items"] if item.get("error")]
    return summary, "；".join(errors)[:2000] if errors else None


async def run_job(job_name: str, trigger_source: str = "manual", user_id: str | None = None) -> dict[str, Any]:
    """执行任务并记录结果；同一进程内不允许同名任务重入。"""
    if job_name not in JOB_TITLES:
        raise ValueError("未知定时任务")
    run_id = _write_run_start(job_name, trigger_source, user_id)
    if job_name in _running_jobs:
        message = "已有同名任务正在运行，本次已跳过。"
        _write_run_end(run_id, "skipped", message)
        return {"run_id": run_id, "job_name": job_name, "status": "skipped", "summary": message}

    _running_jobs.add(job_name)
    result: dict[str, Any] = {}
    try:
        summary, result = await asyncio.to_thread(_execute_job, job_name)
        run_status = "success"
        error_text = None
        if job_name == "promotion_scan":
            decision, analysis_error = await _analyze_promotion_candidates(result)
            if decision is not None:
                result["agent_analysis_status"] = "success"
                result["agent_analysis"] = decision
                promotion_action = None
                if decision.get("verdict") == "push":
                    try:
                        subject, body, links = _build_promotion_notice(result, decision)
                    except ValueError as error:
                        decision["verdict"] = "hold"
                        decision["reason"] = f"{decision.get('reason', '')}（固定推广内容生成失败：{error}）".strip("（）")
                    else:
                        promotion_action = {
                            "selected_skus": decision.get("selected_skus") or [],
                            "intent": "promotion_email",
                            "requires_human_review": True,
                            "automatic_sending": False,
                            "recipient_count": int(result.get("subscriber_count") or 0),
                            "subject": subject,
                            "body": body,
                            "links": links,
                        }
                        decision["proposed_notice"] = f"主题：{subject}\n\n{body}"
                decision_record = _save_scan_decision(
                    topic="promotion", trigger_source=trigger_source, run_id=run_id,
                    user_id=user_id, result=result, decision=decision, action=promotion_action,
                )
                decision["decision_id"] = decision_record["id"]
                decision["record_status"] = decision_record["status"]
                verdict_label = {
                    "push": "建议进入促销审核",
                    "hold": "暂缓推广",
                    "skip": "无需推广",
                }.get(decision["verdict"], "分析完成")
                if decision.get("verdict") == "push" and promotion_action:
                    summary += f"；Agent 分析：{verdict_label}（{decision['headline']}），已生成待管理员审核的推广邮件"
                else:
                    summary += f"；Agent 分析：{verdict_label}（{decision['headline']}），本次未发送推广邮件"
            else:
                result["agent_analysis_status"] = "failed"
                result["agent_analysis_error"] = analysis_error or "Agent 分析失败"
                summary += f"；Agent 分析失败：{result['agent_analysis_error']}"
                run_status = "failed"
                error_text = result["agent_analysis_error"]
        elif job_name == "procurement_quote_scan":
            decision, analysis_error = await _analyze_procurement_quotes(result)
            if decision is not None:
                result["agent_analysis_status"] = "success"
                result["agent_analysis"] = decision
                approval_mode = agent_decisions.get_approval_mode("procurement")
                should_notify = decision.get("verdict") == "push"
                decision["approval_mode"] = approval_mode
                action = {
                    "selected_skus": decision.get("selected_skus") or [],
                    "intent": "procurement_notice",
                    "approval_mode": approval_mode,
                    "requires_human_review": bool(should_notify and approval_mode == "manual_review"),
                    "automatic_sending": bool(should_notify and approval_mode == "auto_approve"),
                }
                status_override = None
                if should_notify:
                    subject, body = _build_procurement_notice(result, decision)
                    action.update({"subject": subject, "body": body})
                    status_override = "pending_review" if approval_mode == "manual_review" else "approved"
                    if approval_mode == "manual_review":
                        decision["proposed_notice"] = body
                decision_record = _save_scan_decision(
                    topic="procurement", trigger_source=trigger_source, run_id=run_id,
                    user_id=user_id, result=result, decision=decision, action=action,
                    status_override=status_override,
                    review_note="采购报价策略为系统自动通过" if status_override == "approved" else None,
                )
                decision["decision_id"] = decision_record["id"]
                decision["record_status"] = decision_record["status"]
                verdict_label = {
                    "push": "建议通知采购人员",
                    "hold": "暂缓通知",
                    "skip": "无需通知",
                }.get(decision["verdict"], "分析完成")
                if should_notify and approval_mode == "auto_approve":
                    delivery_result = await _deliver_procurement_decision(decision_record["id"])
                    decision["record_status"] = delivery_result["status"]
                    decision["delivery_summary"] = {
                        channel: {
                            "total": data.get("total", 0),
                            "sent": data.get("sent", 0),
                            "failed": data.get("failed", 0),
                        }
                        for channel, data in delivery_result["deliveries"].items()
                    }
                    result["procurement_deliveries"] = delivery_result["deliveries"]
                    if delivery_result["status"] == "sent":
                        summary += f"；Agent 分析：{verdict_label}（{decision['headline']}），已自动推送采购提醒"
                    else:
                        summary += f"；Agent 分析：{verdict_label}（{decision['headline']}），采购提醒发送失败：{delivery_result['error']}"
                        run_status = "failed"
                        error_text = delivery_result["error"]
                elif should_notify:
                    summary += f"；Agent 分析：{verdict_label}（{decision['headline']}），已创建待审核记录"
                else:
                    summary += f"；Agent 分析：{verdict_label}（{decision['headline']}），本次无需推送"
            else:
                result["agent_analysis_status"] = "failed"
                result["agent_analysis_error"] = analysis_error or "Agent 分析失败"
                summary += f"；Agent 分析失败：{result['agent_analysis_error']}"
                run_status = "failed"
                error_text = result["agent_analysis_error"]
        elif job_name == "daily_report":
            report_markdown = str(result.get("markdown") or "")
            report_title = str(result.get("title") or "供货业务日报")
            explanation, explanation_error = await _generate_agent_explanation(
                report_title, report_markdown
            )
            result["agent_explanation_status"] = "success" if explanation else "failed"
            if explanation:
                result["agent_explanation"] = explanation
                summary += "；Agent 解读已生成"
            if explanation_error:
                result["agent_explanation_error"] = explanation_error
                summary += "；Agent 解读暂不可用"
            delivery_markdown = (
                f"## Agent 解读\n\n{explanation}\n\n---\n\n{report_markdown}"
                if explanation else report_markdown
            )
            image_path: Path | None = None
            image_ready = False
            try:
                try:
                    ATTACHMENTS_ROOT.mkdir(parents=True, exist_ok=True)
                    with tempfile.NamedTemporaryFile(
                        prefix="daily-report-", suffix=".png",
                        dir=ATTACHMENTS_ROOT, delete=False,
                    ) as image_file:
                        image_path = Path(image_file.name)
                    await asyncio.to_thread(
                        generate_daily_report_image, result["report"], image_path
                    )
                    image_ready = True
                    push_context = (
                        f"系统已于 {datetime.now(LOCAL_ZONE):%Y-%m-%d %H:%M} "
                        f"向当前用户的企业微信推送《{report_title}》图片。Agent 无法读取图片本身；"
                        "以下是与图片同一份数据生成的 Agent 解读和日报文字版，供后续回答用户追问：\n\n"
                        f"{delivery_markdown}"
                    )
                    delivery = await send_subscribed_image(
                        "daily_report", image_path, context_text=push_context,
                        accompanying_text=(f"**Agent 解读**\n{explanation}" if explanation else ""),
                    )
                    result["wechat_delivery"] = delivery
                    delivery_text, error_text = _delivery_summary(delivery)
                except Exception as error:
                    delivery_text = f"企业微信日报图片生成或推送失败：{error}"
                    error_text = str(error)[:2000]
                    result["wechat_delivery"] = {
                        "channel": "wechat_bot",
                        "notification_type": "daily_report",
                        "total": 0,
                        "sent": 0,
                        "failed": 0,
                        "items": [],
                        "error": error_text,
                    }
                summary += f"；{delivery_text}"
                if error_text:
                    run_status = "failed"
                email_delivery = await _send_subscribed_email(
                    "daily_report",
                    report_title,
                    _markdown_to_email_text(delivery_markdown),
                    images=[image_path.name] if image_ready and image_path else None,
                )
                result["email_delivery"] = email_delivery
                email_text, email_error = _email_delivery_summary(email_delivery)
                summary += f"；邮箱日报{email_text}"
                if email_error:
                    run_status = "failed"
                error_text = "；".join(filter(None, (error_text, email_error))) or None
            finally:
                if image_path is not None:
                    email_status = (result.get("email_delivery") or {}).get("rpa_status")
                    if email_status == "unknown":
                        logger.warning(
                            "日报邮件任务状态未确认，暂保留附件供 RPA 任务继续读取：%s",
                            image_path,
                        )
                    else:
                        try:
                            image_path.unlink(missing_ok=True)
                        except OSError:
                            logger.warning("临时日报图片未能清理：%s", image_path)
        elif job_name == "weekly_report":
            report_markdown = str(result.get("markdown") or "")
            report_title = str(result.get("title") or "供货业务周报")
            explanation, explanation_error = await _generate_agent_explanation(
                report_title, report_markdown
            )
            result["agent_explanation_status"] = "success" if explanation else "failed"
            if explanation:
                result["agent_explanation"] = explanation
                summary += "；Agent 解读已生成"
            if explanation_error:
                result["agent_explanation_error"] = explanation_error
                summary += "；Agent 解读暂不可用"
            delivery_markdown = (
                f"## Agent 解读\n\n{explanation}\n\n---\n\n{report_markdown}"
                if explanation else report_markdown
            )
            image_path: Path | None = None
            image_ready = False
            wechat_delivery_kind = "图片"
            try:
                try:
                    ATTACHMENTS_ROOT.mkdir(parents=True, exist_ok=True)
                    with tempfile.NamedTemporaryFile(
                        prefix="weekly-report-", suffix=".png",
                        dir=ATTACHMENTS_ROOT, delete=False,
                    ) as image_file:
                        image_path = Path(image_file.name)
                    await asyncio.to_thread(
                        generate_weekly_report_image, result["report"], image_path
                    )
                    image_ready = True
                except Exception as error:
                    logger.exception("周报图片生成失败，改用文字推送")
                    result["image_generation_error"] = str(error)[:500]
                    if image_path is not None:
                        try:
                            image_path.unlink(missing_ok=True)
                        except OSError:
                            logger.warning("周报失败图片未能清理：%s", image_path)
                        image_path = None

                if image_ready and image_path is not None:
                    context_text = (
                        f"系统已于 {datetime.now(LOCAL_ZONE):%Y-%m-%d %H:%M} 向当前用户的企业微信推送"
                        f"《{report_title}》图片。Agent 无法读取图片像素；以下是图片对应的同版文字报告，"
                        f"以及 Agent 解读，供后续回答用户追问：\n\n{delivery_markdown}"
                    )
                    try:
                        delivery = await send_subscribed_image(
                            "weekly_report", image_path, context_text=context_text,
                            accompanying_text=(f"**Agent 解读**\n{explanation}" if explanation else ""),
                        )
                    except Exception as error:
                        logger.exception("企业微信周报图片推送异常，改用文字推送")
                        result["wechat_image_error"] = str(error)[:500]
                        wechat_delivery_kind = "文字兜底"
                        delivery = await send_subscribed_markdown(
                            "weekly_report", format_wechat_answer(delivery_markdown)
                        )
                    if (
                        delivery["total"] and delivery["sent"] == 0
                        and not result.get("wechat_image_error")
                    ):
                        result["wechat_text_fallback_delivery"] = await send_subscribed_markdown(
                            "weekly_report", format_wechat_answer(delivery_markdown)
                        )
                else:
                    delivery = await send_subscribed_markdown(
                        "weekly_report", format_wechat_answer(delivery_markdown)
                    )
                result["wechat_delivery"] = delivery
                delivery_text, error_text = _delivery_summary(delivery)
                summary += f"；企业微信周报{wechat_delivery_kind}{delivery_text}"
                if result.get("wechat_text_fallback_delivery"):
                    fallback_text, fallback_error = _delivery_summary(
                        result["wechat_text_fallback_delivery"]
                    )
                    summary += f"；文字兜底{fallback_text}"
                    error_text = "；".join(filter(None, (error_text, fallback_error))) or None
                context_failed = sum(
                    1 for item in delivery["items"]
                    if item["status"] == "sent" and not item.get("context_saved")
                )
                result["wechat_context_saved"] = delivery["sent"] - context_failed
                if context_failed:
                    error_text = "；".join(filter(None, (
                        error_text,
                        f"{context_failed} 位用户的周报文字上下文未写入会话记录",
                    )))
                if error_text:
                    run_status = "failed"

                email_delivery = await _send_subscribed_email(
                    "weekly_report",
                    report_title,
                    _markdown_to_email_text(delivery_markdown),
                    images=[image_path.name] if image_ready and image_path else None,
                )
                result["email_delivery"] = email_delivery
                email_text, email_error = _email_delivery_summary(email_delivery)
                summary += f"；邮箱周报图片{email_text}" if image_ready else f"；邮箱周报{email_text}"
                if email_error:
                    run_status = "failed"
                error_text = "；".join(filter(None, (error_text, email_error))) or None
            finally:
                if image_path is not None:
                    email_status = (result.get("email_delivery") or {}).get("rpa_status")
                    if email_status == "unknown":
                        logger.warning("周报邮件状态未确认，暂保留图片供 RPA 任务读取：%s", image_path)
                    else:
                        try:
                            image_path.unlink(missing_ok=True)
                        except OSError:
                            logger.warning("临时周报图片未能清理：%s", image_path)
        elif job_name == "inventory_alert_scan":
            current_items = result.get("items", [])
            previous_items = _previous_low_stock_items(run_id)
            changed_items = _new_or_worsened_low_stock_items(current_items, previous_items)
            result["new_or_worsened_items"] = changed_items
            result["low_stock_alert_delivered"] = False
            if not current_items:
                summary += "；当前没有处于警戒线 1.5 倍范围内的库存。"
            elif not changed_items:
                result["low_stock_alert_delivered"] = True
                summary += "；告急或预警状态未新增或加重，已跳过重复推送。"
            else:
                markdown = _render_low_stock_notification(changed_items, current_items)
                explanation, explanation_error = await _generate_agent_explanation(
                    "低库存告急与预警", markdown
                )
                result["agent_explanation_status"] = "success" if explanation else "failed"
                if explanation:
                    result["agent_explanation"] = explanation
                    summary += "；Agent 解读已生成"
                if explanation_error:
                    result["agent_explanation_error"] = explanation_error
                    summary += "；Agent 解读暂不可用"
                delivery_markdown = (
                    f"## Agent 解读\n\n{explanation}\n\n---\n\n{markdown}"
                    if explanation else markdown
                )
                image_path: Path | None = None
                image_ready = False
                try:
                    ATTACHMENTS_ROOT.mkdir(parents=True, exist_ok=True)
                    with tempfile.NamedTemporaryFile(
                        prefix="inventory-alert-", suffix=".png",
                        dir=ATTACHMENTS_ROOT, delete=False,
                    ) as image_file:
                        image_path = Path(image_file.name)
                    await asyncio.to_thread(
                        generate_inventory_alert_image,
                        result,
                        image_path,
                        items=changed_items,
                        notice_label="本次新增或加重的库存风险",
                    )
                    image_ready = True
                except Exception as error:
                    logger.exception("低库存预警图片生成失败，改用文字推送")
                    result["image_generation_error"] = str(error)[:500]
                    if image_path is not None:
                        try:
                            image_path.unlink(missing_ok=True)
                        except OSError:
                            logger.warning("低库存预警失败图片未能清理：%s", image_path)
                        image_path = None

                if image_ready and image_path is not None:
                    context_text = (
                        f"系统已于 {datetime.now(LOCAL_ZONE):%Y-%m-%d %H:%M} 向当前用户的企业微信推送"
                        "低库存告急与预警图片。Agent 无法读取图片像素；以下是图片对应的文字版明细，"
                        f"以及 Agent 解读，供后续回答用户追问：\n\n{delivery_markdown}"
                    )
                    try:
                        delivery = await send_subscribed_image(
                            "low_stock_alert", image_path, context_text=context_text,
                            accompanying_text=(f"**Agent 解读**\n{explanation}" if explanation else ""),
                        )
                    except Exception as error:
                        logger.exception("低库存预警图片推送异常，改用文字推送")
                        result["wechat_image_error"] = str(error)[:500]
                        delivery = await send_subscribed_markdown(
                            "low_stock_alert", format_wechat_answer(delivery_markdown)
                        )
                    if (
                        delivery["total"] and delivery["sent"] == 0
                        and not result.get("wechat_image_error")
                    ):
                        text_fallback = await send_subscribed_markdown(
                            "low_stock_alert", format_wechat_answer(delivery_markdown)
                        )
                        result["wechat_text_fallback_delivery"] = text_fallback
                else:
                    delivery = await send_subscribed_markdown(
                        "low_stock_alert", format_wechat_answer(delivery_markdown)
                    )
                result["wechat_delivery"] = delivery
                delivery_text, error_text = _delivery_summary(delivery)
                summary += f"；低库存预警{delivery_text}"
                context_failed = sum(
                    1 for item in delivery["items"]
                    if item["status"] == "sent" and not item.get("context_saved")
                )
                result["low_stock_alert_delivered"] = (
                    delivery["total"] > 0
                    and delivery["sent"] == delivery["total"]
                    and context_failed == 0
                )
                if error_text:
                    run_status = "failed"
                try:
                    email_delivery = await _send_subscribed_email(
                        "low_stock_alert",
                        "供货业务低库存提醒",
                        _markdown_to_email_text(delivery_markdown),
                        images=[image_path.name] if image_ready and image_path else None,
                    )
                    result["email_delivery"] = email_delivery
                    email_text, email_error = _email_delivery_summary(email_delivery)
                    summary += f"；邮箱低库存提醒{email_text}"
                    if email_error:
                        run_status = "failed"
                        error_text = "；".join(filter(None, (error_text, email_error)))
                finally:
                    if image_path is not None:
                        email_status = (result.get("email_delivery") or {}).get("rpa_status")
                        if email_status == "unknown":
                            logger.warning("低库存邮件状态未确认，暂保留图片供 RPA 任务读取：%s", image_path)
                        else:
                            try:
                                image_path.unlink(missing_ok=True)
                            except OSError:
                                logger.warning("低库存临时图片未能清理：%s", image_path)
        _write_run_end(run_id, run_status, summary, result, error_text)
        return {
            "run_id": run_id,
            "job_name": job_name,
            "status": run_status,
            "summary": summary,
        }
    except Exception as error:
        logger.exception("定时任务 %s 执行失败", job_name)
        _write_run_end(run_id, "failed", "任务执行失败。", result, error_text=str(error))
        return {
            "run_id": run_id,
            "job_name": job_name,
            "status": "failed",
            "summary": "任务执行失败。",
            "error": str(error),
        }
    finally:
        _running_jobs.discard(job_name)


def update_job(
    job_name: str, changes: dict[str, Any], user_id: str | None = None
) -> dict[str, Any] | None:
    """校验并保存单个任务的启用状态和执行计划。"""
    if job_name not in JOB_TITLES:
        raise ValueError("未知定时任务")
    if not changes:
        raise ValueError("没有需要修改的设置")

    allowed = {
        "enabled", "time_of_day", "weekday", "interval_minutes", "interval_days",
        "schedule_type", "approval_mode",
    }
    if set(changes) - allowed:
        raise ValueError("设置中包含不支持的字段")
    approval_mode = changes.pop("approval_mode", None)
    if approval_mode is not None:
        if job_name != "procurement_quote_scan":
            raise ValueError("只有采购报价扫描可以设置推送审核策略")
        if approval_mode not in {"auto_approve", "manual_review"}:
            raise ValueError("审核策略必须是 auto_approve 或 manual_review")
    if not changes:
        if approval_mode is None:
            raise ValueError("没有需要修改的设置")
        agent_decisions.set_approval_mode("procurement", approval_mode, user_id)
        return next((job for job in status()["jobs"] if job["job_name"] == job_name), None)
    if "enabled" in changes and not isinstance(changes["enabled"], bool):
        raise ValueError("启用状态必须是布尔值")
    if "time_of_day" in changes:
        time_value = changes["time_of_day"]
        if not isinstance(time_value, str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", time_value):
            raise ValueError("执行时间必须使用 24 小时制 HH:MM 格式")
    if "weekday" in changes and (
        isinstance(changes["weekday"], bool)
        or not isinstance(changes["weekday"], int)
        or not 1 <= changes["weekday"] <= 7
    ):
        raise ValueError("星期范围必须是 1（周一）到 7（周日）")
    if "interval_minutes" in changes and (
        isinstance(changes["interval_minutes"], bool)
        or not isinstance(changes["interval_minutes"], int)
        or not 1 <= changes["interval_minutes"] <= (
            10080 if job_name in {"promotion_scan", "procurement_quote_scan"} else 1440
        )
    ):
        raise ValueError("扫描分钟间隔超出允许范围")
    if "interval_days" in changes and (
        isinstance(changes["interval_days"], bool)
        or not isinstance(changes["interval_days"], int)
        or not 1 <= changes["interval_days"] <= 365
    ):
        raise ValueError("扫描天数间隔必须在 1 到 365 天之间")

    with connection_scope() as connection:
        current = connection.execute(
            "SELECT schedule_type, interval_minutes, interval_days, time_of_day "
            "FROM scheduled_jobs WHERE job_name = ?", (job_name,)
        ).fetchone()
        if current is None:
            return None
        new_schedule_type = changes.get("schedule_type", current["schedule_type"])
        if "schedule_type" in changes:
            allowed_types = {"daily", "interval", "interval_days"}
            if job_name not in {"promotion_scan", "procurement_quote_scan"} or new_schedule_type not in allowed_types:
                raise ValueError("只有优惠扫描和采购报价扫描可以切换执行周期")
        if "time_of_day" in changes and new_schedule_type not in {"daily", "weekly"}:
            raise ValueError("该任务不使用固定时刻")
        if "weekday" in changes and new_schedule_type != "weekly":
            raise ValueError("该任务不支持星期设置")
        if "interval_minutes" in changes and new_schedule_type != "interval":
            raise ValueError("该任务不使用分钟间隔")
        if "interval_days" in changes and new_schedule_type != "interval_days":
            raise ValueError("该任务不使用天数间隔")
        if new_schedule_type == "interval" and current["interval_minutes"] is None and "interval_minutes" not in changes:
            raise ValueError("切换为分钟间隔时，请同时设置分钟数")
        if new_schedule_type == "interval_days" and current["interval_days"] is None and "interval_days" not in changes:
            raise ValueError("切换为天数间隔时，请同时设置天数")
        if new_schedule_type == "daily" and not (changes.get("time_of_day") or current["time_of_day"]):
            raise ValueError("每天固定时间执行时，请设置执行时间")
        assignments = [f"{key} = ?" for key in changes]
        connection.execute(
            f"UPDATE scheduled_jobs SET {', '.join(assignments)}, updated_at = ? WHERE job_name = ?",
            [*changes.values(), datetime.now(LOCAL_ZONE).isoformat(timespec="seconds"), job_name],
        )
        updated = connection.execute(
            "SELECT job_name, enabled, schedule_type, time_of_day, weekday, interval_minutes, interval_days, updated_at "
            "FROM scheduled_jobs WHERE job_name = ?",
            (job_name,),
        ).fetchone()
    if approval_mode is not None:
        agent_decisions.set_approval_mode("procurement", approval_mode, user_id)
    reload_jobs()
    updated_job = dict(updated)
    if job_name == "procurement_quote_scan":
        updated_job["approval_mode"] = agent_decisions.get_approval_mode("procurement")
    return updated_job


def status() -> dict[str, Any]:
    """返回任务配置、下次运行时间以及近期执行历史。"""
    scheduler = _scheduler_instance()
    with connection_scope() as connection:
        jobs = _read_jobs(connection)
        policy_rows = connection.execute(
            "SELECT topic, approval_mode FROM agent_decision_policies"
        ).fetchall()
        rows = connection.execute(
            "SELECT id, job_name, trigger_source, triggered_by, started_at, finished_at, "
            "status, summary, result_json, error_text "
            "FROM scheduled_job_runs ORDER BY id DESC LIMIT 30"
        ).fetchall()

    policies = {row["topic"]: row["approval_mode"] for row in policy_rows}
    for job in jobs:
        scheduled = scheduler.get_job(job["job_name"]) if scheduler.running else None
        job["title"] = JOB_TITLES[job["job_name"]]
        job["next_run_at"] = (
            scheduled.next_run_time.astimezone(LOCAL_ZONE).isoformat(timespec="seconds")
            if scheduled and scheduled.next_run_time
            else None
        )
        job["running"] = job["job_name"] in _running_jobs
        if job["job_name"] == "procurement_quote_scan":
            job["approval_mode"] = policies.get("procurement", "auto_approve")
    return {
        "running": scheduler.running,
        "timezone": str(LOCAL_ZONE),
        "jobs": jobs,
        "recent_runs": [dict(row) for row in rows],
    }

