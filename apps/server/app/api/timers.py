"""Start, pause, resume or explicitly discard a clock. Finishing goes through action completion."""
import datetime as dt
from typing import Literal

from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..route_group import RouteGroup
from ..auth import get_current_user
from ..db import get_db
from ..models import Action, ActionStatus, FocusTimer, User
from ..services import timers
from .plan_writes import lock_account

router = RouteGroup(prefix="/api/today/timer", tags=["focus-timer"])


class Start(BaseModel):
    action_id: int = Field(gt=0, strict=True)


class Change(BaseModel):
    version: str = Field(min_length=32, max_length=32)


@router.get("")
async def read_timer(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    return await timers.describe(db, user.id)


@router.post("/start")
async def start(body: Start, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    await lock_account(db, user.id)
    action = await db.scalar(select(Action).where(Action.user_id == user.id, Action.id == body.action_id,
                                                    Action.status == ActionStatus.open, Action.date == dt.date.today()))
    if not action:
        raise HTTPException(404, "请选择今天尚未完成的待办。")
    existing = await timers.current(db, user.id)
    if existing:
        if existing.action_id == action.id:
            return await timers.describe(db, user.id)
        raise HTTPException(409, "已有待办在计时，请先结束或放弃原计时。")
    # This is now a user-chosen step, no longer eligible for automatic undo.
    action.auto_planned_on = None
    db.add(FocusTimer(user_id=user.id, action_id=action.id, version=timers.next_version(),
                      started_ms=timers.now_ms(), elapsed_ms=0))
    await db.commit()
    return await timers.describe(db, user.id)


@router.post("/{operation}")
async def change(operation: Literal["pause", "resume", "discard"], body: Change,
                 user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    await lock_account(db, user.id)
    timer = await timers.current(db, user.id)
    timers.check(timer, body.version)
    if operation == "discard":
        await db.delete(timer)
    else:
        if operation == "pause" and timer.started_ms is not None:
            timer.elapsed_ms = timers.elapsed(timer)
            timer.started_ms = None
        elif operation == "resume" and timer.started_ms is None:
            timer.started_ms = timers.now_ms()
        else:
            raise HTTPException(409, "当前状态不支持此操作，请刷新计时。")
        timer.version = timers.next_version()
    await db.commit()
    return await timers.describe(db, user.id)
