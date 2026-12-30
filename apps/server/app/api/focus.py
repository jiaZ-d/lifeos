"""One weekly outcome and an optional, explicitly chosen daily step."""
import datetime as dt

from fastapi import Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..route_group import RouteGroup
from ..auth import get_current_user
from ..db import get_db
from ..models import Action, ActionStatus, Goal, GoalStatus, Task, User, WeekFocus, WeekStep, utcnow, version_timestamp
from ..services.workspace import step_map, week_intention
from .plan_writes import lock_account

router = RouteGroup(prefix="/api/today/focus", tags=["weekly-focus"])


class Edit(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    date: dt.date
    version: str | None = Field(default=None, max_length=48)


class Step(Edit):
    outcome_only: bool = Field(default=False, strict=True)
    keep_step_ids: list[int] | None = Field(default=None, max_length=1000)
    goal_id: int | None = Field(default=None, gt=0, strict=True)
    outcome: str = Field(min_length=1, max_length=256)
    action_id: int | None = Field(default=None, gt=0, strict=True)
    title: str | None = Field(default=None, min_length=1, max_length=256)
    minutes: int = Field(default=15, ge=1, le=240, strict=True)


class Finish(Edit):
    result: str | None = Field(default=None, min_length=1, max_length=500)


async def _current(db, uid, body):
    await lock_account(db, uid)
    day = dt.date.today()
    if day != body.date:
        raise HTTPException(409, "日期已变化，请刷新今日页。")
    monday = day - dt.timedelta(days=day.weekday())
    row = await db.scalar(select(WeekFocus).where(WeekFocus.user_id == uid, WeekFocus.week_start == monday))
    version = row.updated_at.replace(tzinfo=None).isoformat() if row else None
    if body.version != version:
        raise HTTPException(409, "本周重点已更新，请刷新后再选择。")
    return monday, row


@router.put("")
async def choose(body: Step, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    monday, row = await _current(db, user.id, body)
    if row and row.finished_at:
        raise HTTPException(409, "本周成果已确认，如需调整请先重新打开。")
    if body.outcome_only:
        if body.action_id or body.title or "minutes" in body.model_fields_set:
            raise HTTPException(422, "只保存本周成果时不能同时指定今日待办。")
    elif bool(body.action_id) == bool(body.title):
        raise HTTPException(422, "请选择已有待办或新建一步。")
    if body.goal_id and not await db.scalar(select(Goal.id).where(
            Goal.user_id == user.id, Goal.id == body.goal_id, Goal.status == GoalStatus.active)):
        raise HTTPException(404, "找不到可用目标。")
    previous = await step_map(db, user.id, row)
    same = row and row.goal_id == body.goal_id and row.outcome == body.outcome
    keep = set(previous if same else ()) if body.keep_step_ids is None else set(body.keep_step_ids)
    if not keep.issubset(previous):
        raise HTTPException(409, "本周步骤已变化，请重新选择。")
    action = None
    if body.action_id:
        pair = (await db.execute(select(Action, func.coalesce(Task.goal_id, Action.goal_id))
                                .outerjoin(Task, (Action.task_id == Task.id) & (Task.user_id == user.id))
                                .where(Action.user_id == user.id, Action.id == body.action_id,
                                       Action.date == body.date, Action.status == ActionStatus.open))).first()
        if not pair or pair[1] != body.goal_id:
            raise HTTPException(409, "待办或关联目标已变化，请重新选择。")
        action = pair[0]
    elif not body.outcome_only:
        action = await db.scalar(select(Action).where(
            Action.user_id == user.id, Action.goal_id == body.goal_id, Action.task_id.is_(None),
            Action.date == body.date, Action.status == ActionStatus.open, Action.title == body.title
        ).order_by(Action.id))
        if action is None:
            action = Action(user_id=user.id, goal_id=body.goal_id, title=body.title,
                            date=body.date, minutes=body.minutes)
            db.add(action)
    if action is not None:
        # Choosing a specific step protects it from automatic undo. Outcome-only edits never touch actions.
        action.auto_planned_on = None
        await db.flush()
        keep.add(action.id)
        previous.setdefault(action.id, body.date)
    if not row:
        row = WeekFocus(user_id=user.id, week_start=monday)
        db.add(row)
    else:
        await db.execute(delete(WeekStep).where(WeekStep.user_id == user.id, WeekStep.focus_id == row.id))
    row.outcome, row.goal_id = body.outcome, body.goal_id
    if action is not None or row.action_id not in keep:
        row.focus_date, row.action_id = body.date, action.id if action is not None else None
    row.updated_at = version_timestamp(row.updated_at)
    await db.flush()
    for aid, when in previous.items():
        if aid in keep:
            db.add(WeekStep(user_id=user.id, focus_id=row.id, action_id=aid, selected_on=when))
    await db.commit()
    return await week_intention(db, user.id, body.date)


@router.put("/result")
async def finish(body: Finish, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    _, row = await _current(db, user.id, body)
    if not row:
        raise HTTPException(409, "请先选择本周成果。")
    row.result, row.finished_at = body.result, utcnow() if body.result else None
    await db.commit()
    return await week_intention(db, user.id, body.date)
