"""Stats (heatmap/trend/weekly/procrastination) + backup export/import (M5)."""
from __future__ import annotations

import datetime as dt
import hashlib
import re
import sqlite3
import uuid
from collections import defaultdict
from typing import Literal
from contextlib import asynccontextmanager, contextmanager

from fastapi import Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, StrictBool
from sqlalchemy.exc import IntegrityError, OperationalError
from starlette.concurrency import run_in_threadpool
from sqlalchemy import Float, case, func, literal, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from ..route_group import RouteGroup
from ..auth import get_admin_user, get_current_user, get_current_user_or_cookie
from ..config import DATA_DIR, settings
from ..db import get_db
from ..models import Action, ActionStatus, Entry, EntryCategory, User
from ..services import backup, llm, long_term, prompts, storage
from ..services.execution import execution_review
from ..services.insights import review_impact
from . import knowledge

router = RouteGroup(prefix="/api/stats", tags=["stats"])


@router.get("/long-term")
async def long_term_review(unit: Literal["month", "quarter"] = "month",
                           user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)) -> dict:
    return await long_term.review(db, user.id, dt.date.today(), unit)


@router.get("/review-impact")
async def impact(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)) -> dict:
    return await review_impact(db, user.id, dt.date.today())


@router.get("/execution")
async def execution(
    days: int = 30, page: int = Query(1, ge=1),
    user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
) -> dict:
    if days not in (7, 30, 90):
        raise HTTPException(422, "请选择近 7、30 或 90 天")
    return await execution_review(db, user.id, dt.date.today(), days, page)


