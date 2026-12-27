"""Daily review inputs, progress analysis and idempotent summary storage."""
from __future__ import annotations

import datetime as dt

from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import Action, ActionStatus, DailySummary, Entry, Goal, GoalSnapshot, User
from . import llm, reviews, scope
from .progress import goal_list


def _public_entries(user_id, day):
    return select(Entry).where(
        Entry.user_id == user_id, Entry.is_private.is_(False),
        Entry.created_at >= dt.datetime.combine(day, dt.time.min).astimezone(),
        Entry.created_at < dt.datetime.combine(day + dt.timedelta(days=1), dt.time.min).astimezone(),
    )


def _actions(user_id, day):
    return select(Action).where(
        Action.user_id == user_id, Action.date == day,
        Action.status.in_([ActionStatus.open, ActionStatus.done, ActionStatus.debt]),
    )


def _missing_snapshot(user_id, day):
    scheduled = select(GoalSnapshot.id).where(
        GoalSnapshot.user_id == Goal.user_id, GoalSnapshot.goal_id == Goal.id,
        GoalSnapshot.day == day, GoalSnapshot.scheduled.is_(True),
    ).exists()
    return select(Goal.id).where(
        Goal.user_id == user_id, Goal.status.in_(["active", "done"]), ~scheduled,
    )


def summary_candidates(day: dt.date):
    """Preselect accounts in one query. Recheck in the writer to preserve user edits."""
    stored = select(DailySummary.id).where(
        DailySummary.user_id == User.id, DailySummary.summary_date == day
    ).exists()
    current = day == dt.date.today()
    goals = (select(Goal.id).where(Goal.user_id == User.id, Goal.status == "active")
             if current else select(GoalSnapshot.id).where(
                 GoalSnapshot.user_id == User.id, GoalSnapshot.day == day))
    activity = _public_entries(User.id, day).exists() | _actions(User.id, day).exists() | goals.exists()
    needed = ~stored & activity
    if current:
        needed |= _missing_snapshot(User.id, day).exists()
    return select(User.id).where(needed)


async def build_daily_summary_text(
    db: AsyncSession, user: User, day: dt.date, *, automatic: bool = False,
) -> tuple[str, dict]:
    entries = (await db.scalars(_public_entries(user.id, day).order_by(Entry.created_at, Entry.id))).all()
    if not automatic:
        entries = await scope.filter_ai_entries(db, user.id, entries)
    lines = [
        f"[{e.primary_category.value}] {(e.title or e.content or '')[:100]}"
        for e in entries
    ]
    # 关联今日待办完成情况(需求:小结须包含已完成的待办)
    actions = (await db.scalars(_actions(user.id, day).order_by(Action.id))).all()
    done_actions = [a for a in actions if a.status.value == "done"]
    debt_actions = [a for a in actions if a.status.value == "debt"]
    action_lines = [f"✓ {a.title}" for a in done_actions]
    action_lines += [f"○ {a.title}(未完成)" for a in actions if a.status.value == "open"]
    todo_text = (
        f"今日待办({len(done_actions)}/{len(actions)} 已完成):\n"
        + ("\n".join(action_lines) if action_lines else "(今天没有安排待办)")
    )
    if debt_actions:
        todo_text += f"\n欠账 {len(debt_actions)} 项:" + "、".join(a.title for a in debt_actions[:5])
    text = f"{day.isoformat()} 的记录:\n" + ("\n".join(lines) if lines else "(今天还没有可总结的记录)") + f"\n\n{todo_text}"
    meta = {
        "todos": {"total": len(actions), "done": len(done_actions), "debt": len(debt_actions)},
        "entry_count": len(lines),
        # structured facts for the local (no-model) digest
        "done_titles": [a.title for a in done_actions],
        "open_count": sum(a.status == ActionStatus.open for a in actions),
        "debt_count": len(debt_actions),
        "entries": [[e.primary_category.value, (e.title or e.content or "")[:40]] for e in entries],
    }
    return text, meta


