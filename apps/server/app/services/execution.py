"""Local execution review. Completion and original due dates define separate cohorts."""
import datetime as dt
from collections import defaultdict

from sqlalchemy import func, select

from ..models import Action, ActionStatus, GoalSnapshot, Task
from . import effort
from .progress import Progress, comparison_problem

PAGE_SIZE = 10


async def _schedule(db, uid, since, today):
    # Leave the current day open. A moved or abandoned action still belonged to its first plan.
    done = Action.status == ActionStatus.done
    day = func.date(Action.done_at)
    row = (await db.execute(select(
        func.count().label("due"),
        func.count().filter(done, day <= Action.original_date).label("on_time"),
        func.count().filter(done, day > Action.original_date).label("late"),
        func.count().filter(Action.status.in_([ActionStatus.open, ActionStatus.debt, ActionStatus.waiting])).label("unfinished"),
        func.count().filter(Action.status == ActionStatus.given_up).label("given_up"),
        func.count().filter(done, Action.done_at.is_(None)).label("unknown"),
    ).where(Action.user_id == uid, Action.original_date >= since, Action.original_date < today))).one()
    return dict(row._mapping)


async def _habits(db, uid, goals, today):
    habits = [g for g in goals if g["tracking"] == "habit" and g["status"] == "active"]
    if not habits:
        return []
    end = today - dt.timedelta(days=today.weekday())
    start = end - dt.timedelta(weeks=8)
    days = defaultdict(lambda: [0] * 8)
    rows = await db.execute(select(
        func.coalesce(Task.goal_id, Action.goal_id), func.date(Action.done_at)
    ).outerjoin(Task, (Task.id == Action.task_id) & (Task.user_id == uid)).where(
        Action.user_id == uid, Action.status == ActionStatus.done,
        Action.done_at >= start, Action.done_at < end,
        func.coalesce(Task.goal_id, Action.goal_id).in_([g["id"] for g in habits]),
    ).distinct())
    for gid, date in rows:
        days[gid][(dt.date.fromisoformat(date) - start).days // 7] += 1
    result = []
    for g in habits:
        created = dt.date.fromisoformat(g["start_date"])
        weeks = [count if start + dt.timedelta(weeks=i) >= created else None
                 for i, count in enumerate(days[g["id"]])]
        change = None if None in weeks else (sum(weeks[4:]) - sum(weeks[:4])) / 4
        result.append({"id": g["id"], "title": g["title"], "weeks": weeks, "start": start,
                       "end": end - dt.timedelta(days=1), "change": change})
    return result


def _comparison(goal, snapshot):
    result = {"progress": round(goal["progress"] * 100, 1), "gap": goal["gap"],
              "status": goal["status"], "change": None, "reason": None}
    if goal["tracking"] == "habit":
        result["reason"] = "weekly"
    elif snapshot is None:
        result["reason"] = "missing"
    elif comparison_problem(snapshot.plan, goal):
        result["reason"] = "changed"
    else:
        result["change"] = round(result["progress"] - snapshot.actual, 1)
    return result


async def execution_review(db, uid, today, days, page):
    since = today - dt.timedelta(days=days - 1)
    baseline = since - dt.timedelta(days=1)
    plan = await Progress.load(db, uid)
    goals = await plan.goals(db, uid, today)
    snapshots = {s.goal_id: s for s in await db.scalars(select(GoalSnapshot).where(
        GoalSnapshot.user_id == uid, GoalSnapshot.day == baseline))}
    completed = (Action.user_id == uid, Action.status == ActionStatus.done,
                 Action.done_at >= since, Action.done_at < today + dt.timedelta(days=1))
    paired = (Action.original_minutes > 0) & Action.actual_minutes.is_not(None)
    gid = func.coalesce(Task.goal_id, Action.goal_id)
    rows = await db.execute(select(
        gid, func.count(), func.count(Action.actual_minutes), func.sum(Action.actual_minutes),
        func.count().filter(paired), func.sum(Action.original_minutes).filter(paired),
        func.sum(Action.actual_minutes).filter(paired),
    ).outerjoin(Task, (Task.id == Action.task_id) & (Task.user_id == uid))
      .where(*completed).group_by(gid))
    totals = {"done": 0, "recorded": 0, "minutes": 0, "paired": 0, "estimated": 0, "measured": 0}
    by_goal = {}
    for goal_id, done, recorded, minutes, count, estimated, measured in rows:
        by_goal[goal_id] = {"done": done, "recorded": recorded, "minutes": minutes}
        totals["done"] += done
        totals["recorded"] += recorded
        totals["minutes"] += minutes or 0
        totals["paired"] += count
        totals["estimated"] += estimated or 0
        totals["measured"] += measured or 0
    if not totals["recorded"]:
        totals["minutes"] = None
    totals["bias"] = (round(100 * (totals["measured"] - totals["estimated"]) / totals["estimated"], 1)
                      if totals["paired"] else None)

    allocation = []
    for g in goals:
        if g["id"] not in by_goal and g["status"] != "active":
            continue
        allocation.append({"id": g["id"], "title": g["title"], **_comparison(g, snapshots.get(g["id"])),
                           **by_goal.get(g["id"], {"done": 0, "recorded": 0, "minutes": None})})
    if None in by_goal:
        allocation.append({"id": None, "title": "未关联目标", **by_goal[None]})
    allocation.sort(key=lambda g: (g["minutes"] or 0, g["done"]), reverse=True)

    pages = max(1, (totals["done"] + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(page, pages)
    items = await db.execute(select(
        Action.id, Action.title, Action.done_at, Action.original_minutes, Action.actual_minutes,
        Action.recorded_minutes.label("recorded_minutes"),
    ).where(*completed).order_by(Action.done_at.desc(), Action.id.desc())
      .limit(PAGE_SIZE).offset((page - 1) * PAGE_SIZE))
    return {"since": since, "today": today, "baseline": baseline, "totals": totals,
            "effort_minutes": await effort.total(db, uid, since, today),
            "schedule": await _schedule(db, uid, since, today), "goals": allocation,
            "habits": await _habits(db, uid, goals, today),
            "items": [dict(row._mapping) for row in items], "page": page, "pages": pages}
