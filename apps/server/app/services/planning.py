"""One-off planning and opt-in scheduling of existing weekly tasks."""
from __future__ import annotations

import asyncio
import datetime as dt
import math
from statistics import median
from weakref import WeakValueDictionary

from sqlalchemy import case, func, select, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import (Action, ActionStatus, AutoPlanLog, FocusTimer, Goal, GoalAutoPlan,
                      GoalStatus, Granularity, Task, TaskStatus, User, WeekFocus)
from .adaptive import History
from .plan_receipts import version
from .progress import Progress

AUTO_PLAN_TIME = dt.time(2)
AUTO_OPEN_LIMIT = 3
POSTPONE_LIMIT = 3
_plan_locks: WeakValueDictionary[int, asyncio.Lock] = WeakValueDictionary()


def scheduled_ids(uid, start, end):
    """Match either part of a split without scanning every action for this account."""
    return select(Action.id).where(Action.user_id == uid, Action.date.between(start, end)).union_all(
        select(Action.id).where(Action.user_id == uid, Action.reserve_date.between(start, end)))


async def day_loads(db, uid, start, end, *, exclude=None):
    """Count outstanding estimates and reservations once for each local date."""
    query = select(Action.date, Action.minutes, Action.reserve_date, Action.reserve_minutes).where(
        Action.id.in_(scheduled_ids(uid, start, end)), Action.status.in_([ActionStatus.open, ActionStatus.done]))
    if exclude is not None:
        query = query.where(Action.id != exclude)
    used = {start + dt.timedelta(days=i): 0 for i in range((end - start).days + 1)}
    for day, minutes, later, reserved in await db.execute(query):
        if day in used:
            used[day] += minutes
        if later in used:
            used[later] += reserved or 0
    limit = await db.scalar(select(User.daily_budget).where(User.id == uid))
    return limit, used


def _active_grants():
    return select(GoalAutoPlan.goal_id).join(Goal, Goal.id == GoalAutoPlan.goal_id).where(
        Goal.user_id == GoalAutoPlan.user_id, Goal.status == GoalStatus.active)


async def authorized_goal_ids(db: AsyncSession, uid: int, *, effective_on: dt.date | None = None) -> set[int]:
    """By default include permissions that have been confirmed but start tomorrow."""
    query = _active_grants().where(GoalAutoPlan.user_id == uid)
    if effective_on is not None:
        query = query.where(GoalAutoPlan.starts_on <= effective_on)
    return set(await db.scalars(query))


def _eligible_goals(day: dt.date):
    """Shared prefilter and personal priorities, rechecked under the writer lock."""
    uid, gid = GoalAutoPlan.user_id, GoalAutoPlan.goal_id
    pending = select(Task.id).where(Task.user_id == uid, Task.goal_id == gid,
                                    Task.granularity == Granularity.week, Task.status != TaskStatus.done)
    # Direct goal actions and actions from any level of its task tree count equally.
    # Never override an existing commitment, a wait, or a pending user decision.
    linked = select(Action.id).outerjoin(Task, (Task.id == Action.task_id) & (Task.user_id == Action.user_id)).where(
        Action.user_id == uid, (Action.goal_id == gid) | (Task.goal_id == gid))
    # Keep the two lookups on the date and status indexes, away from completed history.
    booked = linked.where(Action.date == day)
    unfinished = linked.where(Action.status.in_([ActionStatus.open, ActionStatus.waiting, ActionStatus.debt]))
    busy = select(Action.id).where(
        Action.user_id == uid, Action.date == day, Action.status == ActionStatus.open
    ).offset(AUTO_OPEN_LIMIT - 1).limit(1)
    monday = day - dt.timedelta(days=day.weekday())
    weekly = (WeekFocus.user_id == uid) & (WeekFocus.goal_id == gid) & (WeekFocus.week_start == monday)
    priority = case((WeekFocus.id.is_not(None), 0), (Goal.priority_month == day.replace(day=1), 1), else_=2)
    # An unmatched focus also has a NULL finished_at. Only the delivered goal rests this week.
    return _active_grants().outerjoin(WeekFocus, weekly).add_columns(priority).where(
        GoalAutoPlan.starts_on <= day, WeekFocus.finished_at.is_(None), ~busy.exists(),
        pending.exists(), ~booked.exists(), ~unfinished.exists())


def plan_candidates(day: dt.date):
    logged = select(AutoPlanLog.id).where(
        AutoPlanLog.user_id == User.id, AutoPlanLog.plan_date == day
    ).exists()
    eligible = _eligible_goals(day).with_only_columns(GoalAutoPlan.user_id)
    overdue = select(Action.id).where(
        Action.user_id == User.id, Action.status == ActionStatus.open, Action.date < day
    ).exists()
    return select(User.id).where(overdue | (~logged & User.id.in_(eligible)))


async def rollover(db: AsyncSession, user: User, day: dt.date | None = None) -> int:
    """Lazy rollover (P0-6): yesterday-and-older open actions -> +1 day;
    Three passive rollovers send the action to debt. Deliberate moves do not."""
    today = day or dt.date.today()
    moved = 0
    # The status index usually contains far fewer open actions than the whole
    # history preceding today. Limit the date check to that set of IDs.
    pending = select(Action.id).where(Action.user_id == user.id, Action.status == ActionStatus.open)
    overdue = (await db.scalars(select(Action).where(Action.id.in_(pending), Action.date < today))).all()
    running = await db.scalar(select(FocusTimer.action_id).where(FocusTimer.user_id == user.id)) if overdue else None
    for a in overdue:
        # No confirmation means no assumed work. Restore the whole outstanding estimate.
        a.clear_reservation(merge=True)
        a.date = today
        moved += 1
        if a.id == running:
            continue
        a.postpone_count += 1
        a.rollover_count += 1
        if a.rollover_count >= POSTPONE_LIMIT:
            a.status = ActionStatus.debt
    if moved:
        await db.commit()
    return moved


