"""Daily goal observations. Never reconstruct past progress using today's task tree."""
import datetime as dt

from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert

from ..models import GoalSnapshot


def plan_fields(goal):
    return {key: goal[key] for key in (
        "title", "start_date", "deadline", "tracking", "target", "current_value", "unit",
        "task_count", "direct_total", "direct_done", "status",
    )}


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
        return f"用 15 分钟推进：{goal['next_task']}"[:256]
    if goal["tracking"] == "numeric":
        remaining = max(0, goal["target"] - goal["current_value"])
        return f"{goal['title']}：完成下一步并更新进度（还差 {remaining:g}{goal['unit'] or ''}）"[:256]
    if goal["tracking"] == "habit":
        return f"完成一次「{goal['title']}」打卡"[:256]
    return f"为「{goal['title']}」列出下一步并执行 15 分钟"[:256]