@router.get("/category/{category}")
async def category_stats(
    category: str,
    days: int = Query(30, ge=1),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Per-category mini stats (P0-2): e.g. 锻炼周时长、饮食健康度、作息睡眠。"""
    try:
        cat = EntryCategory(category)
    except ValueError:
        raise HTTPException(400, "unknown category")
    today = dt.date.today()
    start = dt.date.fromordinal(max(1, today.toordinal() - days + 1))
    scope = (Entry.user_id == user.id, Entry.primary_category == cat, Entry.is_private.is_(False),
             Entry.created_at >= start, Entry.created_at < today + dt.timedelta(days=1))

    def numeric(*keys):
        # Retain the original first-numeric-key semantics. Numeric-looking
        # strings are not measurements. The common empty case needs no JSON work.
        extra = Entry.extra_json
        cases = [(extra.is_(None) | (extra == "null"), None)]
        for key in keys:
            value = func.json_extract(extra, "$." + key)
            cases.append((func.typeof(value).in_(("integer", "real")), value.cast(Float)))
        return case(*cases)

    total, minutes, sleep, diet = (await db.execute(select(
        func.count(), func.sum(numeric("minutes", "duration", "时长")),
        func.avg(numeric("sleep_hours", "睡眠时长", "sleep")),
        func.avg(numeric("health", "健康度")),
    ).select_from(Entry).where(*scope))).one()
    recent = await db.execute(select(
        func.coalesce(func.nullif(Entry.title, ""), func.substr(Entry.content, 1, 30), ""),
        Entry.created_at,
    ).where(*scope).order_by(Entry.created_at.desc(), Entry.id).limit(10))
    return {
        "category": category, "days": days, "total": total,
        "minutes": round(minutes or 0),
        "avg_sleep": round(sleep, 1) if sleep is not None else None,
        "avg_diet_health": round(diet, 1) if diet is not None else None,
        "recent": [{"title": title, "date": stamp.date().isoformat()} for title, stamp in recent],
    }


@router.get("/heatmap")
async def heatmap(
    year: int | None = None,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """GitHub-style heatmap: date -> (actions done, entries count). Local dates."""
    y = year or dt.date.today().year
    if not 1 <= y <= 9998:
        raise HTTPException(422, "年份无效")
    start, end = dt.datetime(y, 1, 1), dt.datetime(y + 1, 1, 1)

    def counts(key, column, *filters):
        day = func.substr(column, 1, 10)
        return select(literal(key), day, func.count()).where(
            column >= start, column < end, *filters
        ).group_by(day)

    query = union_all(
        counts("actions", Action.done_at, Action.user_id == user.id, Action.status == ActionStatus.done),
        counts("entries", Entry.created_at, Entry.user_id == user.id, Entry.is_private.is_(False)),
    )
    result = {"year": y, "actions": {}, "entries": {}}
    for key, day, count in await db.execute(query):
        result[key][day] = count
    return result


@router.get("/trend")
async def trend(
    days: int = 30,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Per-day action completion (需求 #2): for each of the last N days,
    how many actions were scheduled and how many were completed."""
    today = dt.date.today()
    cutoff = today - dt.timedelta(days=days - 1)
    by_date: dict[str, dict] = {}
    for i in range(days):
        d = (cutoff + dt.timedelta(days=i)).isoformat()
        by_date[d] = {"planned": 0, "done": 0}
    rows = await db.execute(select(
        Action.date, func.count(), func.sum(case((Action.status == ActionStatus.done, 1), else_=0))
    ).where(Action.user_id == user.id, Action.date.between(cutoff, today),
            Action.status != ActionStatus.waiting).group_by(Action.date))
    for day, planned, done in rows:
        by_date[day.isoformat()] = {"planned": planned, "done": done}
    series = [
        {
            "date": d,
            "planned": v["planned"],
            "done": v["done"],
            "rate": round(v["done"] / v["planned"], 2) if v["planned"] else None,
        }
        for d, v in sorted(by_date.items())
    ]
    total_done = sum(v["done"] for v in by_date.values())
    total_planned = sum(v["planned"] for v in by_date.values())
    return {
        "series": series,
        "summary": {
            "done": total_done,
            "planned": total_planned,
            "rate": round(total_done / total_planned, 2) if total_planned else None,
        },
    }


@router.get("/procrastination")
async def procrastination(
    user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
) -> dict:
    """Debt / given-up / average postponement (P0-6 supporting stat)."""
    debt, given_up, average = (await db.execute(select(
        func.count().filter(Action.status == ActionStatus.debt),
        func.count().filter(Action.status == ActionStatus.given_up),
        func.avg(Action.postpone_count),
    ).where(Action.user_id == user.id))).one()
    return {"debt": debt, "given_up": given_up, "avg_postpone_count": round(average or 0, 2)}


@router.get("/weekly-report")
async def weekly_report(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    """AI weekly summary with template fallback."""
    # Same seven local calendar days as execution review. Debts have no done_at.
    today = dt.date.today()
    start = today - dt.timedelta(days=6)
    actions = (await db.scalars(select(Action).where(
        Action.user_id == user.id,
        ((Action.status == ActionStatus.done) & (Action.done_at >= start)
         & (Action.done_at < today + dt.timedelta(days=1)))
        | ((Action.status == ActionStatus.debt) & Action.date.between(start, today)),
    ).order_by(Action.date, Action.id))).all()
    done = [a for a in actions if a.status == ActionStatus.done]
    debts = [a for a in actions if a.status == ActionStatus.debt]
    facts = (
        f"近 7 天完成行动 {len(done)} 个，预计用时合计 {sum(a.minutes for a in done)} 分钟。"
        f"欠账 {len(debts)} 项，{', '.join(a.title for a in debts[:5]) or '无'}。"
    )
    try:
        data = await llm.generate_json(
            "weekly",
            prompts.WEEKLY,
            facts,
            {"w": facts[:100]},
            db,
        )
        report = data.get("report", facts)
    except llm.LLMUnavailable:
        advice = "建议为欠账行动安排明确时间段。" if debts else "下周继续检查待办进度。"
        report = f"(AI 不可用,离线模板){facts}{advice}"
    return {"facts": facts, "report": report}


# ---------- account backup ----------

BACKUP_DIR = DATA_DIR / "backups"
BACKUP_DIR.mkdir(parents=True, exist_ok=True)


@router.get("/backup-settings")
async def get_backup_settings(admin: User = Depends(get_admin_user), db: AsyncSession = Depends(get_db)):
    """本地自动备份设置（部署级配置，仅管理员）。"""
    from ..services import backup_auto

    return {
        **backup_auto.load_settings(),
        "keep": backup_auto.KEEP,
        "recent": backup_auto.recent_backups(),
        "accounts": await backup_auto.account_files(db),
    }


class BackupSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    auto_enabled: StrictBool


@router.put("/backup-settings")
async def save_backup_settings(body: BackupSettings, admin: User = Depends(get_admin_user), db: AsyncSession = Depends(get_db)):
    from ..services import backup_auto

    backup_auto.save_settings(body.auto_enabled)
    return await get_backup_settings(admin, db)


@router.post("/backup-verify/{user_id}")
async def verify_backup(user_id: int, admin: User = Depends(get_admin_user)):
    from ..services import backup_auto

    try:
        return await backup_auto.verify_checkpoint(user_id)
    except backup.BackupError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/backup-now")
async def run_local_backup(admin: User = Depends(get_admin_user)):
    """立即在本机备份全部账户并轮转。"""
    from . import knowledge
    from ..services import backup_auto

    return await backup_auto.run_nightly(knowledge.KNOWLEDGE_DIR, force=True)


def _export_target(uid):
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    return BACKUP_DIR / f"lifeos-export-user{uid}-{stamp}-{uuid.uuid4().hex[:8]}.db"


_progress: dict[int, dict] = {}


@contextmanager
def _operation(uid, stage):
    if uid in _progress:
        raise HTTPException(409, "本账户已有恢复或演练正在进行")
    state = _progress[uid] = {"stage": stage}
    try:
        yield state
    finally:
        _progress.pop(uid, None)


@router.get("/restore-progress")
async def restore_progress(user: User = Depends(get_current_user)):
    return _progress.get(user.id, {"stage": "idle"}).copy()


@router.post("/recovery-check")
async def recovery_check(user: User = Depends(get_current_user)):
    from ..services import backup_auto

    with _operation(user.id, "waiting") as state:
        return await backup_auto.recovery_check(_export_target(user.id), user.id, knowledge.KNOWLEDGE_DIR, state)


@router.post("/export")
async def export_backup(user: User = Depends(get_current_user)):
    target = _export_target(user.id)
    try:
        await run_in_threadpool(backup.export_snapshot, target, user.id, knowledge.KNOWLEDGE_DIR)
    except FileNotFoundError as exc:
        raise HTTPException(409, "有附件文件缺失，未生成不完整的备份") from exc
    except backup.BackupError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, "file": target.name, "version": backup.VERSION}


@router.get("/backups/{name}")
async def download_backup(name: str, user: User = Depends(get_current_user_or_cookie)):
    prefix = f"lifeos-export-user{user.id}-"
    if not re.fullmatch(rf"{prefix}[0-9]{{8}}-[0-9]{{6}}(?:-[0-9a-f]{{8}})?\.db", name):
        raise HTTPException(404, "找不到备份")
    path = BACKUP_DIR / name
    if not path.is_file():
        raise HTTPException(404, "找不到备份")
    return FileResponse(path, filename=name, media_type="application/octet-stream",
                        headers={"Cache-Control": "no-store"})


async def _form_chunks(file):
    while chunk := await file.read(backup.CHUNK):
        yield chunk


@asynccontextmanager
async def uploaded_snapshot(source):
    target = BACKUP_DIR / f".incoming-{uuid.uuid4().hex}.upload"
    raw = isinstance(source, Request)
    try:
        length = source.headers.get("content-length") if raw else source.size
        length = int(length) if length is not None else None
        if length is not None and length > backup.MAX_BYTES:
            raise HTTPException(413, "备份不能超过 256 MiB")
        storage.require_staging(BACKUP_DIR, length or 0)
        digest = hashlib.sha256()
        with target.open("xb") as stream:
            size = 0
            async for chunk in (source.stream() if raw else _form_chunks(source)):
                size += len(chunk)
                if size > backup.MAX_BYTES:
                    raise HTTPException(413, "备份不能超过 256 MiB")
                digest.update(chunk)
                stream.write(chunk)
        if not raw:
            await source.close()
        if length is not None and size != length:
            raise HTTPException(400, "上传的备份不完整，请重新选择文件")
        yield target, digest.hexdigest()
    except backup.BackupError as exc:
        raise HTTPException(400, str(exc)) from exc
    except (OSError, sqlite3.DatabaseError, OperationalError) as exc:
        if storage.disk_full(exc):
            raise HTTPException(507, "本机空间不足，请清理空间后重新检查") from exc
        if isinstance(exc, OSError):
            raise HTTPException(400, "无法写入恢复文件，请检查可用空间与文件冲突") from exc
        if isinstance(exc, OperationalError):
            raise
        raise HTTPException(400, "备份格式不完整或数据关系无效") from exc
    except (KeyError, IndexError, ValueError, TypeError, IntegrityError) as exc:
        raise HTTPException(400, "备份格式不完整或数据关系无效") from exc
    finally:
        target.unlink(missing_ok=True)


async def _preview(source, db):
    async with uploaded_snapshot(source) as (target, digest):
        preview = await run_in_threadpool(backup.inspect_snapshot, target)
        space = await storage.plan(db, target, preview, settings.files_dir, upload=True,
                                   entries_only=not preview["version"])
        return {**preview, "digest": digest, "space": space}


@router.post("/import/preview")
async def preview_backup(file: UploadFile = File(...), user: User = Depends(get_current_user),
                         db: AsyncSession = Depends(get_db)):
    return await _preview(file, db)


@router.put("/import/preview")
async def preview_stream(request: Request, user: User = Depends(get_current_user),
                         db: AsyncSession = Depends(get_db)):
    """Receive raw bytes without a second multipart spool of the same archive."""
    return await _preview(request, db)


@router.put("/import")
async def import_stream(request: Request, conflict: str = "skip", user: User = Depends(get_current_user),
                        db: AsyncSession = Depends(get_db)):
    digest = request.headers.get("x-lifeos-preview")
    if not digest:
        raise HTTPException(428, "请先检查所选备份")
    return await _import(request, conflict, user.id, db, digest)


@router.post("/import")
async def import_backup(
    conflict: str = "skip",
    file: UploadFile = File(...),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await _import(file, conflict, user.id, db)


async def _import(source, conflict, uid, db, expected=None):
    if conflict not in ("skip", "overwrite", "duplicate", "restore"):
        raise HTTPException(400, "无效的导入策略")
    async with uploaded_snapshot(source) as (target, digest):
        if expected and expected != digest:
            raise HTTPException(409, "文件已变化，请重新检查备份后再恢复")
        with _operation(uid, "checking") as state:
            if conflict == "restore":
                result = await backup.restore_snapshot(target, db, uid, knowledge.KNOWLEDGE_DIR, progress=state)
                return {"ok": True, **result}
            return await backup.import_entries(target, db, uid, conflict, state)
