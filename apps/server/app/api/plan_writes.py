"""Commit one generated batch after checking the source row and existing siblings."""
from __future__ import annotations

import datetime as dt

from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import Action, Goal, Granularity, Task, User
from ..services import planning, weekly


async def lock_account(db: AsyncSession, uid: int) -> None:
    # Acquire the SQLite writer only AFTER model generation.
    await db.execute(update(User).where(User.id == uid).values(daily_budget=User.daily_budget))


async def check_next_week(db, uid, start, day, minutes, *, exclude=None):
    """A one-off decision in the weekly review does not rewrite the weekly draft."""
    if start != weekly.next_monday(dt.date.today()) or not day or not 0 <= (day - start).days <= 6:
        raise HTTPException(409, "可安排的周次已变化，请刷新后重新选择下周的日期。")
    limit, used = await planning.day_loads(db, uid, day, day, exclude=exclude)
    if limit is not None and minutes > max(0, limit - used[day]):
        raise HTTPException(409, f"{day} 仅余 {max(0, limit - used[day])} 分钟，请调整日期或预计用时。")


async def _lock_source(db: AsyncSession, source: Goal | Task) -> None:
    uid = source.user_id
    await lock_account(db, uid)
    model = type(source)
    current = (await db.execute(select(model.created_at, model.updated_at).where(
        model.id == source.id, model.user_id == uid))).one_or_none()
    if current is None or tuple(current) != (source.created_at, source.updated_at):
        raise HTTPException(409, "生成期间目标或任务已变化，请刷新后重新拆解。")


async def duplicate_flags(db: AsyncSession, rows: list[Task | Action]) -> list[bool]:
    """A single source and scope per batch. Always re-evaluate under the write lock."""
    if not rows:
        return []
    first = rows[0]
    if isinstance(first, Action):
        existing = await db.scalars(select(Action.title).where(
            Action.user_id == first.user_id, Action.task_id == first.task_id, Action.date == first.date))
        seen = {t.strip() for t in existing}
        keys = [row.title.strip() for row in rows]
    else:
        existing = (await db.execute(select(Task.title, Task.due_date).where(
            Task.user_id == first.user_id, Task.goal_id == first.goal_id,
            Task.parent_task_id == first.parent_task_id, Task.granularity == first.granularity))).all()

        def key(title, due):
            if first.parent_task_id and first.granularity == Granularity.month and due:
                return (due.year, due.month)
            return title.strip()

        seen = {key(title, due) for title, due in existing}
        keys = [key(row.title, row.due_date) for row in rows]
    flags = []
    for identity in keys:
        flags.append(identity in seen)
        seen.add(identity)
    return flags


async def _save(db, rows):
    flags = await duplicate_flags(db, rows)
    created = [row for row, skip in zip(rows, flags) if not skip]
    db.add_all(created)
    await db.commit()
    return created


async def save_tasks(db: AsyncSession, source: Goal | Task, tasks: list[Task]) -> list[Task]:
    await _lock_source(db, source)
    return await _save(db, tasks)


async def save_actions(db: AsyncSession, task: Task, day: dt.date, actions: list[dict]) -> int:
    await _lock_source(db, task)
    if day != dt.date.today():
        raise HTTPException(409, "日期已切换，请刷新后重新拆解。")
    rows = [Action(user_id=task.user_id, task_id=task.id, date=day, title=item["title"].strip(),
                   minutes=item["minutes"]) for item in actions]
    return len(await _save(db, rows))
