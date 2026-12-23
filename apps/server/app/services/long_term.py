"""Calendar reviews built from recorded completion times and exact boundary observations."""
import datetime as dt
from collections import defaultdict

from sqlalchemy import func, select

from ..models import Action, ActionStatus, GoalSnapshot, Task, User
from .adaptive import History
from .planning import budget_summary, recommended_load
from .progress import Progress
from .reviews import plan_fields


def periods(today, unit):
    width, count = (1, 6) if unit == "month" else (3, 4)
    current = today.year * 12 + (today.month - 1) // width * width
    end = today
    for offset in range(count):
        year, month = divmod(current - offset * width, 12)
        start = dt.date(year, month + 1, 1)
        yield start, end
        end = start - dt.timedelta(days=1)


def _metrics():
    return {"done": 0, "logged": 0, "minutes": 0, "delayed": 0, "paired": 0, "estimated": 0, "measured": 0}


def _accuracy():
    return {"samples": 0, "base": 0, "suggested": 0, "confirmed": 0}


def _comparison(before, after):
    if after and after[1].get("tracking") == "habit":
        return None, "habit"
    if not before or not after:
        return None, "missing"
    keys = ["tracking", "unit", "target", "deadline"]
    if after[1].get("tracking") == "plan":
        keys += ["task_count"]
        if not after[1].get("task_count"):
            keys += ["direct_total"]
    if any(before[1].get(k) != after[1].get(k) for k in keys):
        return None, "changed"
    return round(after[0] - before[0], 1), None


async def _completed(db, uid, windows):
    # Group before transferring to Python. Completion-date windows do not overlap.
    gid = func.coalesce(Task.goal_id, Action.goal_id)
    month = func.substr(Action.done_at, 1, 7)
    paired = (Action.original_minutes > 0) & (Action.actual_minutes > 0)
    week = (paired & Action.week_start.is_not(None)
            & (Action.week_base_minutes > 0) & (Action.week_suggested_minutes > 0))

    def error(column):
        return func.sum(func.abs(column - Action.actual_minutes)).filter(week)

    rows = await db.execute(select(
        gid.label("gid"), month.label("month"), func.count().label("done"),
        func.count(Action.actual_minutes).label("logged"), func.sum(Action.actual_minutes).label("minutes"),
        func.count().filter(Action.postpone_count >= 2).label("delayed"), func.count().filter(paired).label("paired"),
        func.sum(Action.original_minutes).filter(paired).label("estimated"),
        func.sum(Action.actual_minutes).filter(paired).label("measured"), func.count().filter(week).label("samples"),
        error(Action.week_base_minutes).label("base"), error(Action.week_suggested_minutes).label("suggested"),
        error(Action.original_minutes).label("confirmed"),
    ).select_from(Action).outerjoin(Task, (Task.id == Action.task_id) & (Task.user_id == uid)).where(
        Action.user_id == uid, Action.status == ActionStatus.done,
        Action.done_at >= windows[-1][0], Action.done_at < windows[0][1] + dt.timedelta(days=1)
    ).group_by(gid, month))
    buckets = [(defaultdict(_metrics), _accuracy()) for _ in windows]
    for row in rows.mappings():
        first = dt.date.fromisoformat(row["month"] + "-01")
        index = next(i for i, (start, end) in enumerate(windows) if start <= first <= end)
        counts, errors = buckets[index]
        for target in (counts[row["gid"]], errors):
            for field in target:
                target[field] += row[field] or 0
    return buckets


def _period(start, end, observations, bucket, titles):
    counts, errors = bucket
    samples = errors.pop("samples")
    accuracy = {"samples": samples, "mae": {key: round(n / samples, 1) if samples else None
                                            for key, n in errors.items()}}
    before, after = observations[start - dt.timedelta(days=1)], observations[end]
    details = []
    totals = _metrics()
    achieved = observed = 0
    for gid in counts.keys() | after.keys():
        stats = counts[gid]
        for key in totals:
            totals[key] += stats[key]
        final = after.get(gid)
        change, reason = _comparison(before.get(gid), final)
        if final and reason != "habit":
            observed += 1
            achieved += int(final[0] >= 100)
        title = final[1].get("title") if final else None
        signals = []
        if change is not None and change < 1 and final[0] < 100 and stats["minutes"] >= 120 and stats["logged"] >= 3:
            signals.append("flat")
        if stats["paired"] >= 3 and stats["measured"] >= stats["estimated"] * 1.5:
            signals.append("underestimated")
        if stats["delayed"] >= 2:
            signals.append("delayed")
        details.append({"id": gid, "title": title or titles.get(gid, "未关联目标"),
                        "end_progress": final[0] if final and reason != "habit" else None,
                        "change": change, "reason": reason, "signals": signals, **stats})
    details.sort(key=lambda item: (-len(item["signals"]), -item["minutes"], -item["done"], item["id"] or 0))
    return {"start": start, "end": end, "achieved": achieved, "observed": observed,
            "goals": details, "accuracy": accuracy, **totals}


