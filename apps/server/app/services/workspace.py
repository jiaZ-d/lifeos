"""Read-only summaries and links for the personal workspace."""
import datetime as dt

from sqlalchemy import func, literal, select, union_all

from ..models import Action, ActionStatus, Entry, Goal, KnowledgeNote, Task, WeekFocus, WeekStep
from . import reviews
from .plan_receipts import version
from .progress import Progress


async def focus(db, uid, today):
    progress = await Progress.load(db, uid)
    goals = await progress.goals(db, uid, today)
    by_id = {g["id"]: g for g in goals}
    history = await reviews.recent_observations(db, uid, by_id, today)
    delayed, scheduled = set(), set()
    rows = await db.execute(select(
        func.coalesce(Task.goal_id, Action.goal_id), Action.date, Action.status, Action.postpone_count
    ).outerjoin(Task, (Task.id == Action.task_id) & (Task.user_id == uid)).where(
        Action.user_id == uid, Action.status.in_([ActionStatus.open, ActionStatus.debt]),
        (Action.date == today) | (Action.postpone_count >= 2)))
    for gid, day, status, times in rows:
        if times >= 2:
            delayed.add(gid)
        if day == today and status == ActionStatus.open:
            scheduled.add(gid)
    active, risks = [], []
    for g in goals:
        if g["status"] != "active" or g["progress"] >= 1:
            continue
        gid = g["id"]
        active.append({"id": gid, "title": g["title"]})
        left = (dt.date.fromisoformat(g["deadline"]) - today).days if g["deadline"] else None
        gap = g["gap"] or 0
        stalled = reviews.stalled(g, history[gid])
        if not (gap < 0 or stalled or gid in delayed or (left is not None and left <= 7)):
            continue
        risks.append({"id": gid, "title": g["title"], "gap": g["gap"], "left": left,
                      "stalled": stalled, "delayed": gid in delayed, "scheduled": gid in scheduled,
                      "progress": round(g["progress"] * 100, 1)})
    risks.sort(key=lambda g: (g["left"] is None or g["left"] > 0, g["gap"] or 0,
                              not g["delayed"], g["left"] if g["left"] is not None else 999999, g["id"]))
    intention = await week_intention(db, uid, today)
    # Planning also accepts tasks without a goal. Reuse the loaded tree here;
    # the preview checks existing bookings and available time when opened.
    return {"active": active, "risk_count": len(risks), "focus": risks[:3], "intention": intention,
            "has_plan_tasks": any(progress.actionable_tasks(by_id))}


async def step_map(db, uid, row):
    if not row:
        return {}
    steps = dict((await db.execute(select(WeekStep.action_id, WeekStep.selected_on).where(
        WeekStep.user_id == uid, WeekStep.focus_id == row.id).order_by(WeekStep.id))).all())
    # A pre-v4 backup knows only its last chosen step. Never infer links from goal membership.
    if row.action_id:
        steps.setdefault(row.action_id, row.focus_date)
    return steps


async def week_intention(db, uid, day):
    monday = day - dt.timedelta(days=day.weekday())
    row = await db.scalar(select(WeekFocus).where(
        WeekFocus.user_id == uid, WeekFocus.week_start == monday))
    return await describe_intention(db, uid, day, row)


async def describe_intention(db, uid, day, row, *, review=False):
    if not row:
        return None
    chosen = await step_map(db, uid, row)
    actions = {item.id: item for item in await db.execute(select(
        Action.id, Action.title, Action.status, Action.done_at, Action.date, Action.minutes,
        Action.reserve_date, Action.updated_at
    ).where(Action.user_id == uid, Action.id.in_(chosen)))} if chosen else {}
    steps = [{"id": aid, "title": actions[aid].title, "status": actions[aid].status.value,
              "selected_on": when, "done_at": actions[aid].done_at}
             for aid, when in chosen.items() if aid in actions]
    result = {"week_start": row.week_start, "outcome": row.outcome, "goal_id": row.goal_id, "steps": steps,
            "action_id": row.action_id if review or row.focus_date == day else None, "result": row.result,
            "finished_at": row.finished_at, "version": row.updated_at.replace(tzinfo=None).isoformat()}
    if review:
        for step in steps:
            a = actions[step["id"]]
            step.update(date=a.date, minutes=a.minutes, reserve_date=a.reserve_date, version=version(a))
        if row.goal_id:
            goal = await db.scalar(select(Goal).where(Goal.id == row.goal_id, Goal.user_id == uid))
            if goal:
                result.update(goal_title=goal.title, goal_status=goal.status.value)
    return result


async def materials(db, uid, gid, page):
    # No note body is needed here. Never surface private entries, even from older imported data.
    records = select(literal("entry").label("kind"), Entry.id,
                     func.coalesce(func.nullif(Entry.title, ""), func.substr(Entry.content, 1, 80)).label("title"),
                     Entry.updated_at).where(Entry.user_id == uid, Entry.goal_id == gid, Entry.is_private.is_(False))
    notes = select(literal("note"), KnowledgeNote.id, KnowledgeNote.title, KnowledgeNote.updated_at).where(
        KnowledgeNote.user_id == uid, KnowledgeNote.goal_id == gid)
    linked = union_all(records, notes).subquery()
    rows = (await db.execute(select(linked).order_by(
        linked.c.updated_at.desc(), linked.c.kind, linked.c.id.desc()
    ).offset((page - 1) * 10).limit(11))).mappings().all()
    return {"items": [dict(r) for r in rows[:10]], "more": len(rows) > 10}
