"""Read-only summaries and links for the personal workspace."""
import datetime as dt
from collections import defaultdict

from sqlalchemy import func, literal, select, union_all

from ..models import Action, ActionStatus, Entry, GoalSnapshot, KnowledgeNote, Task
from . import reviews
from .progress import Progress


async def focus(db, uid, today):
    progress = await Progress.load(db, uid)
    goals = await progress.goals(db, uid, today)
    history = defaultdict(list)
    for gid, value in await db.execute(select(GoalSnapshot.goal_id, GoalSnapshot.actual).where(
            GoalSnapshot.user_id == uid, GoalSnapshot.day >= today - dt.timedelta(days=7),
            GoalSnapshot.day < today)):
        history[gid].append(value)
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
    return {"active": active, "risk_count": len(risks), "focus": risks[:3]}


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
