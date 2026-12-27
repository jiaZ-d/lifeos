"""Timeline: daily/weekly/monthly/yearly views of entries + editable AI reports."""
from __future__ import annotations

import datetime as dt
import hashlib
from collections import defaultdict

from fastapi import Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select, tuple_, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from ..route_group import RouteGroup
from ..auth import get_current_user
from ..db import get_db
from ..models import Action, ActionStatus, Entry, Report, User
from ..services import llm, plan_receipts, planning, prompts, scope
from .plan_writes import lock_account

router = RouteGroup(prefix="/api/timeline", tags=["timeline"])


def _period_key(day: dt.date, view: str) -> str:
    if view == "day":
        return day.isoformat()
    if view == "week":
        iso = day.isocalendar()
        return f"{iso[0]}-W{iso[1]:02d}"
    if view == "month":
        return f"{day.year}-{day.month:02d}"
    return f"{day.year}"


def _period_range(day: dt.date, view: str) -> tuple[dt.date, dt.date]:
    if view == "day":
        return day, day + dt.timedelta(days=1)
    if view == "week":
        start = day - dt.timedelta(days=day.weekday())
        return start, start + dt.timedelta(days=7)
    if view == "month":
        start = day.replace(day=1)
        nxt = (start + dt.timedelta(days=32)).replace(day=1)
        return start, nxt
    return dt.date(day.year, 1, 1), dt.date(day.year + 1, 1, 1)


WEEKDAY_CN = "一二三四五六日"


def _period_label(start: dt.date, end: dt.date, view: str) -> str:
    """Readable name for a `[start, end)` period (end is exclusive)."""
    last = end - dt.timedelta(days=1)
    if view == "day":
        return f"{start.month} 月 {start.day} 日 周{WEEKDAY_CN[start.weekday()]}"
    if view == "week":
        same_year = start.year == last.year
        left = f"{start.month}/{start.day}" if same_year else f"{start.year}/{start.month}/{start.day}"
        right = f"{last.month}/{last.day}" if same_year else f"{last.year}/{last.month}/{last.day}"
        return f"{left} – {right}"
    if view == "month":
        return f"{start.year} 年 {start.month} 月"
    return f"{start.year} 年"


def _neighbors(day: dt.date, view: str) -> tuple[dt.date, dt.date]:
    """Previous / next period anchor date for navigation."""
    step = {"day": 1, "week": 7, "month": 28, "year": 365}[view]
    if view == "month":
        prev = (day.replace(day=1) - dt.timedelta(days=1)).replace(day=1)
        nxt = (day.replace(day=28) + dt.timedelta(days=8)).replace(day=1)
        return prev, nxt
    if view == "year":
        return dt.date(day.year - 1, 1, 1), dt.date(day.year + 1, 1, 1)
    return day - dt.timedelta(days=step), day + dt.timedelta(days=step)


async def _strip_counts(db, uid, anchors, view):
    # Each range is a covering index walk. No intermediate sort by date or
    # conversion of up to five years of day keys into Python objects.
    counts = []
    for anchor in anchors:
        start, end = _period_range(anchor, view)
        counts.append(select(func.count()).select_from(Entry).where(
            Entry.user_id == uid, Entry.created_at >= dt.datetime.combine(start, dt.time.min),
            Entry.created_at < dt.datetime.combine(end, dt.time.min)))
    return dict(zip((_period_key(a, view) for a in anchors), await db.scalars(union_all(*counts))))


async def _period_overview(db, uid, filters, view, page, more):
    if more:
        # Retain category combinations so the same multi-category opt-in logic
        # applies to counts and report generation. Never fetch hidden bodies.
        keys = (Entry.primary_category, Entry.categories, Entry.is_private, Entry.ai_allowed)
        rows = (await db.execute(select(
            *keys, func.count().label("n"), func.sum(Entry.mood).label("mood"), func.count(Entry.mood).label("rated")
        ).where(*filters).group_by(*keys))).all()
    else:
        rows = page
    allowed = await scope.filter_ai_entries(db, uid, rows) if view != "day" else None
    public = [r for r in rows if not r.is_private]
    ratings = sum(r.rated if more else int(r.mood is not None) for r in public)
    return {
        "entries": sum(r.n for r in rows) if more else len(rows),
        "categories": len({r.primary_category for r in public}),
        "mood": sum(r.mood or 0 for r in public) / ratings if ratings else None,
    }, None if allowed is None else sum(r.n for r in allowed) if more else len(allowed)


