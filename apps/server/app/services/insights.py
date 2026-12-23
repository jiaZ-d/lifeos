"""Summaries of observed outcomes, without attributing causation to suggestions."""
import datetime as dt
from collections import defaultdict

from sqlalchemy import func, select
from sqlalchemy.orm import aliased

from ..models import Action, GoalSnapshot
from . import reviews
from .adaptive import History
from .progress import Progress


def _summary(items):
    finished = [i for i in items if i["result"] == "done"]
    comparable = [i for i in finished if i["change"] is not None]
    return {
        "mature": len(items), "completed": len(finished),
        "comparable": len(comparable), "improved": sum(i["change"] > 0 for i in comparable),
        "unchanged": sum(i["change"] == 0 for i in comparable),
        "declined": sum(i["change"] < 0 for i in comparable),
        "missing": sum(i["reason"] == "missing" for i in finished),
        "changed": sum(i["reason"] == "changed" for i in finished),
        "gap_samples": sum(i["gap_change"] is not None for i in comparable),
        "gap_improved": sum((i["gap_change"] or 0) > 0 for i in comparable),
        "legacy": sum(i["baseline"] == "snapshot" for i in comparable),
    }


async def review_impact(db, uid, today):
    since = today - dt.timedelta(days=89)
    after = aliased(GoalSnapshot)
    rows = await db.execute(select(GoalSnapshot, Action.status, Action.done_at, after)
        .outerjoin(Action, (Action.id == GoalSnapshot.action_id) & (Action.user_id == uid))
        .outerjoin(after, (after.user_id == uid) & (after.goal_id == GoalSnapshot.goal_id)
                   & (after.day == func.date(GoalSnapshot.day, "+7 days")))
        .where(GoalSnapshot.user_id == uid, GoalSnapshot.day.between(since, today),
               GoalSnapshot.decision == "accepted"))
    pending = 0
    items = []
    groups = {"source": defaultdict(list), "tracking": defaultdict(list)}
    for row, status, done_at, observation in rows:
        if row.day + dt.timedelta(days=7) > today:
            pending += 1
            continue
        item = reviews.outcome(row, status, done_at, observation)
        items.append(item)
        for key, group in groups.items():
            group[item[key]].append(item)
    report = {key: {name: _summary(group[name]) for name in sorted(group)} for key, group in groups.items()}

    evidence = await History.load(db, uid, today)
    progress = await Progress.load(db, uid)
    goals = {g["id"]: g for g in await progress.goals(db, uid, today)}
    flat = await evidence.flat_goals(db, uid, goals, today)
    focus = [{"id": gid, "title": goals[gid]["title"], **info} for gid, info in flat.items()]
    return {**report, "since": since, "today": today, "pending": pending, "total": _summary(items),
            "focus": sorted(focus, key=lambda g: g["minutes"], reverse=True)}
