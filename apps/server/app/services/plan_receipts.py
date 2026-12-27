"""Durable receipts for explicit user decisions. No model call while holding the writer."""
from __future__ import annotations

import datetime as dt
import uuid

import jwt
from fastapi import HTTPException
from sqlalchemy import delete, select

from ..config import settings
from ..models import (Action, ActionStatus, FocusTimer, Goal, GoalSnapshot, GoalStatus, PlanBatch,
                      PlanMember, Task, TaskStatus, WeekFocus, WeekStep, utcnow, version_timestamp)

AUDIENCE = "lifeos-plan-preview-v1"


def version(row):
    # SQLite reads local datetimes without their zone. Keep their full microsecond precision.
    return row.updated_at.replace(tzinfo=None).isoformat(timespec="microseconds")


def revision(source, goal):
    return [[r.id, r.created_at.replace(tzinfo=None).isoformat(), version(r)] for r in (source, goal) if r]


def ticket(user, **proposal):
    # A preview cannot authorize a session. It has a separate audience and no login subject.
    key = uuid.uuid4().hex
    claims = {**proposal, "aud": AUDIENCE, "key": key, "owner": [user.id, user.created_at.isoformat()]}
    return key, jwt.encode(claims, settings.jwt_secret, algorithm="HS256")


def unpack(token, user):
    try:
        claims = jwt.decode(token, settings.jwt_secret, algorithms=["HS256"], audience=AUDIENCE)
    except jwt.InvalidTokenError as exc:
        raise HTTPException(422, "预览凭据无效，请重新生成。") from exc
    if claims.get("owner") != [user.id, user.created_at.isoformat()]:
        raise HTTPException(404, "未找到本账户的预览。")
    return claims


async def source_rows(db, uid, kind, source_id):
    async def owned(model, key):
        row = await db.scalar(select(model).where(model.id == key, model.user_id == uid)
                              .execution_options(populate_existing=True))
        if not row:
            raise HTTPException(404, "找不到当前目标或任务，请刷新。")
        return row

    if kind == "year":
        source = goal = await owned(Goal, source_id)
    else:
        source = await owned(Task, source_id)
        if source.granularity.value != {"month": "year", "week": "month", "action": "week"}[kind]:
            raise HTTPException(422, "请选择对应层级的任务。")
        if source.status == TaskStatus.done:
            raise HTTPException(409, "任务已完成，请先重新打开。")
        goal = await owned(Goal, source.goal_id) if source.goal_id else None
    if goal and goal.status != GoalStatus.active:
        raise HTTPException(409, "此目标已暂停或结束。")
    return source, goal


async def lookup(db, uid, key):
    return await db.scalar(select(PlanBatch).where(PlanBatch.user_id == uid, PlanBatch.batch_key == key))


def describe(batch, *, replay=False):
    skipped = sum(bool(row.get("skip")) for row in batch.selected)
    return {"batch_key": batch.batch_key, "kind": batch.kind, "source_title": batch.source_title,
            "origin": batch.origin, "created_at": batch.created_at, "created": len(batch.selected) - skipped,
            "skipped": skipped, "proposed": batch.proposed, "selected": batch.selected,
            "undone_at": batch.undone_at, "undo": batch.undo_result, "replayed": replay}


async def commit_batch(db, uid, claims, title, selected, rows, duplicates):
    batch = PlanBatch(user_id=uid, batch_key=claims["key"], kind=claims["kind"],
                      source_title=title, origin=claims["origin"], proposed=claims["items"],
                      selected=[{**entry, "skip": duplicate} for entry, duplicate in zip(selected, duplicates)])
    db.add(batch)
    created = [(entry["position"], row) for entry, row, skip in zip(selected, rows, duplicates) if not skip]
    # SQLAlchemy may expose the first generated onupdate value on every
    # in-memory object in an executemany UPDATE. Bind each version explicitly
    # so the receipt matches its own persisted row without a second query.
    for _, row in created:
        row.updated_at = version_timestamp(row.updated_at)
        db.add(row)
    await db.flush()
    for pos, row in created:
        db.add(PlanMember(user_id=uid, batch_id=batch.id, position=pos, version=version(row),
                          task_id=row.id if isinstance(row, Task) else None,
                          action_id=row.id if isinstance(row, Action) else None))
    await db.commit()
    return describe(batch)


async def _retained(db, uid, member, row, adjusting, splitting):
    if row is None:
        return "项目已移除"
    if isinstance(row, Action):
        if row.status != ActionStatus.open or row.done_at or row.actual_minutes is not None or (not (adjusting or splitting) and row.recorded_minutes):
            return "待办已有执行记录或状态变化"
        if await db.scalar(select(FocusTimer.id).where(FocusTimer.user_id == uid, FocusTimer.action_id == row.id)):
            return "正在计时或计时已暂停"
        if not splitting and await db.scalar(select(WeekFocus.id).where(WeekFocus.user_id == uid, WeekFocus.action_id == row.id)):
            return "已选为今日重点"
        if not (adjusting or splitting) and await db.scalar(select(WeekStep.id).where(
                WeekStep.user_id == uid, WeekStep.action_id == row.id)):
            return "已关联本周成果"
        if not (adjusting or splitting) and await db.scalar(select(GoalSnapshot.id).where(GoalSnapshot.user_id == uid,
                                                         GoalSnapshot.action_id == row.id)):
            return "已关联复盘"
    else:
        if row.status != TaskStatus.backlog or row.completed_at:
            return "任务已开始或完成"
        if await db.scalar(select(Task.id).where(Task.user_id == uid, Task.parent_task_id == row.id)):
            return "已有子任务"
        if await db.scalar(select(Action.id).where(Action.user_id == uid, Action.task_id == row.id)):
            return "已有待办"
    if version(row) != member.version:
        return "已被修改"
    return None


async def undo(db, uid, batch):
    if batch.undone_at is not None:
        return describe(batch, replay=True)
    members = (await db.scalars(select(PlanMember).where(
        PlanMember.user_id == uid, PlanMember.batch_id == batch.id).order_by(PlanMember.position))).all()
    adjusting = batch.kind == "adjust"
    splitting = batch.kind == "split"
    removed, kept = [], []
    for member in members:
        model, key = ((Action, member.action_id) if batch.kind in ("adjust", "action", "schedule", "split") else (Task, member.task_id))
        row = await db.scalar(select(model).where(model.user_id == uid, model.id == key)) if key else None
        reason = await _retained(db, uid, member, row, adjusting, splitting)
        if splitting and reason is None and (row.date != dt.date.today()
                or row.reserve_date != dt.date.today() + dt.timedelta(days=1)):
            reason = "已跨日或分段安排已变化"
        if adjusting and reason is None and (batch.created_at.date() != dt.date.today()
                or row.date != dt.date.today() + dt.timedelta(days=1)):
            reason = "已跨日或安排日期变化"
        if reason:
            kept.append({"position": member.position, "reason": reason})
        else:
            if splitting:
                row.clear_reservation(merge=True)
            elif adjusting:
                row.date = batch.created_at.date()
                row.postpone_count = max(0, row.postpone_count - 1)
            else:
                await db.execute(delete(model).where(model.user_id == uid, model.id == key))
            removed.append(member.position)
    batch.undo_result = {"removed": removed, "kept": kept}
    batch.undone_at = utcnow()
    await db.commit()
    return describe(batch)
