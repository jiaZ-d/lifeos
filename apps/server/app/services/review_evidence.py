"""Account-scoped evidence for decisions. All numbers are calculated locally."""
import datetime as dt

from fastapi import HTTPException
from sqlalchemy import func, select

from ..models import Action, ActionStatus, Entry, GoalSnapshot, Task
from . import effort, scope
from .progress import Progress, comparison_problem


async def sources(db, uid, goal_id):
    # Project excerpts in SQL. Notes, attachments, encrypted text and unrelated entries are never read.
    candidates = (await db.execute(select(
        Entry.id, Entry.primary_category, Entry.categories, Entry.ai_allowed, Entry.is_private,
        Entry.created_at, Entry.updated_at, func.substr(Entry.title, 1, 80).label("title"),
        func.substr(Entry.content, 1, 240).label("excerpt"),
    ).where(Entry.user_id == uid, Entry.goal_id == goal_id, Entry.is_private.is_(False),
            Entry.ai_allowed.is_(True)).order_by(Entry.updated_at.desc(), Entry.id.desc()).limit(100))).all()
    if not candidates:
        return []
    allowed = await scope.filter_ai_entries(db, uid, candidates)
    return [{"id": row.id, "version": row.updated_at.isoformat(), "date": row.created_at.date().isoformat(),
             "created_at": row.created_at.isoformat(),
             "title": row.title or "", "excerpt": row.excerpt or ""}
            for row in allowed if row.title or row.excerpt][:20]


def chosen(candidates, selection):
    expected = {entry.id: entry.version for entry in selection}
    selected = [entry for entry in candidates if entry["id"] in expected and entry["version"] == expected[entry["id"]]]
    if len(selected) != len(selection):
        raise HTTPException(409, "所选记录已变更、取消授权或不再关联此目标。请重新加载后选择。")
    return selected


def for_model(selected):
    # Only request-local aliases reach the provider. Never trust model-supplied database IDs or links.
    return [{"ref": f"R{i}", "date": e["date"], "title": e["title"], "excerpt": e["excerpt"]}
            for i, e in enumerate(selected, 1)]


def cited(selected, refs):
    if not isinstance(refs, list) or not all(isinstance(k, str) for k in refs):
        return []
    return [entry["id"] for i, entry in enumerate(selected, 1) if f"R{i}" in refs]


def completed_actions(uid, start, through, *, gid=None, action_ids=()):
    ownership = func.coalesce(Task.goal_id, Action.goal_id) == gid if gid is not None else Action.id.in_(action_ids)
    return select(Action.id, Action.title, Action.done_at, Action.actual_minutes, Action.minutes,
                  Action.original_minutes, Action.postpone_count).outerjoin(
        Task, (Action.task_id == Task.id) & (Task.user_id == uid)).where(
        Action.user_id == uid, ownership, Action.status == ActionStatus.done,
        Action.done_at >= start, Action.done_at < through + dt.timedelta(days=1))


def compare(baseline, plan, actual, expected):
    """Compare matching weekdays only. A changed denominator invalidates the difference."""
    result = {"progress_change": None, "gap_change": None, "comparison_gap": None}
    if not plan:
        result["comparison_gap"] = "缺少周末快照"
    elif not baseline:
        result["comparison_gap"] = "缺少上周同日快照"
    elif reason := comparison_problem(baseline.plan, plan):
        result["comparison_gap"] = reason
    else:
        result["progress_change"] = round(actual - baseline.actual, 1)
        if expected is not None and baseline.expected is not None:
            result["gap_change"] = round(result["progress_change"] - (expected - baseline.expected), 1)
    return result


async def week_progress(db, uid, gid, through, today):
    previous = through - dt.timedelta(days=7)
    snapshots = {s.day: s for s in await db.scalars(select(GoalSnapshot).where(
        GoalSnapshot.user_id == uid, GoalSnapshot.goal_id == gid, GoalSnapshot.day.in_([previous, through])))}
    if through == today:
        progress = await Progress.load(db, uid)
        current = next((g for g in await progress.goals(db, uid, today) if g["id"] == gid), None)
        if current:
            return compare(snapshots.get(previous), current, round(current["progress"] * 100, 1), current["expected"])
    last = snapshots.get(through)
    return compare(snapshots.get(previous), last.plan if last else None,
                   last.actual if last else None, last.expected if last else None)


async def week_work(db, uid, intention, start, today):
    """Report effort by work date and completed actions by completion date, independently."""
    through = min(today, start + dt.timedelta(days=6))
    gid, aid = intention["goal_id"], intention["action_id"]
    ids = [s["id"] for s in intention["steps"]]
    minutes = await effort.for_steps(db, uid, start, through, ids)
    for step in intention["steps"]:
        step["effort_minutes"] = minutes.get(step["id"])
        step["completed"] = bool(step["done_at"] and start <= step["done_at"].date() <= through)
    selected = {"completed": sum(s["completed"] for s in intention["steps"]),
                "timed": len(minutes), "total": len(ids)}
    done = completed_actions(uid, start, through, gid=gid, action_ids=ids).subquery()
    paired = done.c.actual_minutes.is_not(None) & (done.c.original_minutes > 0)
    counts = (await db.execute(select(
        func.count().label("completed"), func.count(done.c.actual_minutes).label("timed"),
        func.sum(done.c.actual_minutes).label("actual_minutes"),
        func.count().filter(done.c.postpone_count > 0).label("postponed"),
        func.count().filter(paired).label("paired"),
        func.sum(done.c.original_minutes).filter(paired).label("planned"),
        func.sum(done.c.actual_minutes).filter(paired).label("measured"),
    ).select_from(done))).mappings().one()
    step = await db.scalar(select(Action.title).where(Action.user_id == uid, Action.id == aid)) if aid else None
    return {"through": through, "step": step, **counts, "selected": selected,
            "effort_minutes": sum(minutes.values()) if minutes else None,
            "progress": await week_progress(db, uid, gid, through, today) if gid else None}


async def collect(db, uid, goal, day, rows):
    start = day - dt.timedelta(days=6)
    done = completed_actions(uid, start, day, gid=goal["id"])
    # Count work performed within the window separately from the lifetime
    # totals of items finished in it. Only the latter belong to model facts.
    readings = effort.readings(uid, start, day)
    logged = select(func.sum(readings.c.minutes)).select_from(readings).join(
        Action, Action.id == readings.c.action_id
    ).outerjoin(Task, (Task.id == Action.task_id) & (Task.user_id == uid)).where(
        Action.user_id == uid, func.coalesce(Task.goal_id, Action.goal_id) == goal["id"])
    summary = done.with_only_columns(Action.actual_minutes).subquery()
    count, timed, actual, recorded = (await db.execute(select(
        func.count(), func.count(summary.c.actual_minutes), func.sum(summary.c.actual_minutes),
        logged.scalar_subquery()
    ).select_from(summary))).one()
    examples = (await db.execute(done.order_by(Action.done_at.desc(), Action.id.desc()).limit(5))).all() if count else []
    baseline = next((r for r, _, _ in rows if r.day == day - dt.timedelta(days=7)), None)
    comparison = compare(baseline, goal, round(goal["progress"] * 100, 1), goal["expected"])
    basis = {"from": start.isoformat(), "through": day.isoformat(), "completed": count, "timed": timed,
             "actual_minutes": actual, **comparison}
    return {"facts": basis, "recorded_minutes": recorded,
            "examples": [{"title": e.title, "day": e.done_at.date().isoformat(),
                          "actual_minutes": e.actual_minutes, "planned_minutes": e.minutes} for e in examples],
            "entries": await sources(db, uid, goal["id"])}
