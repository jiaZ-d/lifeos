"""Collect authorized examples, preview and save editable period reports."""
from __future__ import annotations

import datetime as dt
import hashlib

from fastapi import Depends, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth import get_current_user
from ..db import get_db
from ..models import Action, ActionStatus, Entry, Report, User
from ..route_group import RouteGroup
from ..services import llm, periods, plan_receipts, prompts, report_samples, scope
from .plan_writes import lock_account

router = RouteGroup(prefix="/api/timeline/reports", tags=["timeline"])


class ReportGenIn(BaseModel):
    period_type: str  # week | month | year
    period_key: str   # e.g. 2026-W42 / 2026-10 / 2026
    force_refresh: bool = False
    compact: bool = False  # browser needs counts, not a second copy of all excerpts
    local_only: bool = Field(False, strict=True)
    expected_sample: str | None = Field(None, pattern=r"^[a-f0-9]{64}$")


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


@router.get("/{period_type}/{period_key}")
async def get_report(
    period_type: str, period_key: str,
    user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    return _describe(await _report(db, user.id, period_type, period_key))


@router.put("/{period_type}/{period_key}")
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


@router.post("/{period_type}/{period_key}/restore")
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


async def _collect_facts(db: AsyncSession, user: User, start: dt.date, end: dt.date, view: str, compact: bool):
    filters = (Entry.user_id == user.id, Entry.created_at >= dt.datetime.combine(start, dt.time.min),
               Entry.created_at < dt.datetime.combine(end, dt.time.min))
    visible = await scope.ai_entry_condition(db, user.id)
    totals = (await db.execute(select(
        Entry.primary_category, func.count().label("total"), func.count().filter(visible).label("allowed")
    ).where(*filters).group_by(Entry.primary_category))).all()
    counts = {row.primary_category.value: row.allowed for row in totals if row.allowed}
    selected = report_samples.model_positions(counts)
    local = {name: report_samples.spread(n, report_samples.LOCAL_PER_CATEGORY) for name, n in counts.items()}
    examples, samples, all_entries = [], [], []

    if counts:
        # Rank authorized IDs only. Resolve titles or body prefixes *after*
        # sampling, including for a large period or very large Markdown text.
        order = (Entry.created_at, Entry.id)
        position = func.row_number().over(partition_by=Entry.primary_category, order_by=order)
        ranked = select(Entry.id, Entry.primary_category, position.label("position")).where(
            *filters, visible).subquery()
        prefix = func.substr(func.coalesce(func.nullif(Entry.title, ""), Entry.content, ""), 1, 60)
        query = select(ranked.c.primary_category, ranked.c.position, prefix.label("brief")).join(
            Entry, Entry.id == ranked.c.id).order_by(*order)
        if compact and sum(counts.values()) > report_samples.MODEL_LIMIT:
            query = query.where(or_(*(
                (ranked.c.primary_category == key) & ranked.c.position.in_(sorted(selected[key] | local[key]))
                for key in counts
            )))
        for row in await db.execute(query):
            key = row.primary_category.value
            if row.position in selected[key]:
                samples.append([key, row.brief])
            if row.position in local[key]:
                examples.append([key, row.brief])
            if not compact:
                all_entries.append([key, row.brief])

    actions = (await db.execute(select(
        func.count(), func.sum(Action.minutes), func.count(Action.actual_minutes), func.sum(Action.actual_minutes),
    ).where(Action.user_id == user.id, Action.done_at >= start, Action.done_at < end,
            Action.status == ActionStatus.done))).one()
    facts = {
        "period": f"{view} {periods.period_key(start, view)}",
        "period_label": periods.period_label(start, end, view),
        "category_counts": counts,
        "period_count": sum(row.total for row in totals),
        "total_entries": sum(counts.values()),
        "sample_size": len(samples),
        "done_actions": actions[0],
        "estimated_minutes": actions[1] or 0,
        "recorded_actions": actions[2],
        "actual_minutes": actions[3] or 0,
    }
    if not compact:
        facts.update(sample="\n".join(f"[{key}] {brief}" for key, brief in samples), entries=all_entries)
    return facts, samples, examples


def _report_period(period_type, key):
    try:
        if period_type == "week":
            day = dt.date.fromisocalendar(int(key[:4]), int(key[6:]), 1)
        elif period_type == "month":
            day = dt.date(int(key[:4]), int(key[5:]), 1)
        elif period_type == "year":
            day = dt.date(int(key), 6, 1)
        else:
            raise HTTPException(400, "请选择周报、月报或年报。")
    except (ValueError, OverflowError):
        raise HTTPException(400, "报告周期格式有误。")
    if key != periods.period_key(day, period_type) or day.year > 9998:
        raise HTTPException(422, "报告周期无效，请重新选择。")
    return periods.period_range(day, period_type)


def _model_message(facts, samples):
    sample = "\n".join(f"[{key}] {brief}" for key, brief in samples)
    return (f"周期:{facts['period']}\n分类统计:{prompts.canonical(facts['category_counts'])}"
            f"\n记录数:{facts['total_entries']}\n记录摘录:\n{sample or '(该周期无记录)'}")


def _sample_revision(uid, message):
    # Bind only the data that would actually be sent, not unrelated local
    # tasks or the titles of private or excluded entries.
    return hashlib.sha256(f"{uid}\n{message}".encode()).hexdigest()


@router.get("/{period_type}/{period_key}/sample")
async def review_report_sample(
    period_type: str, period_key: str, response: Response,
    user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    """Read-only preview. No model, report write or saved sample."""
    response.headers["Cache-Control"] = "no-store"
    start, end = _report_period(period_type, period_key)
    async with db.begin_nested():
        facts, samples, _ = await _collect_facts(db, user, start, end, period_type, True)
    return {
        "total_entries": facts["total_entries"], "category_counts": facts["category_counts"],
        "samples": samples, "revision": _sample_revision(user.id, _model_message(facts, samples)),
    }


@router.post("/local")
async def generate_local_report(
    body: ReportGenIn,
    user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    # A distinct path also fails closed if updated assets are served by a
    # pre-upgrade process which would ignore a new input field.
    return await generate_report(body.model_copy(update={"local_only": True}), user, db)


@router.post("/generate")
async def generate_report(
    body: ReportGenIn,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """AI generates the report for a period; user can then edit via PUT."""
    key = body.period_key
    start, end = _report_period(body.period_type, key)
    # Counts, permissions and examples must describe the same snapshot.
    # Release it before contacting a model or waiting on the account writer.
    async with db.begin_nested():
        facts, samples, examples = await _collect_facts(db, user, start, end, body.period_type, body.compact)

    label = {"week": "周报", "month": "月报", "year": "年报"}[body.period_type]
    content = None
    if not body.local_only:
        user_msg = _model_message(facts, samples)
        if body.expected_sample and body.expected_sample != _sample_revision(user.id, user_msg):
            raise HTTPException(412, "授权统计或摘录有变化，本次未发送。请重新核对摘录。")
        if samples:
            try:
                data = await llm.generate_json(f"report_{body.period_type}", prompts.period_report(label),
                                               user_msg, {"k": key}, db)
                content = data.get("report")
            except llm.LLMUnavailable:
                pass
    local = not isinstance(content, str) or not content.strip()
    if local:
        content = llm.local_period_report(label, {**facts, "entries": examples})

    # Keep first-generation persistence for existing clients. Regeneration is
    # always a candidate, including when someone saved during the model call.
    await lock_account(db, user.id)
    row = await _report(db, user.id, body.period_type, key)
    source = "local" if local else "ai"
    result = {"ok": True, "degraded": local and not body.local_only, "facts": facts}
    if row:
        version = plan_receipts.version(row)
        _, token = plan_receipts.ticket(user, kind="report", period=[body.period_type, key], version=version,
                                        source=source, digest=hashlib.sha256(content.encode()).hexdigest())
        return {**result, "preview": True, "content_md": content, "source": source,
                "ticket": token, "version": version}
    row = Report(user_id=user.id, period_type=body.period_type, period_key=key, content_md=content,
                 source=source, ai_generated=not local)
    db.add(row)
    await db.commit()
    return {**result, "preview": False, **_describe(row)}
