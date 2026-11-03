"""将 Agent 的 Markdown 回答转换成适合企业微信 Bot 的纯文本。"""

from __future__ import annotations

import json
import os
import re
from typing import Any


def _split_table_row(line: str) -> list[str]:
    """拆分 Markdown 表格行并去除单元格两侧空格。"""
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def _render_chart(lines: list[str]) -> list[str]:
    """把 Agent 图表 JSON 转成标签和值组成的文本列表。"""
    source = "\n".join(lines).strip()
    try:
        chart: dict[str, Any] = json.loads(source)
    except (TypeError, ValueError):
        return ["图表数据格式无法解析，具体数值请查看网页端。"]

    title = str(chart.get("title") or "图表数据").strip()
    labels = chart.get("labels") or []
    values = chart.get("values") or []
    rows = [f"【{title}】"]
    pairs = list(zip(labels, values))
    if not pairs:
        rows.append("没有可展示的图表数据。")
        return rows

    if len(pairs) <= 8:
        selected = pairs
    else:
        selected = pairs[:4] + pairs[-4:]
    for label, value in selected:
        rows.append(f"• {label}：{value}")
    if len(pairs) > len(selected):
        rows.append(f"另有 {len(pairs) - len(selected)} 个数据点已省略。")
    return rows


def _render_table(lines: list[str]) -> list[str]:
    """将 Markdown 表格转换成每行一组字段的窄文本列表。"""
    rows = [_split_table_row(line) for line in lines if line.strip()]
    rows = [
        row for row in rows
        if not all(re.fullmatch(r":?-{3,}:?", cell.replace(" ", "")) for cell in row)
    ]
    if len(rows) < 2:
        return [" ".join(row) for row in rows]

    headers = rows[0]
    data_rows = rows[1:]
    output: list[str] = []
    for index, row in enumerate(data_rows[:8], start=1):
        fields = [
            f"{headers[column]}：{value}"
            for column, value in enumerate(row)
            if value and column < len(headers)
        ]
        output.append(f"{index}) " + "；".join(fields))
    if len(data_rows) > 8:
        output.append(f"另有 {len(data_rows) - 8} 行已省略。")
    return output


def format_wechat_answer(answer: str) -> str:
    """压缩 Markdown 排版，转写表格和图表，并控制 Bot 回复长度。"""
    source_lines = str(answer or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    output: list[str] = []
    index = 0
    while index < len(source_lines):
        line = source_lines[index]
        if re.match(r"^\s*```chart\s*$", line, re.IGNORECASE):
            chart_lines: list[str] = []
            index += 1
            while index < len(source_lines) and not re.match(r"^\s*```", source_lines[index]):
                chart_lines.append(source_lines[index])
                index += 1
            if index < len(source_lines):
                index += 1
            output.extend(_render_chart(chart_lines))
            output.append("")
            continue

        if "|" in line and index + 1 < len(source_lines) and "|" in source_lines[index + 1]:
            table_lines: list[str] = []
            while index < len(source_lines) and "|" in source_lines[index]:
                table_lines.append(source_lines[index])
                index += 1
            output.extend(_render_table(table_lines))
            output.append("")
            continue

        index += 1
        stripped = line.strip()
        if not stripped:
            output.append("")
            continue
        if re.fullmatch(r"-{3,}|\*{3,}|_{3,}", stripped):
            output.extend(["", "──────────", ""])
            continue
        heading = re.match(r"^#{1,6}\s+(.+)$", stripped)
        if heading:
            output.extend(["", f"【{heading.group(1).strip()}】"])
            continue
        quote = re.match(r"^>\s?(.*)$", stripped)
        if quote:
            stripped = f"说明：{quote.group(1)}"
        else:
            bullet = re.match(r"^(?:[-*+]\s+|\d+[.)、]\s+)(.*)$", stripped)
            if bullet:
                stripped = f"• {bullet.group(1)}"

        # 保留链接文字和普通内容，只去掉微信端不便阅读的 Markdown 标记。
        stripped = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", stripped)
        stripped = re.sub(r"\*\*(.*?)\*\*|__(.*?)__", lambda match: match.group(1) or match.group(2), stripped)
        stripped = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)|(?<!_)_([^_]+)_(?!_)", lambda match: match.group(1) or match.group(2), stripped)
        stripped = stripped.replace("`", "")
        output.append(stripped)

    # 收拢连续空行，确保段落分隔清晰但不浪费消息长度。
    compacted: list[str] = []
    for line in output:
        if line or (compacted and compacted[-1]):
            compacted.append(line)
    result = "\n".join(compacted).strip()
    if not result:
        result = "暂时没有生成可发送的回答。"

    try:
        configured_limit = int(os.getenv("WECHAT_BOT_MAX_MESSAGE_BYTES", "20000"))
    except ValueError:
        configured_limit = 20000
    maximum = min(20000, max(256, configured_limit))
    ending = "\n\n（内容较长，后续已省略；可缩小查询范围继续查看。）"
    if len(result.encode("utf-8")) <= maximum:
        return result

    budget = maximum - len(ending.encode("utf-8"))
    kept: list[str] = []
    used = 0
    for line in result.split("\n"):
        added = len(line.encode("utf-8")) + (1 if kept else 0)
        if used + added > budget:
            break
        kept.append(line)
        used += added
    if not kept:
        clipped = result.encode("utf-8")[:budget].decode("utf-8", errors="ignore").rstrip()
        kept.append(clipped + "…")
    return "\n".join(kept).rstrip() + ending