@router.get("")
async def timeline(
    view: str = Query(default="day", pattern="^(day|week|month|year)$"),
    date: dt.date | None = None,
    limit: int | None = Query(None, ge=1, le=100),
    after_at: dt.datetime | None = None,
    after_id: int | None = Query(None, gt=0, le=2**63 - 1),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Entries grouped into periods; click a period to see what was done.
    Current period is centered in the strip:
    day -> ±7 days around today; week -> 8 weeks (current in middle);
    month -> 12 months; year -> 5 years (current in middle)."""
    day = date or dt.date.today()
    start, end = _period_range(day, view)

    if view == "day":
        anchors = [day - dt.timedelta(days=i) for i in range(7, 0, -1)] + \
                  [day + dt.timedelta(days=i) for i in range(0, 7)]
    elif view == "week":
        monday = day - dt.timedelta(days=day.weekday())
        anchors = [monday - dt.timedelta(weeks=i) for i in range(4, 0, -1)] + \
                  [monday + dt.timedelta(weeks=i) for i in range(0, 4)]
    elif view == "month":
        first = day.replace(day=1)
        anchors = []
        for offset in range(-6, 6):
            y, m = divmod(first.year * 12 + first.month - 1 + offset, 12)
            anchors.append(dt.date(y, m + 1, 1))
    else:
        anchors = [dt.date(day.year - i, 1, 1) for i in range(2, 0, -1)] + \
                  [dt.date(day.year + i, 1, 1) for i in range(0, 3)]

    if (after_at is None) != (after_id is None) or (after_at is not None and (not limit or after_at.tzinfo)):
        raise HTTPException(422, "请使用时间轴返回的完整翻页位置")
    filters = (Entry.user_id == user.id, Entry.created_at >= dt.datetime.combine(start, dt.time.min),
               Entry.created_at < dt.datetime.combine(end, dt.time.min))
    items = select(
        Entry.id, Entry.categories, Entry.primary_category, Entry.title, Entry.ai_allowed,
        func.substr(Entry.content, 1, 40).label("content"), Entry.mood, Entry.is_private, Entry.created_at,
    ).where(*filters).order_by(Entry.created_at, Entry.id)
    if after_at is not None:
        items = items.where(tuple_(Entry.created_at, Entry.id) > (after_at, after_id))
    entries = (await db.execute(items.limit(limit + 1) if limit else items)).all()
    cursor = None
    if limit and len(entries) > limit:
        entries.pop()
        cursor = {"at": entries[-1].created_at.isoformat(), "id": entries[-1].id}

    def entry_dto(e) -> dict:
        return {
            "id": e.id,
            "categories": e.categories or [],
            "primary_category": e.primary_category.value if e.primary_category else "",
            "title": "(私密记录)" if e.is_private else (e.title or (e.content or "")[:40]),
            "mood": None if e.is_private else e.mood,
            "is_private": e.is_private,
            "created_at": e.created_at.isoformat(),
        }

    page = {"entries": [entry_dto(e) for e in entries]}
    if limit:
        page["next_cursor"] = cursor
        if after_at is not None:
            return page
        page["overview"], page["usable_entries"] = await _period_overview(
            db, user.id, filters, view, entries, bool(cursor))
    else:
        page["usable_entries"] = len(await scope.filter_ai_entries(db, user.id, entries)) if view != "day" else None

    counts = await _strip_counts(db, user.id, anchors, view)
    periods = [
        {
            "key": _period_key(a, view),
            # people read dates, not ISO keys or English weekday abbreviations
            "label": {
                "day": f"{a.month}/{a.day} 周{WEEKDAY_CN[a.weekday()]}",
                "week": f"{a.month}/{a.day} 当周",
                "month": f"{a.year}/{a.month:02d}",
                "year": f"{a.year} 年",
            }[view],
            "count": counts[_period_key(a, view)],
            "current": _period_key(a, view) == _period_key(day, view),
        }
        for a in anchors
    ]

    # day view also links that day's todos + the persisted daily summary
    todos = []
    summary_info = None
    if view == "day":
        from ..models import DailySummary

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

    prev_a, next_a = _neighbors(day, view)
    return {
        "view": view,
        "anchor": day.isoformat(),
        "period_key": _period_key(day, view),
        "period_label": _period_label(start, end, view),
        "can_review_week": view == "week" and 0 <= (dt.date.today() - start).days // 7 <= 52,
        "range": [start.isoformat(), end.isoformat()],
        "prev": prev_a.isoformat(),
        "next": next_a.isoformat(),
        "periods": periods,
        **page,
        "todos": todos,
        "summary": summary_info,
    }


# ---------- periodic reports (AI generated, user editable) ----------

class ReportGenIn(BaseModel):
    period_type: str  # week | month | year
    period_key: str   # e.g. 2026-W42 / 2026-10 / 2026
    force_refresh: bool = False


class ReportUpdateIn(BaseModel):
    content_md: str = Field(max_length=1_000_000)
    version: str | None = Field(default=None, max_length=48)
    ticket: str | None = Field(default=None, max_length=2048)


class RestoreReportIn(BaseModel):
    version: str = Field(min_length=1, max_length=48)


async def _report(db, uid, period_type, period_key):
    if period_type not in ("week", "month", "year"):
        raise HTTPException(400, "period_type must be week|month|year")
    return await db.scalar(select(Report).where(
        Report.user_id == uid, Report.period_type == period_type, Report.period_key == period_key
    ).execution_options(populate_existing=True))


def _describe(row):
    if not row:
        return {"exists": False, "content_md": "", "ai_generated": True, "version": None, "can_restore": False}
    version = plan_receipts.version(row)
    return {"exists": True, "content_md": row.content_md, "source": row.source, "ai_generated": row.ai_generated,
            "updated_at": version, "version": version, "can_restore": row.previous_content is not None}


def _check_version(row, expected):
    if not row or plan_receipts.version(row) != expected:
        raise HTTPException(409, "报告已在其他页面更新，请先查看最新内容。")


def _replace(row, content, source):
    if row.content_md == content and row.source == source:
        return
    row.previous_content = row.content_md
    row.previous_source = row.source or ("ai" if row.ai_generated else "edited")
    row.content_md = content
    row.ai_generated = source == "ai"
    row.source = source


@router.get("/reports/{period_type}/{period_key}")
async def get_report(
    period_type: str, period_key: str,
    user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    return _describe(await _report(db, user.id, period_type, period_key))


@router.put("/reports/{period_type}/{period_key}")
async def update_report(
    period_type: str, period_key: str, body: ReportUpdateIn,
    user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    source = "edited"
    if body.ticket:
        preview = plan_receipts.unpack(body.ticket, user)
        if (preview.get("kind") != "report" or preview.get("period") != [period_type, period_key]
                or preview.get("version") != body.version or not body.version
                or preview.get("digest") != hashlib.sha256(body.content_md.encode()).hexdigest()):
            raise HTTPException(409, "预览与待保存的报告不一致，请重新核对。")
        source = preview["source"]
    await lock_account(db, user.id)
    row = await _report(db, user.id, period_type, period_key)
    if body.version is not None:
        _check_version(row, body.version)
    if row is None:
        row = Report(user_id=user.id, period_type=period_type, period_key=period_key,
                     content_md=body.content_md, ai_generated=False, source="edited")
        db.add(row)
    else:
        _replace(row, body.content_md, source)
    await db.commit()
    return {"ok": True, **_describe(row)}


@router.post("/reports/{period_type}/{period_key}/restore")
async def restore_report(
    period_type: str, period_key: str, body: RestoreReportIn,
    user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    await lock_account(db, user.id)
    row = await _report(db, user.id, period_type, period_key)
    _check_version(row, body.version)
    if row.previous_content is None:
        raise HTTPException(409, "没有可恢复的上一版。")
    _replace(row, row.previous_content, row.previous_source or "edited")
    await db.commit()
    return _describe(row)


async def _collect_facts(db: AsyncSession, user: User, start: dt.date, end: dt.date, view: str) -> dict:
    entries = (
        await db.execute(
            select(Entry).where(
                Entry.user_id == user.id,
                Entry.created_at >= dt.datetime.combine(start, dt.time.min).astimezone(),
                Entry.created_at < dt.datetime.combine(end, dt.time.min).astimezone(),
            ).order_by(Entry.created_at, Entry.id)
        )
    ).scalars().all()
    period_count = len(entries)
    entries = await scope.filter_ai_entries(db, user.id, entries)
    cats: dict[str, int] = defaultdict(int)
    lines: list[str] = []
    entries_brief: list[list[str]] = []
    for e in entries:
        cats[e.primary_category.value] += 1
        title = (e.title or e.content or "")[:60]
        lines.append(f"[{e.primary_category.value}] {title}")
        entries_brief.append([e.primary_category.value, title])
    actions = (
        await db.execute(
            select(Action).where(
                Action.user_id == user.id,
                Action.done_at >= start,
                Action.done_at < end,
                Action.status == ActionStatus.done,
            )
        )
    ).scalars().all()
    return {
        "period": f"{view} {_period_key(start, view)}",
        "period_label": _period_label(start, end, view),
        "category_counts": dict(cats),
        "period_count": period_count,
        "total_entries": len(entries),
        "sample": "\n".join(lines[:40]),
        # structured facts for the local (no-model) report
        "entries": entries_brief,
        "done_actions": len(actions),
        "estimated_minutes": sum(a.minutes for a in actions),
        "recorded_actions": sum(a.actual_minutes is not None for a in actions),
        "actual_minutes": sum(a.actual_minutes or 0 for a in actions),
    }


@router.post("/reports/generate")
async def generate_report(
    body: ReportGenIn,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """AI generates the report for a period; user can then edit via PUT."""
    if body.period_type not in ("week", "month", "year"):
        raise HTTPException(400, "period_type must be week|month|year")
    key = body.period_key
    try:
        if body.period_type == "week":
            year, week = int(key[:4]), int(key.split("W")[1])
            day = dt.date.fromisocalendar(year, week, 1)
        elif body.period_type == "month":
            day = dt.date(int(key[:4]), int(key[5:7]), 1)
        else:
            day = dt.date(int(key), 6, 1)
    except Exception:
        raise HTTPException(400, "invalid period_key format")

    start, end = _period_range(day, body.period_type)
    facts = await _collect_facts(db, user, start, end, body.period_type)

    label = {"week": "周报", "month": "月报", "year": "年报"}[body.period_type]
    system = prompts.period_report(label)
    user_msg = f"周期:{facts['period']}\n分类统计:{prompts.canonical(facts['category_counts'])}\n记录数:{facts['total_entries']}\n记录摘录:\n{facts['sample'] or '(该周期无记录)'}"
    try:
        if not facts["total_entries"]:
            raise llm.LLMUnavailable("no authorized entries")
        data = await llm.generate_json(f"report_{body.period_type}", system, user_msg, {"k": key}, db)
        content = data.get("report")
        if not isinstance(content, str) or not content.strip():
            raise llm.LLMUnavailable("empty report")
        degraded = False
    except llm.LLMUnavailable:
        content = llm.local_period_report(label, facts)
        degraded = True

    # Keep first-generation persistence for existing clients. Regeneration is
    # always a candidate, including when someone saved during the model call.
    await lock_account(db, user.id)
    row = await _report(db, user.id, body.period_type, key)
    source = "local" if degraded else "ai"
    result = {"ok": True, "degraded": degraded, "facts": facts}
    if row:
        version = plan_receipts.version(row)
        _, token = plan_receipts.ticket(user, kind="report", period=[body.period_type, key], version=version,
                                        source=source, digest=hashlib.sha256(content.encode()).hexdigest())
        return {**result, "preview": True, "content_md": content, "source": source,
                "ticket": token, "version": version}
    row = Report(user_id=user.id, period_type=body.period_type, period_key=key, content_md=content,
                 source=source, ai_generated=not degraded)
    db.add(row)
    await db.commit()
    return {**result, "preview": False, **_describe(row)}
