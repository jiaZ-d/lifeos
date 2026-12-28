"""Calendar navigation, period summaries and bidirectional chronological windows."""
from __future__ import annotations

import datetime as dt

from fastapi import Depends, HTTPException, Query
from sqlalchemy import case, func, select, tuple_, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth import get_current_user
from ..config import settings
from ..db import get_db
from ..models import Action, ActionStatus, DailySummary, Entry, User
from ..route_group import RouteGroup
from ..services import periods, planning, scope

router = RouteGroup(prefix="/api/timeline", tags=["timeline"])


async def _strip_counts(db, uid, anchors, view, total):
    # The overview already counted the selected period. Walk the covering
    # index only for its neighbors. No text or per-entry dates leave SQLite.
    counts = {0: total}
    queries = {}
    for offset, anchor in anchors.items():
        if offset:
            start, end = periods.period_range(anchor, view)
            queries[offset] = select(func.count()).select_from(Entry).where(
                Entry.user_id == uid, Entry.created_at >= dt.datetime.combine(start, dt.time.min),
                Entry.created_at < dt.datetime.combine(end, dt.time.min))
    counts.update(zip(queries, await db.scalars(union_all(*queries.values()))))
    return counts


async def _period_overview(db, uid, filters, view, page, more):
    if not more:
        public = [r for r in page if not r.is_private]
        moods = [r.mood for r in public if r.mood is not None]
        usable = None
        if view != "day":
            usable = len(await scope.filter_ai_entries(db, uid, public)) if public else 0
        return {
            "entries": len(page),
            "categories": len({r.primary_category for r in public}),
            "mood": sum(moods) / len(moods) if moods else None,
        }, usable

    # Aggregate in one pass. Sorting the entire year by category combinations
    # made the first page slower and used temporary storage proportional to N.
    public_entry = Entry.is_private.is_(False)
    totals = select(
        func.count().label("entries"),
        func.count(Entry.primary_category.distinct()).filter(public_entry).label("categories"),
        func.avg(Entry.mood).filter(public_entry).label("mood"),
    ).where(*filters)
    if view != "day":
        visible = await scope.ai_entry_condition(db, uid)
        totals = totals.add_columns(func.count().filter(visible).label("usable"))
    row = (await db.execute(totals)).one()
    return {"entries": row.entries, "categories": row.categories, "mood": row.mood}, (
        None if view == "day" else row.usable)


def _cursor(entry):
    return {"at": entry.created_at.isoformat(), "id": entry.id}


async def _read_window(db, filters, limit, after, before, around):
    # Do not read a long body when a title exists. Never fetch a private
    # title, excerpt or mood, even from an inconsistent old backup.
    items = select(
        Entry.id, Entry.categories, Entry.primary_category, Entry.ai_allowed, Entry.is_private, Entry.created_at,
        case((Entry.is_private, "(私密记录)"), else_=func.coalesce(
            func.nullif(Entry.title, ""), func.substr(Entry.content, 1, 40), "")).label("title"),
        case((~Entry.is_private, Entry.mood)).label("mood"),
    ).where(*filters)
    key = tuple_(Entry.created_at, Entry.id)
    oldest = items.order_by(Entry.created_at, Entry.id)
    if limit is None:
        return (await db.execute(oldest)).all(), None, None

    # Returning from an entry fetches at most one window even if the original
    # list had hundreds of pages. A deleted anchor still has a useful position.
    previous = following = None
    rows = []
    if before or around:
        size = limit if before else limit // 2
        older = items.where(key < (before or around)).order_by(Entry.created_at.desc(), Entry.id.desc())
        rows = (await db.execute(older.limit(size + 1))).all()
        if len(rows) > size:
            rows.pop()
            previous = _cursor(rows[-1]) if rows else {"at": around[0].isoformat(), "id": around[1]}
        rows.reverse()
    if not before:
        if after:
            oldest = oldest.where(key > after)
        elif around:
            oldest = oldest.where(key >= around)
        rows.extend((await db.execute(oldest.limit(limit - len(rows) + 1))).all())
        if len(rows) > limit:
            rows.pop()
            following = _cursor(rows[-1])
    return rows, previous, following


