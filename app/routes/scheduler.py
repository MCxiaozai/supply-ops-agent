"""管理员维护定时任务配置、手动执行任务并查看执行记录。"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict

from app.auth import current_user, require_admin_role
from app.services import scheduler

router = APIRouter(
    prefix="/scheduler",
    tags=["定时任务"],
    dependencies=[Depends(require_admin_role)],
)


class ScheduledJobUpdate(BaseModel):
    """只允许修改页面支持的调度参数。"""

    model_config = ConfigDict(extra="forbid")

    enabled: bool | None = None
    schedule_type: Literal["daily", "weekly", "interval", "interval_days"] | None = None
    time_of_day: str | None = None
    weekday: int | None = None
    interval_minutes: int | None = None
    interval_days: int | None = None
    approval_mode: Literal["auto_approve", "manual_review"] | None = None


@router.get("/status")
def get_scheduler_status() -> dict[str, Any]:
    """返回任务配置、下次执行时间和最近运行记录。"""
    return scheduler.status()


@router.patch("/jobs/{job_name}")
def patch_scheduled_job(
    job_name: str,
    update: ScheduledJobUpdate,
    user: dict[str, Any] = Depends(current_user),
) -> dict[str, Any]:
    """更新一个任务的启停状态或排程参数。"""
    try:
        result = scheduler.update_job(
            job_name, update.model_dump(exclude_unset=True), str(user["user_id"])
        )
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    if result is None:
        raise HTTPException(status_code=404, detail="未找到该定时任务")
    return result


@router.post("/jobs/{job_name}/run")
async def run_scheduled_job(
    job_name: str,
    user: dict[str, Any] = Depends(current_user),
) -> dict[str, Any]:
    """由管理员立即执行一个任务，并将操作者写入运行记录。"""
    try:
        result = await scheduler.run_job(job_name, "manual", str(user["user_id"]))
    except ValueError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    return result
