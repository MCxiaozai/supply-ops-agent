"""SQLite 会话记录和同一会话的并发串行控制。"""

from __future__ import annotations

import asyncio
import json
import re
import uuid
import weakref
from typing import Any

from app.storage.database import connection_scope


_session_locks: weakref.WeakValueDictionary[str, asyncio.Lock] = weakref.WeakValueDictionary()


def _summarize_session_title(message: str) -> str:
    """从首句提取简短业务主题，避免直接用整句提问当会话标题。"""
    first_sentence = re.split(r"[。！？!?；;\n]", " ".join(message.split()), maxsplit=1)[0]
    normalized = re.sub(r"^(?:麻烦|请问|请|帮我|给我|我想|我需要|能不能|可以)?\s*", "", first_sentence)
    normalized = re.sub(r"^(?:帮忙|看一下|查一下|查询一下|查看一下|告诉我|说明一下)\s*", "", normalized)
    normalized = re.sub(r"(?:有哪些|是什么|怎么样|如何|吗|呢|？|\?)$", "", normalized).strip(" ，,：:")

    topics = (
        (("低库存", "库存告急", "库存不足"), "低库存查询"),
        (("库存", "现货", "可用量"), "库存查询"),
        (("日报", "每日报告", "日报告"), "日报查询"),
        (("周报", "每周报告", "周报告"), "周报查询"),
        (("订单", "下单", "退款", "发货"), "订单查询"),
        (("销售", "营业额", "销售额", "销量"), "销售统计"),
        (("价格走势", "价格趋势"), "价格趋势"),
        (("价格", "售价", "报价", "采购价"), "价格查询"),
        (("供应商", "供货商", "进口商"), "供应商查询"),
        (("商品", "产品", "SKU", "型号"), "商品查询"),
        (("平台", "京东", "淘宝"), "平台商品查询"),
    )
    for keywords, title in topics:
        if any(keyword in normalized for keyword in keywords):
            return title

    compact = re.sub(r"\s+", " ", normalized).strip()
    if not compact:
        return "新对话"
    return compact[:18] + ("…" if len(compact) > 18 else "")


def create_session(owner_user_id: str | None = None) -> dict[str, Any]:
    """创建一条持久化的新对话记录。"""
    session_id = str(uuid.uuid4())
    with connection_scope() as connection:
        connection.execute(
            "INSERT INTO agent_sessions (session_id, owner_user_id, title) VALUES (?, ?, '新对话')",
            (session_id, owner_user_id),
        )
        row = connection.execute(
            "SELECT session_id, title, pinned, sort_order, created_at, updated_at FROM agent_sessions WHERE session_id = ?",
            (session_id,),
        ).fetchone()
    return dict(row)


def list_sessions(limit: int = 100, owner_user_id: str | None = None) -> list[dict[str, Any]]:
    """置顶会话优先，其余按手动顺序和最近活动时间排列。"""
    with connection_scope() as connection:
        rows = connection.execute(
            """
            SELECT s.session_id, s.title, s.pinned, s.sort_order, s.created_at, s.updated_at,
                   COUNT(m.id) AS message_count
            FROM agent_sessions s
            LEFT JOIN agent_messages m ON m.session_id = s.session_id
            WHERE s.owner_user_id IS ?
            GROUP BY s.session_id
            ORDER BY s.pinned DESC, s.sort_order ASC, s.updated_at DESC, s.session_id
            LIMIT ?
            """,
            (owner_user_id, limit),
        ).fetchall()
    return [dict(row) for row in rows]


