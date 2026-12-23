"""Stats (heatmap/trend/weekly/procrastination) + backup export/import (M5)."""
from __future__ import annotations

import datetime as dt
import json
import re
import sqlite3
import uuid
from collections import defaultdict
from typing import Literal
from contextlib import asynccontextmanager, contextmanager

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, StrictBool
from sqlalchemy.exc import IntegrityError
from starlette.concurrency import run_in_threadpool
from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth import get_admin_user, get_current_user, get_current_user_or_cookie
from ..config import DATA_DIR
from ..db import get_db
from ..models import Action, ActionStatus, Entry, EntryCategory, User
from ..services import backup, entry_index, llm, long_term
from ..services.execution import execution_review
from ..services.insights import review_impact
from . import knowledge

router = APIRouter(prefix="/api/stats", tags=["stats"])


@router.get("/long-term")
async def long_term_review(unit: Literal["month", "quarter"] = "month",
                           user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    return await long_term.review(db, user.id, dt.date.today(), unit)


@router.get("/review-impact")
async def impact(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    return await review_impact(db, user.id, dt.date.today())


@router.get("/execution")
async def execution(
    days: int = 30, page: int = Query(1, ge=1),
    user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    if days not in (7, 30, 90):
        raise HTTPException(422, "请选择近 7、30 或 90 天")
    return await execution_review(db, user.id, dt.date.today(), days, page)


@router.get("/category/{category}")
async def category_stats(
    category: str,
    days: int = 30,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Per-category mini stats (P0-2): e.g. 锻炼周时长、饮食健康度、作息睡眠。"""
    from ..models import EntryCategory

    try:
        cat = EntryCategory(category)
    except ValueError:
        raise HTTPException(400, "unknown category")
    entries = (
        await db.execute(
            select(Entry).where(
                Entry.user_id == user.id,
                Entry.primary_category == cat,
                Entry.is_private == False,  # noqa: E712
            )
        )
    ).scalars().all()

    def num(extra, *keys):
        if not extra:
            return None
        for k in keys:
            v = extra.get(k)
            if isinstance(v, (int, float)):
                return float(v)
        return None

    total = len(entries)
    minutes = sum(num(e.extra_json, "minutes", "duration", "时长") or 0 for e in entries)
    sleep = [num(e.extra_json, "sleep_hours", "睡眠时长", "sleep") for e in entries]
    sleep = [s for s in sleep if s is not None]
    diet = [num(e.extra_json, "health", "健康度") for e in entries]
    diet = [d for d in diet if d is not None]
    return {
        "category": category,
        "days": days,
        "total": total,
        "minutes": round(minutes),
        "avg_sleep": round(sum(sleep) / len(sleep), 1) if sleep else None,
        "avg_diet_health": round(sum(diet) / len(diet), 1) if diet else None,
        "recent": [
            {"title": e.title or (e.content or "")[:30], "date": e.created_at.date().isoformat()}
            for e in sorted(entries, key=lambda x: x.created_at, reverse=True)[:10]
        ],
    }


@router.get("/heatmap")
async def heatmap(
    year: int | None = None,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """GitHub-style heatmap: date -> (actions done, entries count). Local dates."""
    y = year or dt.date.today().year
    if not 1 <= y <= 9998:
        raise HTTPException(422, "年份无效")
    start, end = dt.datetime(y, 1, 1), dt.datetime(y + 1, 1, 1)

    async def counts(column, *filters):
        day = func.substr(column, 1, 10)
        rows = await db.execute(select(day, func.count()).where(
            column >= start, column < end, *filters
        ).group_by(day))
        return dict(rows.all())

    return {
        "year": y,
        "actions": await counts(Action.done_at, Action.user_id == user.id, Action.status == ActionStatus.done),
        "entries": await counts(Entry.created_at, Entry.user_id == user.id, Entry.is_private.is_(False)),
    }


@router.get("/trend")
async def trend(
    days: int = 30,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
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
    ).where(Action.user_id == user.id, Action.date.between(cutoff, today)).group_by(Action.date))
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
):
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
    now = dt.datetime.now(dt.timezone.utc)
    week_ago = now - dt.timedelta(days=7)
    actions = (
        await db.execute(
            select(Action).where(Action.user_id == user.id, Action.done_at >= week_ago)
        )
    ).scalars().all()
    done = [a for a in actions if a.status == ActionStatus.done]
    debts = [a for a in actions if a.status == ActionStatus.debt]
    facts = (
        f"本周完成行动 {len(done)} 个,预计用时合计 {sum(a.minutes for a in done)} 分钟;"
        f"欠账 {len(debts)} 项:{', '.join(a.title for a in debts[:5]) or '无'}。"
    )
    try:
        data = await llm.generate_json(
            "weekly",
            "你是效率教练。基于事实写 150 字以内周报,含完成情况、拖延点、下周建议。只输出 JSON:{\"report\":str}",
            facts,
            {"w": facts[:100]},
            db,
        )
        report = data.get("report", facts)
    except llm.LLMUnavailable:
        report = f"(AI 不可用,离线模板){facts}建议:为欠账行动安排明确时间段。"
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


@router.post("/import/preview")
async def preview_backup(file: UploadFile = File(...), user: User = Depends(get_current_user)):
    async with uploaded_snapshot(file) as target:
        return backup.inspect_snapshot(target)


@asynccontextmanager
async def uploaded_snapshot(file: UploadFile):
    target = BACKUP_DIR / f".incoming-{uuid.uuid4().hex}.upload"
    try:
        with target.open("xb") as stream:
            size = 0
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > backup.MAX_BYTES:
                    raise HTTPException(413, "备份不能超过 256 MiB")
                stream.write(chunk)
        yield target
    except backup.BackupError as exc:
        raise HTTPException(400, str(exc)) from exc
    except OSError as exc:
        raise HTTPException(400, "无法写入恢复文件，请检查可用空间与文件冲突") from exc
    except (KeyError, IndexError, ValueError, TypeError, sqlite3.DatabaseError, IntegrityError) as exc:
        raise HTTPException(400, "备份格式不完整或数据关系无效") from exc
    finally:
        target.unlink(missing_ok=True)


@router.post("/import")
async def import_backup(
    conflict: str = "skip",
    file: UploadFile = File(...),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    if conflict not in ("skip", "overwrite", "duplicate", "restore"):
        raise HTTPException(400, "无效的导入策略")
    async with uploaded_snapshot(file) as target:
        if conflict == "restore":
            with _operation(user.id, "checking") as state:
                result = await backup.restore_snapshot(target, db, user.id, knowledge.KNOWLEDGE_DIR, progress=state)
            return {"ok": True, **result}
        rows = backup.legacy_entries(target)
        imported = skipped = 0
        for row in rows:
            if row["is_private"]:
                skipped += 1
                continue
            created = dt.datetime.fromisoformat(row["created_at"])
            existing = select(Entry).where(
                Entry.user_id == user.id, Entry.created_at == created, Entry.is_private.is_(False)
            )
            if conflict == "overwrite":
                for entry in (await db.scalars(existing)).all():
                    await db.delete(entry)
            elif conflict == "skip" and await db.scalar(existing.where(Entry.title == row["title"]).limit(1)):
                skipped += 1
                continue
            values = {name: row[name] for name in ("primary_category", "title", "content", "mood", "ai_allowed")}
            for name in ("categories", "tags", "extra_json"):
                values[name] = json.loads(row[name]) if row[name] else None
            entry = Entry(user_id=user.id, created_at=created, updated_at=dt.datetime.fromisoformat(row["updated_at"]),
                          attachments=[], **values)
            db.add(entry)
            await db.flush()
            await entry_index.upsert(db, entry.id, entry)
            imported += 1
        await db.commit()
        return {"ok": True, "imported": imported, "skipped": skipped, "conflict": conflict}