async def claim_day(db: AsyncSession, user_id: int, day: dt.date, count: int) -> bool:
    """Claim the day's automatic pass in the same transaction as the chosen actions."""
    claimed = await db.execute(sqlite_insert(AutoPlanLog).values(
        user_id=user_id, plan_date=day, created_count=count
    ).on_conflict_do_nothing(index_elements=["user_id", "plan_date"]))
    return bool(claimed.rowcount)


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


async def preview(db: AsyncSession, user_id: int, day: dt.date, *, auto_priorities: dict[int, int] | None = None) -> dict:
    actions = (await db.execute(select(Action.task_id, Action.minutes, Action.status).where(
        Action.user_id == user_id, Action.date == day))).all()
    existing = {a.task_id for a in actions if a.task_id is not None}
    # Respect future bookings, including manually confirmed weekly plans.
    reserved = set(await db.scalars(select(Action.task_id).where(
        Action.user_id == user_id, Action.task_id.is_not(None),
        ((Action.date > day) & (Action.status == ActionStatus.open)) | (Action.status == ActionStatus.waiting))))
    limit = await db.scalar(select(User.daily_budget).where(User.id == user_id))
    budget = budget_summary(limit, actions)
    remaining = budget["remaining"]
    plan = await Progress.load(db, user_id)
    goals = {g["id"]: g for g in await plan.goals(db, user_id, day, versions=auto_priorities is None)}
    candidates = ranked_tasks(plan, goals)
    if auto_priorities is not None:
        candidates = [t for t in candidates if t.granularity == Granularity.week and t.goal_id in auto_priorities]
        # Stable ordering preserves task rank within each priority. Budget checks still apply below.
        candidates.sort(key=lambda t: auto_priorities[t.goal_id])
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
        goal = goals.get(t.goal_id, {})
        selected.append({"calibration": calibration, "task_id": t.id, "title": t.title, "minutes": minutes,
                         "goal_title": goal.get("title"), "goal_version": goal.get("version"),
                         "task_version": version(t), "reason": " · ".join(reasons)})
        if auto_priorities is not None or len(selected) == 5:
            break
    return {"budget": budget, "candidates": selected, "has_tasks": bool(candidates),
            "skipped_existing": len(existing), "skipped_budget": skipped}


async def suggestions_for(db: AsyncSession, slots: list[dict]) -> dict:
    """Only uncalibrated task names, without their goal, dates, history or notes."""
    from . import llm

    suggestions = {}
    for slot in slots:
        if slot["calibration"]:
            continue
        try:
            actions = await llm.generate_actions(db, slot["title"], None)
        except llm.LLMUnavailable:
            continue
        if actions and isinstance(actions[0], dict):
            suggestions[(slot["task_id"], slot["title"])] = actions[0]
    return suggestions


def proposed_action(slot, budget, suggestions):
    first = suggestions.get((slot["task_id"], slot["title"]), {})
    duration, title = first.get("minutes"), first.get("title")
    if (not slot["calibration"] and isinstance(title, str) and title.strip()
            and type(duration) is int and 0 < duration <= 240
            and (budget["limit"] is None or duration <= slot["minutes"])):
        return title.strip()[:256], duration, "ai"
    return ("推进：" + slot["title"])[:256], slot["minutes"], "rules"


async def _plan_actions(db: AsyncSession, user: User, manual: bool, today: dt.date) -> dict:

    empty = {"created": [], "skipped_existing": 0, "degraded": False}
    await rollover(db, user, today)
    if not manual and await db.scalar(select(AutoPlanLog.id).where(
            AutoPlanLog.user_id == user.id, AutoPlanLog.plan_date == today)):
        return {**empty, "already_ran": True}

    eligible = _eligible_goals(today).where(GoalAutoPlan.user_id == user.id)
    candidates = (select(Task.id).where(Task.user_id == user.id, Task.status != TaskStatus.done)
                  if manual else eligible)
    if not await db.scalar(candidates.limit(1)):
        return empty

    suggestions = {}
    if manual:
        # Don't hold a SQLite write lock while awaiting the model.
        initial = await preview(db, user.id, today)
        suggestions = await suggestions_for(db, initial["candidates"])
        db.expire_all()
        await db.refresh(user)

    # Recheck available minutes and duplicates under the same write transaction.
    await db.execute(update(User).where(User.id == user.id).values(daily_budget=User.daily_budget))
    auto_priorities = None
    if not manual:
        auto_priorities = dict((await db.execute(eligible)).all())
        if not auto_priorities:
            await db.commit()
            return empty
    selection = await preview(db, user.id, today, auto_priorities=auto_priorities)
    if not selection["has_tasks"] or (not manual and not selection["candidates"]):
        await db.commit()
        return empty
    created = []
    degraded = False
    for slot in selection["candidates"]:
        title, duration, origin = proposed_action(slot, selection["budget"], suggestions)
        degraded |= origin == "rules" and not slot["calibration"]
        created.append(Action(
            user_id=user.id, task_id=slot["task_id"], title=title[:256], minutes=duration,
            date=today, status=ActionStatus.open, auto_planned_on=None if manual else today, session_only=True,
        ))
    if not manual and not await claim_day(db, user.id, today, len(created)):
        await db.commit()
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