def search_session_messages(
    query: str, owner_user_id: str | None = None, limit: int = 50
) -> list[dict[str, Any]]:
    """在当前用户自己的会话消息中搜索文本，并返回可直接定位的消息摘要。"""
    normalized_query = query.strip()
    if not normalized_query:
        return []
    escaped_query = normalized_query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    with connection_scope() as connection:
        rows = connection.execute(
            """
            SELECT s.session_id, s.title, m.id AS message_id, m.role,
                   m.content, m.created_at
            FROM agent_messages AS m
            JOIN agent_sessions AS s ON s.session_id = m.session_id
            WHERE s.owner_user_id IS ? AND m.content LIKE ? ESCAPE '\\'
            ORDER BY s.pinned DESC, s.updated_at DESC, m.id DESC
            LIMIT ?
            """,
            (owner_user_id, f"%{escaped_query}%", limit),
        ).fetchall()
    results: list[dict[str, Any]] = []
    folded_query = normalized_query.casefold()
    for row in rows:
        item = dict(row)
        content = " ".join(str(item.pop("content") or "").split())
        match_index = content.casefold().find(folded_query)
        if match_index < 0:
            match_index = 0
        start = max(0, match_index - 48)
        end = min(len(content), match_index + len(normalized_query) + 72)
        snippet = content[start:end]
        if start:
            snippet = "…" + snippet
        if end < len(content):
            snippet += "…"
        item["snippet"] = snippet
        results.append(item)
    return results


def get_session(session_id: str, owner_user_id: str | None = None) -> dict[str, Any] | None:
    """读取会话元信息和按时间排序的对话消息。"""
    with connection_scope() as connection:
        session = connection.execute(
            "SELECT session_id, title, pinned, sort_order, created_at, updated_at FROM agent_sessions WHERE session_id = ? AND owner_user_id IS ?",
            (session_id, owner_user_id),
        ).fetchone()
        if session is None:
            return None
        rows = connection.execute(
            "SELECT id, role, content, tools_used, steps_json, created_at FROM agent_messages "
            "WHERE session_id = ? ORDER BY id",
            (session_id,),
        ).fetchall()
    messages = [dict(row) for row in rows]
    for message in messages:
        message["tools_used"] = json.loads(message["tools_used"])
        message["steps"] = json.loads(message.pop("steps_json"))
    return {**dict(session), "messages": messages}


def get_model_history(
    session_id: str, maximum_messages: int = 20, owner_user_id: str | None = None
) -> list[dict[str, str]]:
    """取最近若干轮对话作为模型上下文。"""
    with connection_scope() as connection:
        rows = connection.execute(
            "SELECT m.role, m.content, m.steps_json FROM agent_messages m JOIN agent_sessions s ON s.session_id = m.session_id "
            "WHERE m.session_id = ? AND s.owner_user_id IS ? "
            "ORDER BY id DESC LIMIT ?",
            (session_id, owner_user_id, maximum_messages),
        ).fetchall()
    history: list[dict[str, str]] = []
    for row in reversed(rows):
        content = row["content"]
        if row["role"] == "assistant" and content.startswith("【系统快速执行记录】"):
            try:
                steps = json.loads(row["steps_json"] or "[]")
            except (TypeError, json.JSONDecodeError):
                steps = []
            result_text = json.dumps(steps, ensure_ascii=False, separators=(",", ":"))
            if len(result_text) > 16000:
                result_text = result_text[:16000] + "…（系统执行结果已截断）"
            content = f"{content}\n\n系统执行的结构化结果：{result_text}"
        history.append({"role": row["role"], "content": content})
    return history


def save_workflow_execution_message(
    session_id: str, workflow_name: str, instruction: str,
    tools_used: list[str], steps: list[dict[str, Any]], owner_user_id: str | None = None,
) -> int:
    """把系统直接执行流程的结果作为助手侧系统记录写入会话。"""
    content = (
        f"【系统快速执行记录】已按流程“{workflow_name}”完成查询。\n"
        f"流程说明：{instruction}\n"
        "以下为系统通过只读业务接口取得的结果，可继续要求 Agent 分析；"
        "若需最新数据，请明确要求重新查询。"
    )
    with connection_scope() as connection:
        session = connection.execute(
            "SELECT title FROM agent_sessions WHERE session_id = ? AND owner_user_id IS ?",
            (session_id, owner_user_id),
        ).fetchone()
        if session is None:
            raise LookupError("会话不存在")
        cursor = connection.execute(
            "INSERT INTO agent_messages (session_id, role, content, tools_used, steps_json) "
            "VALUES (?, 'assistant', ?, ?, ?)",
            (
                session_id, content,
                json.dumps(tools_used, ensure_ascii=False),
                json.dumps(steps, ensure_ascii=False),
            ),
        )
        title = session["title"]
        if title == "新对话":
            title = f"流程 · {workflow_name}"[:80]
        connection.execute(
            "UPDATE agent_sessions SET title = ?, updated_at = CURRENT_TIMESTAMP "
            "WHERE session_id = ? AND owner_user_id IS ?",
            (title, session_id, owner_user_id),
        )
    return int(cursor.lastrowid)


