"""统一记录 Agent 决策及其依据，供审核和追溯功能复用。"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from app.storage.database import connection_scope


VERDICT_LABELS = {"push": "建议处理", "hold": "暂缓处理", "skip": "无需处理"}
STATUS_LABELS = {
    "recorded": "已记录",
    "pending_review": "待审核",
    "approved": "已批准",
    "rejected": "已驳回",
    "sent": "已发送",
    "failed": "处理失败",
}


def _dump(value: Any) -> str:
    """将证据和建议动作编码为可读 JSON。"""
    return json.dumps(value or {}, ensure_ascii=False, separators=(",", ":"), default=str)


def _load(value: str | None) -> dict[str, Any]:
    """读取 JSON 对象，兼容空值及损坏的历史内容。"""
    try:
        decoded = json.loads(value or "{}")
    except (TypeError, ValueError):
        return {}
    return decoded if isinstance(decoded, dict) else {}


def _serialize(row: sqlite3.Row) -> dict[str, Any]:
    """把数据库行转换为 API 使用的决策记录。"""
    item = dict(row)
    item["verdict_label"] = VERDICT_LABELS.get(item["verdict"], item["verdict"])
    item["status_label"] = STATUS_LABELS.get(item["status"], item["status"])
    item["evidence"] = _load(item.pop("evidence_json", None))
    item["action"] = _load(item.pop("action_json", None))
    return item


def record_decision(
    *,
    topic: str,
    trigger_source: str,
    scheduled_run_id: int | None,
    triggered_by: str | None,
    decision: dict[str, Any],
    evidence: dict[str, Any],
    action: dict[str, Any] | None = None,
    status_override: str | None = None,
    review_note: str | None = None,
) -> dict[str, Any]:
    """持久化一条 Agent 或规则判断；建议推送的记录进入待审核状态。"""
    verdict = str(decision.get("verdict") or "hold").strip().lower()
    if verdict not in VERDICT_LABELS:
        verdict = "hold"
    try:
        confidence = max(0.0, min(1.0, float(decision.get("confidence") or 0)))
    except (TypeError, ValueError):
        confidence = 0.0
    decided_by = str(decision.get("decided_by") or "agent").strip().lower()
    if decided_by not in {"agent", "system", "rule"}:
        decided_by = "agent"
    status = status_override or ("pending_review" if verdict == "push" else "recorded")
    if status not in STATUS_LABELS:
        status = "recorded"
    selected_skus = decision.get("selected_skus")
    action_payload = action or {
        "selected_skus": selected_skus if isinstance(selected_skus, list) else [],
        "requires_human_review": verdict == "push",
        "automatic_sending": False,
    }

    with connection_scope() as connection:
        cursor = connection.execute(
            """
            INSERT INTO agent_decisions (
                topic, trigger_source, scheduled_run_id, triggered_by, verdict, confidence,
                headline, reason, evidence_json, action_json, status, decided_by,
                reviewed_at, review_note
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                      CASE WHEN ? = 'approved' THEN CURRENT_TIMESTAMP ELSE NULL END, ?)
            """,
            (
                topic.strip(),
                trigger_source if trigger_source in {"schedule", "manual"} else "manual",
                scheduled_run_id,
                triggered_by,
                verdict,
                confidence,
                str(decision.get("headline") or "Agent 决策")[:200],
                str(decision.get("reason") or "未提供决策依据")[:2000],
                _dump(evidence),
                _dump(action_payload),
                status,
                decided_by,
                status,
                review_note,
            ),
        )
        row = connection.execute(
            "SELECT * FROM agent_decisions WHERE id = ?", (int(cursor.lastrowid),)
        ).fetchone()
    return _serialize(row)


def update_decision_status(
    decision_id: int,
    *,
    expected_status: str,
    status: str,
    reviewer_id: str | None = None,
    note: str | None = None,
    delivery: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """按预期状态更新审核或投递结果，避免重复批准和重复发送。"""
    if status not in STATUS_LABELS:
        raise ValueError("不支持的决策状态")
    with connection_scope() as connection:
        row = connection.execute(
            "SELECT action_json FROM agent_decisions WHERE id = ? AND status = ?",
            (decision_id, expected_status),
        ).fetchone()
        if row is None:
            return None
        action = _load(row["action_json"])
        if delivery is not None:
            action["delivery"] = delivery
        is_review_action = status in {"approved", "rejected"}
        if delivery is not None:
            cursor = connection.execute(
                "UPDATE agent_decisions SET status = ?, action_json = ?, updated_at = CURRENT_TIMESTAMP "
                "WHERE id = ? AND status = ?",
                (status, _dump(action), decision_id, expected_status),
            )
        elif is_review_action:
            cursor = connection.execute(
                "UPDATE agent_decisions SET status = ?, reviewed_by = ?, reviewed_at = CURRENT_TIMESTAMP, "
                "review_note = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ? AND status = ?",
                (status, reviewer_id, (note or "")[:500] or None, decision_id, expected_status),
            )
        else:
            cursor = connection.execute(
                "UPDATE agent_decisions SET status = ?, updated_at = CURRENT_TIMESTAMP "
                "WHERE id = ? AND status = ?",
                (status, decision_id, expected_status),
            )
        if cursor.rowcount != 1:
            return None
        updated = connection.execute(
            "SELECT * FROM agent_decisions WHERE id = ?", (decision_id,)
        ).fetchone()
    return _serialize(updated)


def claim_decision_delivery(decision_id: int) -> bool:
    """原子占用一条已批准记录的发送权，避免并发审核请求重复投递。"""
    with connection_scope() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT action_json FROM agent_decisions WHERE id = ? AND status = 'approved'",
            (decision_id,),
        ).fetchone()
        if row is None:
            return False
        action = _load(row["action_json"])
        if action.get("delivery_claimed"):
            return False
        action["delivery_claimed"] = True
        cursor = connection.execute(
            "UPDATE agent_decisions SET action_json = ?, updated_at = CURRENT_TIMESTAMP "
            "WHERE id = ? AND status = 'approved'",
            (_dump(action), decision_id),
        )
        return cursor.rowcount == 1


def get_approval_mode(topic: str) -> str:
    """读取决策主题的审核策略，未配置时默认要求人工审核。"""
    with connection_scope() as connection:
        row = connection.execute(
            "SELECT approval_mode FROM agent_decision_policies WHERE topic = ?", (topic,)
        ).fetchone()
    if row:
        return str(row["approval_mode"])
    return "auto_approve" if topic == "procurement" else "manual_review"


def set_approval_mode(topic: str, approval_mode: str, updated_by: str | None = None) -> str:
    """保存某个决策主题的系统自动通过或人工审核策略。"""
    if approval_mode not in {"auto_approve", "manual_review"}:
        raise ValueError("审核策略必须是 auto_approve 或 manual_review")
    with connection_scope() as connection:
        connection.execute(
            "INSERT INTO agent_decision_policies (topic, approval_mode, updated_by, updated_at) "
            "VALUES (?, ?, ?, CURRENT_TIMESTAMP) ON CONFLICT(topic) DO UPDATE SET "
            "approval_mode = excluded.approval_mode, updated_by = excluded.updated_by, "
            "updated_at = CURRENT_TIMESTAMP",
            (topic, approval_mode, updated_by),
        )
    return approval_mode


def list_decisions(
    *, topic: str | None = None, status: str | None = None, limit: int = 50, offset: int = 0
) -> dict[str, Any]:
    """按主题或审核状态分页读取决策记录。"""
    clauses: list[str] = []
    parameters: list[Any] = []
    if topic:
        clauses.append("topic = ?")
        parameters.append(topic)
    if status:
        clauses.append("status = ?")
        parameters.append(status)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    bounded_limit = min(max(int(limit), 1), 200)
    bounded_offset = max(int(offset), 0)

    with connection_scope() as connection:
        total = int(connection.execute(
            f"SELECT COUNT(*) AS total FROM agent_decisions {where}", parameters
        ).fetchone()["total"])
        rows = connection.execute(
            f"SELECT * FROM agent_decisions {where} ORDER BY id DESC LIMIT ? OFFSET ?",
            [*parameters, bounded_limit, bounded_offset],
        ).fetchall()
    return {"total": total, "limit": bounded_limit, "offset": bounded_offset,
            "items": [_serialize(row) for row in rows]}


def get_decision(decision_id: int) -> dict[str, Any] | None:
    """按编号读取单条决策详情。"""
    with connection_scope() as connection:
        row = connection.execute(
            "SELECT * FROM agent_decisions WHERE id = ?", (decision_id,)
        ).fetchone()
    return _serialize(row) if row else None
