"""Shared planning for scheduled runs, lazy catch-up and manual generation."""
from __future__ import annotations

import asyncio
import datetime as dt
import math
from statistics import median
from weakref import WeakValueDictionary

from sqlalchemy import func, select, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import Action, ActionStatus, AutoPlanLog, Granularity, Task, TaskStatus, User
from .adaptive import History
from .progress import Progress

AUTO_PLAN_TIME = dt.time(2)
POSTPONE_LIMIT = 3
_plan_locks: WeakValueDictionary[int, asyncio.Lock] = WeakValueDictionary()


def plan_candidates(day: dt.date):
    logged = select(AutoPlanLog.id).where(
        AutoPlanLog.user_id == User.id, AutoPlanLog.plan_date == day
    ).exists()
    unfinished = select(Task.id).where(Task.user_id == User.id, Task.status != TaskStatus.done).exists()
    overdue = select(Action.id).where(
        Action.user_id == User.id, Action.status == ActionStatus.open, Action.date < day
    ).exists()
    return select(User.id).where(~logged, unfinished | overdue)


async def rollover(db: AsyncSession, user: User, day: dt.date | None = None) -> int:
    """Lazy rollover (P0-6): yesterday-and-older open actions -> +1 day;
    postpone_count >= 3 -> debt. Returns moved count."""
    today = day or dt.date.today()
    moved = 0
    overdue = (
        await db.execute(
            select(Action).where(
                Action.user_id == user.id,
                Action.status == ActionStatus.open,
                Action.date < today,
            )
        )
    ).scalars().all()
    for a in overdue:
        a.postpone_count += 1
        a.date = today
        if a.postpone_count >= POSTPONE_LIMIT:
            a.status = ActionStatus.debt
        moved += 1
    if moved:
        await db.commit()
    return moved


async def run_auto_plan(db: AsyncSession, user: User, manual: bool = False, day: dt.date | None = None) -> dict:
    """Serialize on-demand and automatic planning for the same account."""
    lock = _plan_locks.setdefault(user.id, asyncio.Lock())
    async with lock:
        return await _plan_actions(db, user, manual, day or dt.date.today())


async def recommended_load(db: AsyncSession, user_id: int, today: dt.date) -> dict:
    """Typical productive day, using local completion dates, never future bookings."""
    day = func.date(Action.done_at)
    rows = (await db.execute(select(
        day, func.count(), func.sum(Action.minutes), func.count(Action.actual_minutes), func.sum(Action.actual_minutes)
    ).where(
        Action.user_id == user_id, Action.status == ActionStatus.done,
        Action.done_at >= today - dt.timedelta(days=14), Action.done_at < today,
    ).group_by(day))).all()
    # Never mix partially recorded days or estimates into the measured median.
    recorded = [actual for _, count, _, logged, actual in rows if logged == count]
    estimated = [minutes for _, _, minutes, _, _ in rows if minutes > 0]
    timed = recorded if len(recorded) >= 3 else estimated
    return {
        "days": len(rows), "timed_days": len(timed), "recorded_days": len(recorded),
        "basis": "actual" if len(recorded) >= 3 else "estimate" if len(estimated) >= 3 else None,
        "count": min(5, math.floor(median([row[1] for row in rows]))) if len(rows) >= 3 else None,
        "minutes": min(1440, round(median(timed))) if len(timed) >= 3 else None,
    }


def budget_summary(limit, actions):
    active = [a for a in actions if a.status in (ActionStatus.open, ActionStatus.done)]
    used = sum(a.minutes for a in active)
    return {"limit": limit, "used": used, "remaining": None if limit is None else max(0, limit - used),
            "untimed": sum(a.minutes == 0 for a in active)}


def session_minutes(task):
    # Estimate a single work session, not the duration of the whole project.
    hours = task.estimate_hours
    return max(1, math.ceil(hours * 60)) if hours and 0 < hours < 0.5 else 30


TASK_RANK = {Granularity.week: 0, Granularity.month: 1, Granularity.year: 2}


def ranked_tasks(plan, goals):
    return sorted(plan.actionable_tasks(goals), key=lambda t: (
        TASK_RANK[t.granularity], plan.task(t)[1] != TaskStatus.doing,
        t.due_date.date() if t.due_date else dt.date.max, t.priority, t.id,
    ))