def save_exchange(
    session_id: str,
    user_message: str,  #用户提问信息
    assistant_message: str,  #助手回答信息
    tools_used: list[str],  #使用过的工具
    steps: list[dict[str, Any]] | None = None,  #可用步骤
    owner_user_id: str | None = None,  #用户id
) -> None:
    """保存一轮完整问答并按首条问题生成会话标题。"""
    with connection_scope() as connection:
        session = connection.execute(
            "SELECT title FROM agent_sessions WHERE session_id = ? AND owner_user_id IS ?",
            (session_id, owner_user_id),
        ).fetchone()
        if session is None:
            raise LookupError("会话不存在")
        connection.execute(
            "INSERT INTO agent_messages (session_id, role, content) VALUES (?, 'user', ?)",
            (session_id, user_message),
        )
        connection.execute(
            "INSERT INTO agent_messages (session_id, role, content, tools_used, steps_json) "
            "VALUES (?, 'assistant', ?, ?, ?)",
            (
                session_id,
                assistant_message,
                json.dumps(tools_used, ensure_ascii=False),
                json.dumps(steps or [], ensure_ascii=False),
            ),
        )
        title = session["title"]
        if title == "新对话":
            title = _summarize_session_title(user_message)
        connection.execute(
            "UPDATE agent_sessions SET title = ?, updated_at = CURRENT_TIMESTAMP WHERE session_id = ? AND owner_user_id IS ?",
            (title, session_id, owner_user_id),
        )


def rename_session(
    session_id: str, title: str | None = None, pinned: bool | None = None,
    owner_user_id: str | None = None,
) -> dict[str, Any] | None:
    """修改会话标题或置顶状态并返回更新后的会话信息。"""
    with connection_scope() as connection:
        updates: list[str] = []
        values: list[Any] = []
        if title is not None:
            updates.append("title = ?")
            values.append(title)
        if pinned is not None:
            updates.append("pinned = ?")
            values.append(1 if pinned else 0)
        if not updates:
            return None
        updates.append("updated_at = CURRENT_TIMESTAMP")
        values.append(session_id)
        cursor = connection.execute(
            f"UPDATE agent_sessions SET {', '.join(updates)} WHERE session_id = ? AND owner_user_id IS ?",
            [*values, owner_user_id],
        )
        if cursor.rowcount == 0:
            return None
        row = connection.execute(
            "SELECT session_id, title, pinned, sort_order, created_at, updated_at FROM agent_sessions WHERE session_id = ? AND owner_user_id IS ?",
            (session_id, owner_user_id),
        ).fetchone()
    return dict(row)


def reorder_sessions(items: list[dict[str, Any]], owner_user_id: str | None = None) -> int:
    """按前端提交的会话顺序保存位置和置顶分组。"""
    updated = 0
    with connection_scope() as connection:
        for index, item in enumerate(items[:500]):
            session_id = str(item.get("session_id") or "")
            if not session_id:
                continue
            cursor = connection.execute(
                "UPDATE agent_sessions SET pinned = ?, sort_order = ? WHERE session_id = ? AND owner_user_id IS ?",
                (1 if item.get("pinned") else 0, index, session_id, owner_user_id),
            )
            updated += cursor.rowcount
    return updated


def delete_session(session_id: str, owner_user_id: str | None = None) -> bool:
    """删除会话及其消息记录。"""
    with connection_scope() as connection:
        cursor = connection.execute(
            "DELETE FROM agent_sessions WHERE session_id = ? AND owner_user_id IS ?",
            (session_id, owner_user_id),
        )
    return cursor.rowcount > 0


def get_session_lock(session_id: str) -> asyncio.Lock:
    """获取会话专属锁，避免并发消息交叉写入上下文。"""
    lock = _session_locks.get(session_id)
    if lock is None:
        lock = asyncio.Lock()
        _session_locks[session_id] = lock
    return lock