async def _today(db, uid, today, goals):
    limit = await db.scalar(select(User.daily_budget).where(User.id == uid))
    history = await History.load(db, uid, today)
    weekday = history.weekday(today.weekday(), None)
    typical = weekday["minutes"]
    basis, days = "weekday", weekday["recorded"]
    if typical is None:
        load = await recommended_load(db, uid, today)
        typical, basis, days = load["minutes"], load["basis"], load["timed_days"]
    capacity = min((n for n in (limit, typical) if n is not None), default=None)
    today_rows = (await db.execute(select(
        Action.minutes, Action.status, func.coalesce(Task.goal_id, Action.goal_id).label("goal_id")
    ).select_from(Action).outerjoin(Task, (Task.id == Action.task_id) & (Task.user_id == uid)).where(
        Action.user_id == uid, Action.date == today))).all()
    budget = budget_summary(capacity, today_rows)
    remaining = budget["remaining"]
    # Existing commitments already occupy time. Only distribute unreserved minutes.
    delayed = (await db.execute(select(
        Action.id, Action.title, Action.postpone_count, Action.minutes, Action.date,
        func.coalesce(Task.goal_id, Action.goal_id).label("goal_id")
    ).select_from(Action).outerjoin(Task, (Task.id == Action.task_id) & (Task.user_id == uid)).where(
        Action.user_id == uid, Action.postpone_count >= 2, Action.status.in_([ActionStatus.open, ActionStatus.debt])
    ).order_by(Action.postpone_count.desc(), Action.date, Action.id).limit(3))).mappings().all()
    booked = {a.goal_id for a in today_rows if a.status in (ActionStatus.open, ActionStatus.done)}
    candidates = [g for g in goals if g["status"] == "active" and g["progress"] < 1 and g["id"] not in booked]
    candidates.sort(key=lambda g: (g["gap"] or 0, g["deadline"] or "9999", g["id"]))
    suggestions = []
    if remaining and not budget["untimed"]:
        for g in candidates:
            if remaining < 5 or len(suggestions) == 3:
                break
            if (g["gap"] or 0) >= 0 and g["id"] not in history.sessions:
                continue
            minutes, sample = history.duration(g["id"], 15)
            minutes = min(remaining, minutes)
            suggestions.append({"id": g["id"], "title": g["title"], "minutes": minutes,
                                "gap": g["gap"], "days": sample["days"] if sample else 0})
            remaining -= minutes
    return {"date": today, "limit": limit, "typical": typical, "basis": basis, "days": days,
            "budget": budget, "delayed": [dict(a) for a in delayed], "suggestions": suggestions}


async def review(db, uid, today, unit):
    windows = list(periods(today, unit))
    progress = await Progress.load(db, uid)
    goals = await progress.goals(db, uid, today)
    titles = {g["id"]: g["title"] for g in goals}
    boundaries = [start - dt.timedelta(days=1) for start, _ in windows]
    observations = defaultdict(dict)
    for day, gid, actual, plan in await db.execute(select(
            GoalSnapshot.day, GoalSnapshot.goal_id, GoalSnapshot.actual, GoalSnapshot.plan).where(
                GoalSnapshot.user_id == uid, GoalSnapshot.day.in_(boundaries))):
        if gid in titles:
            observations[day][gid] = (actual, plan)
    for g in goals:
        if g["status"] in ("active", "done"):
            observations[today][g["id"]] = (round(g["progress"] * 100, 1), plan_fields(g))
    completed = await _completed(db, uid, windows)
    return {"periods": [_period(start, end, observations, completed[i], titles)
                        for i, (start, end) in enumerate(windows)],
            "today": await _today(db, uid, today, goals)}