async def preview(db: AsyncSession, user_id: int, day: dt.date) -> dict:
    actions = (await db.execute(select(Action.task_id, Action.minutes, Action.status).where(
        Action.user_id == user_id, Action.date == day))).all()
    existing = {a.task_id for a in actions if a.task_id is not None}
    # Respect future bookings, including manually confirmed weekly plans.
    reserved = set(await db.scalars(select(Action.task_id).where(
        Action.user_id == user_id, Action.date > day, Action.task_id.is_not(None),
        Action.status == ActionStatus.open)))
    limit = await db.scalar(select(User.daily_budget).where(User.id == user_id))
    budget = budget_summary(limit, actions)
    remaining = budget["remaining"]
    plan = await Progress.load(db, user_id)
    goals = {g["id"]: g for g in await plan.goals(db, user_id, day)}
    candidates = ranked_tasks(plan, goals)
    history = await History.load(db, user_id, day) if candidates else None
    estimates = {}
    selected, skipped = [], 0
    for t in candidates:
        if t.id in existing or t.id in reserved:
            continue
        key = (t.goal_id, session_minutes(t))
        if key not in estimates:
            estimates[key] = history.duration(*key)
        minutes, calibration = estimates[key]
        if remaining is not None:
            if minutes > remaining:
                skipped += 1
                continue
            remaining -= minutes
        reasons = [("周任务", "月任务", "年任务")[TASK_RANK[t.granularity]]]
        if plan.task(t)[1] == TaskStatus.doing:
            reasons.append("进行中")
        if t.due_date:
            reasons.append(f"{t.due_date:%m-%d} 截止")
        if t.priority == 1:
            reasons.append("高优先级")
        if calibration:
            reasons.append(f"参考同目标 {calibration['days']} 天记录，原估 {calibration['base']} 分钟")
        selected.append({"calibration": calibration, "task_id": t.id, "title": t.title, "minutes": minutes,
                         "reason": " · ".join(reasons)})
        if len(selected) == 5:
            break
    return {"budget": budget, "candidates": selected, "has_tasks": bool(candidates),
            "skipped_existing": len(existing), "skipped_budget": skipped}


async def _plan_actions(db: AsyncSession, user: User, manual: bool, today: dt.date) -> dict:
    from . import llm as llm_svc

    empty = {"created": [], "skipped_existing": 0, "degraded": False}
    if not manual and await db.scalar(select(AutoPlanLog.id).where(
            AutoPlanLog.user_id == user.id, AutoPlanLog.plan_date == today)):
        return {**empty, "already_ran": True}

    await rollover(db, user, today)
    if not await db.scalar(select(Task.id).where(
        Task.user_id == user.id, Task.status != TaskStatus.done
    ).limit(1)):
        return empty

    suggestions = {}
    if manual:
        # Don't hold a SQLite write lock while awaiting the model.
        initial = await preview(db, user.id, today)
        for slot in initial["candidates"]:
            if slot["calibration"]:
                continue  # Use the same local duration and title as the preview.
            try:
                actions = await llm_svc.generate_actions(db, slot["title"], None)
            except llm_svc.LLMUnavailable:
                continue
            if actions and isinstance(actions[0], dict):
                suggestions[(slot["task_id"], slot["title"])] = actions[0]
        db.expire_all()
        await db.refresh(user)

    # Recheck available minutes and duplicates under the same write transaction.
    await db.execute(update(User).where(User.id == user.id).values(daily_budget=User.daily_budget))
    selection = await preview(db, user.id, today)
    if not selection["has_tasks"]:
        await db.commit()
        return empty
    created = []
    degraded = False
    for slot in selection["candidates"]:
        first = suggestions.get((slot["task_id"], slot["title"]), {})
        duration = first.get("minutes")
        valid = type(duration) is int and 0 < duration <= 240 and first.get("title")
        if slot["calibration"]:
            duration = slot["minutes"]
            title = "推进：" + slot["title"]
        elif not valid or (selection["budget"]["limit"] is not None and duration > slot["minutes"]):
            duration = slot["minutes"]
            title = "推进：" + slot["title"]
            degraded = True
        else:
            title = str(first["title"])
        created.append(Action(
            user_id=user.id, task_id=slot["task_id"], title=title[:256], minutes=duration,
            date=today, status=ActionStatus.open, auto_planned_on=None if manual else today,
        ))
    if not manual:
        claimed = await db.execute(sqlite_insert(AutoPlanLog).values(
            user_id=user.id, plan_date=today, created_count=len(created)
        ).on_conflict_do_nothing(index_elements=["user_id", "plan_date"]))
        if not claimed.rowcount:
            return {"created": [], "skipped_existing": 0, "degraded": False, "already_ran": True}
    db.add_all(created)
    await db.commit()
    return {
        "created": [
            {"id": a.id, "title": a.title, "minutes": a.minutes, "task_id": a.task_id}
            for a in created
        ],
        "skipped_existing": selection["skipped_existing"],
        "skipped_budget": selection["skipped_budget"],
        "degraded": degraded,
    }
