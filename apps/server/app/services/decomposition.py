"""Generate structured proposals without writing any tasks or actions."""
import datetime as dt

from ..models import Action, Goal, Granularity, Task
from . import llm


def _fallback_month_plan(months: int) -> list[dict]:
    """Progressive monthly plan (foundation -> advancement -> sprint) without LLM."""
    phases = []
    for i in range(1, months + 1):
        pct = round(i / months * 100)
        if i == 1:
            stage = "打基础:了解全貌、准备资源、建立习惯"
        elif i / months < 0.34:
            stage = "基础期:完成入门内容,建立节奏"
        elif i / months < 0.75:
            stage = "进阶期:加大投入,攻克核心难点"
        else:
            stage = "冲刺期:强化实战、查漏补缺、验收成果"
        hours = 6 + round(i / months * 12)
        phases.append({
            "month_offset": i,
            "title": f"第{i}月:{stage},累计进度约 {pct}%",
            "priority": 1 if i / months >= 0.75 else 2,
            "estimate_hours": hours,
        })
    return phases


def _months(task, today):
    due = task.due_date or today.replace(month=12, day=1)
    return max(1, min(12, (due.year - today.year) * 12 + due.month - today.month + 1))


async def propose(db, source, goal, kind, today, *, local=False, profile=None):
    """Use the same normalized output for the new preview and the legacy split."""
    goal_title = goal.title if goal else source.title
    cached = False
    items = None
    if not local:
        try:
            if kind == "action":
                items, cached = await llm.generate_action_batch(db, source.title, "")
            elif kind == "month":
                items, cached = await llm.generate_month_batch(
                    db, goal_title, source.title, _months(source, today), profile or "")
            else:
                items, cached = await llm.generate_task_batch(
                    db, goal_title, (source.description or "") if kind == "year" else "",
                    kind, profile or "", parent_context=source.title if kind == "week" else None)
        except llm.LLMUnavailable:
            pass
    if items is None:
        if kind == "action":
            items = llm.fallback_actions(source.title)
        elif kind == "month":
            items = _fallback_month_plan(_months(source, today))
        else:
            items = llm.fallback_tasks(goal_title, kind)
        origin = "local" if local else "fallback"
    else:
        origin = "cached" if cached else "ai"
    rows = []
    for position, item in enumerate(items):
        row = {"position": position, "title": item["title"].strip()[:256]}
        if kind == "action":
            row.update(minutes=item["minutes"], date=today.isoformat())
        else:
            row.update(priority=item["priority"], estimate_hours=item["estimate_hours"])
            if kind == "month":
                years, month = divmod(today.month - 1 + position, 12)
                row["due_date"] = dt.date(today.year + years, month + 1, 1).isoformat()
        rows.append(row)
    return rows, origin


def make_row(source: Task | Goal, kind: str, item: dict):
    if kind == "action":
        return Action(user_id=source.user_id, task_id=source.id, title=item["title"],
                      date=dt.date.fromisoformat(item["date"]), minutes=item["minutes"])
    return Task(user_id=source.user_id, goal_id=source.id if kind == "year" else source.goal_id,
                parent_task_id=None if kind == "year" else source.id, granularity=Granularity(kind),
                title=item["title"], priority=item["priority"], estimate_hours=item["estimate_hours"],
                order=item["position"] + 1 if kind == "month" else 0,
                due_date=dt.date.fromisoformat(item["due_date"]) if item.get("due_date") else None)
