"""Persist a single optional timer without changing the recorded actual until completion."""
import time
import uuid

from fastapi import HTTPException
from sqlalchemy import select

from ..models import Action, FocusTimer
from .plan_receipts import version


def now_ms():
    return time.time_ns() // 1_000_000


async def current(db, uid):
    return await db.scalar(select(FocusTimer).where(FocusTimer.user_id == uid))


def elapsed(timer):
    return timer.elapsed_ms + (max(0, now_ms() - timer.started_ms) if timer.started_ms is not None else 0)


async def describe(db, uid):
    timer = await current(db, uid)
    if not timer:
        return None
    action = await db.scalar(select(Action).where(Action.user_id == uid, Action.id == timer.action_id))
    if not action:
        return None
    return {"action_id": timer.action_id, "title": action.title, "running": timer.started_ms is not None,
            "elapsed_ms": elapsed(timer), "version": timer.version, "date": action.date,
            "action_version": version(action), "planned": action.minutes, "recorded_minutes": action.recorded_minutes,
            "reserve_minutes": action.reserve_minutes, "reserve_date": action.reserve_date}


def check(timer, expected):
    if not timer or timer.version != expected:
        raise HTTPException(409, "计时已在其他窗口变化，请刷新后再操作。")


def next_version():
    return uuid.uuid4().hex
