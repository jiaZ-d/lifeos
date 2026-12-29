"""Local-only inputs to a goal decision. None of these fields are model inputs."""
import datetime as dt
import hashlib
import json

from sqlalchemy import func, select, text

from ..models import Action, ActionStatus, Task


# One SQLite read for the chosen day, even when no candidate exists. As in
# planning.day_loads, both parts of a split consume their own day's budget.
# Do not fetch notes, work logs, or a whole list of today's unrelated actions.
_OPTIONS = text("""
    WITH budget AS (
        SELECT daily_budget AS cap,
            COALESCE((SELECT SUM(minutes) FROM actions
                WHERE user_id = :uid AND date = :day AND status IN ('open','done')), 0)
          + COALESCE((SELECT SUM(reserve_minutes) FROM actions
                WHERE user_id = :uid AND reserve_date = :day AND status IN ('open','done')), 0) AS used
        FROM users WHERE id = :uid
    ), candidates AS (
        SELECT a.id, a.title, a.minutes, a.postpone_count, a.task_id, a.created_at, a.updated_at,
               COUNT(*) OVER () AS count_all
        FROM actions a LEFT JOIN tasks t ON t.id = a.task_id AND t.user_id = :uid
        WHERE a.user_id = :uid AND a.date = :day AND a.status = 'open'
              AND COALESCE(t.goal_id, a.goal_id) = :gid
              AND a.id NOT IN (SELECT action_id FROM goal_snapshots
                               WHERE user_id = :uid AND action_id IS NOT NULL)
        ORDER BY a.postpone_count DESC, a.id LIMIT 5
    )
    SELECT * FROM budget LEFT JOIN candidates ON TRUE
    ORDER BY postpone_count DESC, id
""")


async def duplicate(db, uid, gid, day, title):
    query = select(Action.id).outerjoin(
        Task, (Task.id == Action.task_id) & (Task.user_id == uid)
    ).where(Action.user_id == uid, func.coalesce(Task.goal_id, Action.goal_id) == gid,
            Action.date == day, Action.status == ActionStatus.open,
            func.lifeos_lower(func.trim(Action.title)) == title.lower())
    return await db.scalar(query.limit(1)) is not None


async def options(db, uid, goal, day):
    result = await db.execute(_OPTIONS, {"uid": uid, "gid": goal["id"], "day": day.isoformat()})
    rows = result.all()
    limit, used, total = rows[0].cap, rows[0].used, rows[0].count_all or 0
    budget = {"limit": limit, "used": used, "remaining": None if limit is None else max(0, limit - used)}
    if not total:
        rows = []
    actions = [{"id": r.id, "title": r.title, "minutes": r.minutes, "postponed": r.postpone_count}
               for r in rows]
    # Only hash the observed inputs. Titles and durations proposed by the user are editable.
    state = [uid, day.isoformat(), goal, budget, total, actions,
             [[r.task_id, r.created_at, r.updated_at] for r in rows]]
    raw = json.dumps(state, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return {"budget": budget, "existing": actions, "eligible": total,
            "revision": hashlib.sha256(raw.encode()).hexdigest()}


def monitoring(rows, scheduled, today):
    """Show the next check-in for each decision while its seven-day window is open."""
    result = []
    for row, status, _ in reversed(rows):
        end = row.day + dt.timedelta(days=7)
        if row.decision != "accepted" or end <= today:
            continue
        visible = status in (ActionStatus.open, ActionStatus.done) and scheduled.get(row.action_id) == today
        result.append({"day": row.day, "check_on": end, "title": row.suggestion,
                       "status": status.value if status else "deleted",
                       "source": (row.decision_context or {}).get("source", "unknown"),
                       "today_id": row.action_id if visible else None})
    return result
