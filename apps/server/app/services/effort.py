"""Effort is dated independently of completion. Never add the same minutes twice."""
from __future__ import annotations

import datetime as dt

from sqlalchemy import func, select, union_all

from ..models import Action, ActionStatus, WorkSession, version_timestamp


def readings(uid, start, end):
    """Inclusive local days. A legacy total is a single reading on the completion day."""
    has_sessions = select(WorkSession.id).where(
        WorkSession.user_id == uid, WorkSession.action_id == Action.id).exists()
    segments = select(WorkSession.action_id.label("action_id"), WorkSession.day.label("day"),
                      WorkSession.minutes.label("minutes")).where(
        WorkSession.user_id == uid, WorkSession.day.between(start, end))
    legacy = select(Action.id, func.date(Action.done_at), Action.actual_minutes).where(
        Action.user_id == uid, Action.status == ActionStatus.done, Action.actual_minutes.is_not(None),
        Action.done_at >= start, Action.done_at < end + dt.timedelta(days=1), ~has_sessions)
    return union_all(segments, legacy).subquery()


async def total(db, uid, start, end, ids=None):
    rows = readings(uid, start, end)
    query = select(func.sum(rows.c.minutes))
    if ids is not None:
        query = query.where(rows.c.action_id.in_(ids))
    return await db.scalar(query)


async def for_steps(db, uid, start, end, ids):
    if not ids:
        return {}
    rows = readings(uid, start, end)
    return dict((await db.execute(select(rows.c.action_id, func.sum(rows.c.minutes))
                                  .where(rows.c.action_id.in_(ids)).group_by(rows.c.action_id))).all())


def preserve_on_reopen(db, action):
    if action.actual_minutes and action.done_at and action.recorded_minutes is None:
        db.add(WorkSession(user_id=action.user_id, action_id=action.id, minutes=action.actual_minutes,
                           day=action.done_at.date()))


async def sync_total(db, action):
    """Keep the completion-only aggregate compatible with existing estimates and reports."""
    action.updated_at = version_timestamp(action.updated_at)
    if action.status == ActionStatus.done:
        await db.flush()
        action.actual_minutes = await db.scalar(select(func.sum(WorkSession.minutes)).where(
            WorkSession.user_id == action.user_id, WorkSession.action_id == action.id))
