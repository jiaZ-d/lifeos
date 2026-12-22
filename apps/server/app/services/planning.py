"""Shared planning for scheduled runs, lazy catch-up and manual generation."""
from __future__ import annotations

import asyncio
import datetime as dt
from weakref import WeakValueDictionary

from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import Action, ActionStatus, AutoPlanLog, Granularity, Task, TaskStatus, User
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


async def _plan_actions(db: AsyncSession, user: User, manual: bool, today: dt.date) -> dict:
    from . import llm as llm_svc

    if not manual:
        logged = (
            await db.execute(
                select(AutoPlanLog).where(
                    AutoPlanLog.user_id == user.id, AutoPlanLog.plan_date == today
                )
            )
        ).scalar_one_or_none()
        if logged:
            return {"created": [], "skipped_existing": 0, "degraded": False, "already_ran": True}

    await rollover(db, user, today)

    if not await db.scalar(select(Task.id).where(
        Task.user_id == user.id, Task.status != TaskStatus.done
    ).limit(1)):
        return {"created": [], "skipped_existing": 0, "degraded": False}

    plan = await Progress.load(db, user.id)
    goals = {g["id"]: g for g in await plan.goals(db, user.id, today)}
    tasks = list(plan.actionable_tasks(goals))
    if not tasks:
        return {"created": [], "skipped_existing": 0, "degraded": False}
    tasks_with_action_today = set((await db.scalars(select(Action.task_id).where(
        Action.user_id == user.id, Action.date == today, Action.task_id.is_not(None)
    ))).all())

    # preference: week -> month -> year, doing before backlog, nearer due first
    rank = {Granularity.week: 0, Granularity.month: 1, Granularity.year: 2}
    candidates = sorted(
        [t for t in tasks if t.id not in tasks_with_action_today],
        key=lambda t: (
            rank[t.granularity],
            0 if plan.task(t)[1] == TaskStatus.doing else 1,
            t.due_date.date() if t.due_date else dt.date.max,
            t.priority, t.id,
        ),
    )[:5]

    created = []
    degraded = False
    for t in candidates:
        acts = []
        if manual:
            try:
                acts = await llm_svc.generate_actions(db, t.title, None)
            except llm_svc.LLMUnavailable:
                degraded = True
        else:
            degraded = True
        first = acts[0] if acts and isinstance(acts[0], dict) else {}
        duration = first.get("minutes")
        a = Action(
            user_id=user.id, task_id=t.id,
            title=str(first.get("title") or f"推进：{t.title}")[:256],
            minutes=duration if isinstance(duration, int) and 0 <= duration <= 240 else 30,
            date=today, status=ActionStatus.open, auto_planned_on=None if manual else today,
        )
        created.append(a)
    if not manual:
        claimed = await db.execute(sqlite_insert(AutoPlanLog).values(
            user_id=user.id, plan_date=today, created_count=len(created)
        ).on_conflict_do_nothing(index_elements=["user_id", "plan_date"]))
        if not claimed.rowcount:
            return {"created": [], "skipped_existing": 0, "degraded": False, "already_ran": True}
    db.add_all(created)
    if created or not manual:
        await db.commit()
    return {
        "created": [
            {"id": a.id, "title": a.title, "minutes": a.minutes, "task_id": a.task_id}
            for a in created
        ],
        "skipped_existing": len(tasks_with_action_today),
        "degraded": degraded,
    }
