"""Daily goal observations. Never reconstruct past progress using today's task tree."""
import datetime as dt
from collections import defaultdict

from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert

from ..models import GoalSnapshot
from .progress import comparison_problem


def plan_fields(goal, *, for_model=False):
    fields = {key: goal[key] for key in (
        "title", "start_date", "deadline", "tracking", "target", "current_value", "unit",
        "task_count", "direct_total", "direct_done", "status",
    )}
    if not for_model and goal.get("plan_version"):
        fields["plan_version"] = goal["plan_version"]
    return fields


def matches(row, goal):
    return (row is not None and row.actual == round(goal["progress"] * 100, 1)
            and row.expected == goal["expected"] and row.plan == plan_fields(goal))


async def capture(db, user_id, goals, day, *, scheduled=False):
    if day != dt.date.today():
        return
    values = []
    for goal in goals:
        if goal["status"] not in ("active", "done"):
            continue
        values.append(dict(user_id=user_id, goal_id=goal["id"], day=day,
                           actual=round(goal["progress"] * 100, 1), expected=goal["expected"],
                           plan=plan_fields(goal), scheduled=scheduled))
    if values:
        stmt = insert(GoalSnapshot)
        await db.execute(stmt.on_conflict_do_update(
            index_elements=["user_id", "goal_id", "day"],
            set_={"actual": stmt.excluded.actual, "expected": stmt.excluded.expected,
                  "plan": stmt.excluded.plan, "scheduled": True if scheduled else GoalSnapshot.scheduled},
        ), values)


async def past_goals(db, user_id, day):
    rows = await db.scalars(select(GoalSnapshot).where(
        GoalSnapshot.user_id == user_id, GoalSnapshot.day == day))
    return [{**r.plan, "progress": r.actual / 100, "expected": r.expected} for r in rows]


def local_step(goal):
    if goal["next_task"]:
        return f"推进：{goal['next_task']}"[:256]
    if goal["tracking"] == "numeric":
        remaining = max(0, goal["target"] - goal["current_value"])
        return f"{goal['title']}：完成下一步并更新进度（还差 {remaining:g}{goal['unit'] or ''}）"[:256]
    if goal["tracking"] == "habit":
        return f"完成一次「{goal['title']}」打卡"[:256]
    return f"为「{goal['title']}」列出并执行下一步"[:256]


def decision_context(goal, source):
    """Preserve the starting point even if that day's snapshot is edited again."""
    return {"source": source, "actual": round(goal["progress"] * 100, 1),
            "expected": goal["expected"], "plan": plan_fields(goal)}


def follow_up(rows, today):
    """Seven local calendar days for completion, exactly D+7 for comparison."""
    by_day = {row.day: row for row, _, _ in rows}
    outcomes = []
    pending = completed = 0
    for row, status, done_at in reversed(rows):
        if row.decision != "accepted":
            continue
        end = row.day + dt.timedelta(days=7)
        if end > today:
            pending += 1
            continue
        item = outcome(row, status, done_at, by_day.get(end))
        completed += item["result"] == "done"
        outcomes.append(item)
    return {"items": outcomes, "pending": pending, "completed": completed,
            "rate": round(100 * completed / len(outcomes), 1) if outcomes else None}


async def recent_observations(db, uid, goals, today):
    """Keep flat-progress hints in sync with the review's definition of a goal."""
    history = defaultdict(list)
    for gid, value, plan in await db.execute(select(
            GoalSnapshot.goal_id, GoalSnapshot.actual, GoalSnapshot.plan).where(
            GoalSnapshot.user_id == uid, GoalSnapshot.day >= today - dt.timedelta(days=7),
            GoalSnapshot.day < today)):
        # Percentage-only legacy observations still support the unchanged-value hint.
        if gid in goals and (not plan or not comparison_problem(plan, goals[gid])):
            history[gid].append(value)
    return history


def stalled(goal, observations):
    """Missing days and habit resets are not evidence of inactivity."""
    return (goal["tracking"] != "habit" and goal["status"] == "active"
            and goal["progress"] < 1 and len(observations) == 7
            and all(n == round(goal["progress"] * 100, 1) for n in observations))


def outcome(row, status, done_at, after):
    """Compare one accepted decision with its exact D+7 observation."""
    end = row.day + dt.timedelta(days=7)
    if status is None:
        result = "deleted"
    elif status == "done" and done_at:
        result = "done" if row.day <= done_at.date() < end else "late"
    else:
        result = "unknown" if status == "done" else "unfinished"
    context = row.decision_context or {}
    # A new checklist item changes the denominator. Compare the resulting
    # plan to D+7, keeping the actual pre-decision observation for the record.
    start = context.get("after_add", context)
    plan = start.get("plan", row.plan)
    actual = start.get("actual", row.actual)
    expected = start.get("expected", row.expected)
    item = {"day": row.day, "end": end, "title": row.suggestion,
            "source": context.get("source", "unknown"),
            "baseline": "after_add" if "after_add" in context else "decision" if start else "snapshot",
            "result": result, "change": None, "gap_change": None, "reason": None}
    if not after:
        item["reason"] = "missing"
    elif comparison_problem(plan, after.plan):
        item["reason"] = "changed"
    else:
        item["change"] = round(after.actual - actual, 1)
        if expected is not None and after.expected is not None:
            item["gap_change"] = round(item["change"] - (after.expected - expected), 1)
    item["tracking"] = plan.get("tracking", "unknown")
    return item
