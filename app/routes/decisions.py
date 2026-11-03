"""管理员读取 Agent 决策记录的接口。"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from app.auth import current_user, require_admin_role
from app.services import scheduler
from app.services import agent_decisions


router = APIRouter(
    prefix="/decisions",
    tags=["Agent 决策记录"],
    dependencies=[Depends(require_admin_role)],
)


class DecisionReview(BaseModel):
    """审核动作可附带简短处理说明。"""

    model_config = ConfigDict(extra="forbid")
    note: str | None = Field(default=None, max_length=500)


@router.get("")
def list_agent_decisions(
    topic: str | None = Query(default=None, description="决策主题，例如 promotion 或 procurement"),
    status: Literal["recorded", "pending_review", "approved", "rejected", "sent", "failed"] | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    """分页查询决策记录，可按主题和审核状态筛选。"""
    return agent_decisions.list_decisions(topic=topic, status=status, limit=limit, offset=offset)


@router.get("/{decision_id}")
def get_agent_decision(decision_id: int) -> dict[str, Any]:
    """读取单条决策的完整证据和建议动作。"""
    decision = agent_decisions.get_decision(decision_id)
    if decision is None:
        raise HTTPException(status_code=404, detail="未找到 Agent 决策记录")
    return decision


@router.post("/{decision_id}/approve")
async def approve_agent_decision(
    decision_id: int,
    review: DecisionReview,
    user: dict[str, Any] = Depends(current_user),
) -> dict[str, Any]:
    """按决策主题批准采购提醒或优惠邮件，并启动对应投递。"""
    record = agent_decisions.get_decision(decision_id)
    if record is None:
        raise HTTPException(status_code=404, detail="未找到 Agent 决策记录")
    try:
        if record.get("topic") == "promotion":
            return await scheduler.approve_promotion_decision(decision_id, str(user["user_id"]), review.note)
        if record.get("topic") == "procurement":
            return await scheduler.approve_procurement_decision(decision_id, str(user["user_id"]), review.note)
        raise ValueError("当前决策主题不支持审核发送")
    except LookupError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


@router.post("/{decision_id}/reject")
def reject_agent_decision(
    decision_id: int,
    review: DecisionReview,
    user: dict[str, Any] = Depends(current_user),
) -> dict[str, Any]:
    """驳回待审核的采购提醒或优惠邮件并保存审核人及说明。"""
    record = agent_decisions.get_decision(decision_id)
    if record is None:
        raise HTTPException(status_code=404, detail="未找到 Agent 决策记录")
    if record.get("verdict") != "push":
        raise HTTPException(status_code=409, detail="只有建议推送的决策可以审核")
    if record.get("topic") == "promotion":
        updated = scheduler.reject_promotion_decision(decision_id, str(user["user_id"]), review.note)
    elif record.get("topic") == "procurement":
        updated = scheduler.reject_procurement_decision(decision_id, str(user["user_id"]), review.note)
    else:
        raise HTTPException(status_code=409, detail="当前决策主题不支持审核")
    if updated is None:
        raise HTTPException(status_code=409, detail="该决策已被处理，不能重复审核")
    return updated