def goal_review(goals: list[dict], day: dt.date) -> list[str]:
    rows = []
    for goal in goals:
        if goal["status"] != "active":
            continue
        start = dt.date.fromisoformat(goal["start_date"])
        if start > day:
            continue
        actual = round(goal["progress"] * 100, 1)
        detail = f"完成 {actual:g}%"
        priority = 0
        if goal["tracking"] == "habit":
            detail += f"（本周 {goal['current_value']}/{goal['target']:g} 天）"
        elif goal["tracking"] == "numeric":
            detail += f"（{goal['current_value']:g}/{goal['target']:g}{goal['unit'] or ''}）"
        if goal["expected"] is not None:
            end = dt.date.fromisoformat(goal["deadline"]) if goal["deadline"] else None
            expected = goal["expected"]
            gap = round(expected - actual, 1)
            detail += f"，按时间预计 {expected:g}%"
            if gap > 0:
                priority = gap
                detail += f"，落后 {gap:g} 个百分点"
                if end and day > end:
                    priority += 101
                    detail += f"（逾期 {(day - end).days} 天），请重新安排剩余任务"
                else:
                    detail += "，优先安排一项未完成任务"
            elif gap < 0:
                detail += f"，领先 {-gap:g} 个百分点"
            else:
                detail += "，符合进度"
        else:
            detail += "，未设截止日，暂不估算偏差"
        if goal["tracking"] == "plan" and not goal["task_count"] and not goal["direct_total"]:
            detail += "，建议先拆出一个可执行步骤"
        rows.append((priority, f"- {goal['title']}：{detail}"))
    return [line for _, line in sorted(rows, key=lambda row: (-row[0], row[1]))]


async def ensure_daily_summary(
    db: AsyncSession, user: User, day: dt.date, force: bool = False, *,
    automatic: bool = False, require_activity: bool = False,
) -> dict:
    query = select(DailySummary).where(DailySummary.user_id == user.id, DailySummary.summary_date == day)
    stored = await db.scalar(query)
    goals = []
    if day == dt.date.today():
        # Preserve edited summaries while collecting daily observations independently.
        missing = _missing_snapshot(user.id, day).limit(1)
        if not stored or force or (automatic and await db.scalar(missing)):
            goals = await goal_list(db, user.id)
            await reviews.capture(db, user.id, goals, day, scheduled=automatic)
            await db.commit()
    elif day < dt.date.today() and (not stored or force):
        goals = await reviews.past_goals(db, user.id, day)
    if stored is not None and not force:
        return {"date": day.isoformat(), "summary": stored.content_md,
                "ai_generated": stored.ai_generated, "regenerated": False}
    local_only = automatic and not user.auto_ai_review
    text, meta = await build_daily_summary_text(db, user, day, automatic=local_only)
    # For historical summaries only recorded observations are available.
    review = goal_review(goals, day)
    if review:
        text += "\n\n目标偏差（习惯按本周天数，其他按目标期限估算）：\n" + "\n".join(review[:5])
    if require_activity and not (review or meta["entry_count"] or meta["todos"]["total"]):
        return {"regenerated": False}

    if local_only:
        summary = llm.local_daily_summary(meta)
        ai_generated = False
    else:
        summary, ai_generated = await llm.generate_daily_summary(db, text, meta)
    if review:
        summary += "\n\n### 目标偏差（按时间线性估算）\n\n" + "\n".join(review)
    values = dict(content_md=summary, ai_generated=ai_generated, source="ai" if ai_generated else "local")
    insert = sqlite_insert(DailySummary).values(user_id=user.id, summary_date=day, **values)
    columns = ["user_id", "summary_date"]
    stmt = (
        insert.on_conflict_do_update(index_elements=columns, set_={**values, "updated_at": dt.datetime.now().astimezone()})
        if force else insert.on_conflict_do_nothing(index_elements=columns)
    )
    result = await db.execute(stmt)
    await db.commit()
    if not result.rowcount:
        stored = await db.scalar(query)
        summary, ai_generated = stored.content_md, stored.ai_generated
    return {"date": day.isoformat(), "summary": summary, "ai_generated": ai_generated,
            "regenerated": bool(result.rowcount), **meta}