@router.get("")
async def timeline(
    view: str = Query(default="day", pattern="^(day|week|month|year)$"),
    date: dt.date | None = None,
    limit: int | None = Query(None, ge=1, le=100),
    after_at: dt.datetime | None = None,
    after_id: int | None = Query(None, gt=0, le=2**63 - 1),
    before_at: dt.datetime | None = None,
    before_id: int | None = Query(None, gt=0, le=2**63 - 1),
    around_at: dt.datetime | None = None,
    around_id: int | None = Query(None, gt=0, le=2**63 - 1),
    edge: str | None = Query(None, pattern="^(first|last)$"),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Read a whole period, its first page or one chronological window.
    Detail pages omit the period-wide totals, summaries and date strip."""
    day = date or dt.date.today()
    if day.year > 9998:
        raise HTTPException(422, "时间轴最晚可查看 9998 年 12 月 31 日")
    start, end = periods.period_range(day, view)
    after, before, around = (after_at, after_id), (before_at, before_id), (around_at, around_id)
    positions = [pair for pair in (after, before, around) if pair != (None, None)]
    if (len(positions) + bool(edge) > 1 or ((positions or edge) and not limit)
            or any(at is None or at.tzinfo or eid is None for at, eid in positions)):
        raise HTTPException(422, "请使用时间轴返回的一组完整翻页位置")
    lower, upper = dt.datetime.combine(start, dt.time.min), dt.datetime.combine(end, dt.time.min)
    filters = (Entry.user_id == user.id, Entry.created_at >= lower, Entry.created_at < upper)
    entries, previous, following = await _read_window(
        db, filters, limit, after if after_at else None,
        (upper, 1) if edge == "last" else before if before_at else None,
        around if around_at else None,
    )
    page = {"entries": [{
        "id": e.id,
        "categories": e.categories or [],
        "primary_category": e.primary_category.value if e.primary_category else "",
        "title": e.title,
        "mood": e.mood,
        "is_private": e.is_private,
        "created_at": e.created_at.isoformat(),
    } for e in entries]}
    if limit:
        page["next_cursor"] = following
        if before_at or around_at or edge:
            page["previous_cursor"] = previous
        if after_at or before_at or edge:
            return page
        page["overview"], page["usable_entries"] = await _period_overview(
            db, user.id, filters, view, entries, previous or following)
        total = page["overview"]["entries"]
    else:
        total = len(entries)
        page["usable_entries"] = len(await scope.filter_ai_entries(db, user.id, entries)) if view != "day" else None

    offsets = {"day": range(-7, 7), "week": range(-4, 4), "month": range(-6, 6), "year": range(-2, 3)}
    anchors = {i: a for i in offsets[view] if (a := periods.shift(day, view, i)) is not None}
    counts = await _strip_counts(db, user.id, anchors, view, total)
    strip = []
    for offset, anchor in anchors.items():
        a = periods.period_range(anchor, view)[0] if view == "week" else anchor
        strip.append({
            "key": periods.period_key(a, view),
            **({"anchor": anchor.isoformat()} if view != "day" else {}),
            "label": {
                "day": f"{a.month}/{a.day} 周{periods.WEEKDAY_CN[a.weekday()]}",
                "week": f"{a.month}/{a.day} 当周",
                "month": f"{a.year}/{a.month:02d}",
                "year": f"{a.year} 年",
            }[view],
            "count": counts[offset],
            "current": offset == 0,
        })

    # day view also links that day's todos + the persisted daily summary
    todos = []
    summary_info = None
    if view == "day":
        actions = (
            await db.execute(
                select(Action.id, Action.title, Action.minutes, Action.reserve_date, Action.reserve_minutes,
                       Action.status, Action.task_id).where(Action.id.in_(planning.scheduled_ids(user.id, day, day)))
            )
        ).all()
        todos = [
            {
                "id": a.id,
                "title": a.title,
                "minutes": a.reserve_minutes if a.reserve_date == day else a.minutes,
                "reserved": a.reserve_date == day, "status": a.status.value,
                "task_id": a.task_id,
            }
            for a in sorted(actions, key=lambda x: (x.status != ActionStatus.done, x.id))
        ]
        stored = (
            await db.execute(
                select(DailySummary).where(
                    DailySummary.user_id == user.id, DailySummary.summary_date == day
                )
            )
        ).scalar_one_or_none()
        if stored is not None:
            summary_info = {"content_md": stored.content_md, "source": stored.source, "ai_generated": stored.ai_generated}

    return {
        "view": view,
        "anchor": day.isoformat(),
        "period_key": periods.period_key(day, view),
        "period_label": periods.period_label(start, end, view),
        "can_review_week": view == "week" and 0 <= (dt.date.today() - start).days // 7 <= 52,
        "range": [start.isoformat(), end.isoformat()],
        "prev": anchors[-1].isoformat() if -1 in anchors else None,
        "next": anchors[1].isoformat() if 1 in anchors else None,
        "periods": strip,
        **page,
        "todos": todos,
        "summary": summary_info,
        "summary_schedule": settings.summary_schedule() if view == "day" else None,
    }
