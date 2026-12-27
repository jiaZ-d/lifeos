"""个人知识库:领域/文件夹/笔记 CRUD + 图片上传与访问 (Markdown 嵌入)."""
from __future__ import annotations

import datetime as dt
import sqlite3
import uuid as _uuid
from pathlib import Path
from typing import Annotated

from fastapi import Depends, File, HTTPException, Query, UploadFile, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import func, or_, select, tuple_, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ..route_group import RouteGroup
from ..auth import get_current_user, get_current_user_or_cookie
from ..config import settings
from ..db import get_db
from ..services import storage
from ..models import Goal, KnowledgeDomain, KnowledgeFolder, KnowledgeNote, User, version_timestamp
from .tasks import _owned  # reuse ownership helper (task-agnostic by model)

router = RouteGroup(prefix="/api/knowledge", tags=["knowledge"])


class NameIn(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]


class FolderMoveIn(BaseModel):
    domain_id: int = Field(gt=0)


class NoteIn(BaseModel):
    goal_id: int | None = Field(default=None, gt=0)
    folder_id: int
    title: str = Field(min_length=1, max_length=256)
    content_md: str = ""


class NoteUpdateIn(BaseModel):
    goal_id: int | None = Field(default=None, gt=0)
    expected_updated_at: dt.datetime | None = None
    title: str | None = Field(default=None, min_length=1, max_length=256)
    content_md: str | None = None
    folder_id: int | None = None  # move note


# ---------- tree ----------

@router.get("/tree")
async def get_tree(
    user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
) -> list[dict]:
    """Full tree: domains -> folders -> notes(list meta only)."""
    domains = (
        await db.execute(
            select(KnowledgeDomain).where(KnowledgeDomain.user_id == user.id).order_by(KnowledgeDomain.id)
        )
    ).scalars().all()
    folders = (
        await db.execute(
            select(KnowledgeFolder).where(KnowledgeFolder.user_id == user.id).order_by(KnowledgeFolder.id)
        )
    ).scalars().all()
    notes = (
        await db.execute(
            select(KnowledgeNote.id, KnowledgeNote.folder_id, KnowledgeNote.title, KnowledgeNote.updated_at)
            .where(KnowledgeNote.user_id == user.id).order_by(KnowledgeNote.updated_at.desc(), KnowledgeNote.id.desc())
        )
    ).all()
    notes_by_folder: dict[int, list] = {}
    for n in notes:
        notes_by_folder.setdefault(n.folder_id, []).append(
            {"id": n.id, "title": n.title, "updated_at": n.updated_at.isoformat()}
        )
    folders_by_domain: dict[int, list] = {}
    for f in folders:
        folders_by_domain.setdefault(f.domain_id, []).append(
            {"id": f.id, "name": f.name, "notes": notes_by_folder.get(f.id, [])}
        )
    return [
        {"id": d.id, "name": d.name, "folders": folders_by_domain.get(d.id, [])}
        for d in domains
    ]


async def _note_page(db, uid, folder_id=None, before=None, before_id=None):
    # A title page is independent of body size. A secondary id keeps ties from
    # older backups deterministic even after a newer note is inserted.
    n, f, d = KnowledgeNote, KnowledgeFolder, KnowledgeDomain
    stmt = select(n.id, n.folder_id, n.title, n.updated_at, f.name.label("folder"), d.name.label("domain")).join(
        f, (n.folder_id == f.id) & (f.user_id == uid)
    ).join(d, (f.domain_id == d.id) & (d.user_id == uid)).where(n.user_id == uid)
    if folder_id is not None:
        stmt = stmt.where(n.folder_id == folder_id)
    if before is not None:
        stmt = stmt.where(tuple_(n.updated_at, n.id) < (before, before_id))
    rows = (await db.execute(stmt.order_by(n.updated_at.desc(), n.id.desc()).limit(51))).mappings().all()
    return {"notes": [dict(r) for r in rows[:50]], "has_more": len(rows) > 50}


@router.get("/library")
async def library(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)) -> dict:
    """Directory, counts and the first title page in one round trip. /tree stays unpaged."""
    uid = user.id
    d, f, n = KnowledgeDomain, KnowledgeFolder, KnowledgeNote
    counts = select(n.folder_id, func.count().label("size")).where(
        n.user_id == uid
    ).group_by(n.folder_id).subquery()
    query = select(d.id, d.name, f.id.label("folder_id"), f.name.label("folder"), counts.c.size).outerjoin(
        f, (f.domain_id == d.id) & (f.user_id == uid)
    ).outerjoin(counts, counts.c.folder_id == f.id).where(d.user_id == uid).order_by(d.id, f.id)
    domains = {}
    total = 0
    for row in await db.execute(query):
        domain = domains.setdefault(row.id, {"id": row.id, "name": row.name, "folders": []})
        if row.folder_id is not None:
            domain["folders"].append({"id": row.folder_id, "name": row.folder, "count": row.size or 0})
            total += row.size or 0
    return {"domains": list(domains.values()), "total": total, **await _note_page(db, uid)}


@router.get("/notes")
async def list_notes(
    folder_id: int | None = Query(None, ge=1, le=2**63 - 1),
    before: dt.datetime | None = None,
    before_id: int | None = Query(None, ge=1, le=2**63 - 1),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    if (before is None) != (before_id is None):
        raise HTTPException(422, "翻页需要上页末条笔记的更新时间和编号")
    return await _note_page(db, user.id, folder_id, before, before_id)


# ---------- domain ----------

async def _commit_unique_name(db: AsyncSession, conflict: str) -> None:
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        if getattr(exc.orig, "sqlite_errorcode", None) == sqlite3.SQLITE_CONSTRAINT_UNIQUE:
            raise HTTPException(status.HTTP_409_CONFLICT, conflict) from exc
        raise


@router.get("/recent")
async def recent_notes(
    limit: int = 8,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[dict]:
    """最近更新的笔记(按 updated_at 倒序,含所属位置,用于快速再次打开)。"""
    limit = max(1, min(limit, 20))
    return [dict(r) for r in (await db.execute(note_lookup(user.id, "", limit))).mappings()]


def note_lookup(uid, term, limit, *, compact=False, cursor=None):
    # Reading a handful of titles never needs all note bodies, folders or domains.
    n = KnowledgeNote
    title_hit = n.title.icontains(term, autoescape=True) if term else None
    cols = [n.id, n.title, KnowledgeFolder.name.label("folder")]
    if not compact:
        cols.extend([KnowledgeNote.updated_at, KnowledgeDomain.name.label("domain")])
        if term:
            cols.extend([n.folder_id, title_hit.label("title_hit")])
    query = select(*cols).select_from(KnowledgeNote).join(
        KnowledgeFolder, (KnowledgeNote.folder_id == KnowledgeFolder.id) & (KnowledgeFolder.user_id == uid)
    ).where(KnowledgeNote.user_id == uid)
    if not compact:
        query = query.join(KnowledgeDomain, (KnowledgeFolder.domain_id == KnowledgeDomain.id)
                           & (KnowledgeDomain.user_id == uid))
    if term:
        query = query.where(or_(title_hit, n.content_md.icontains(term, autoescape=True)))
        if cursor is not None:
            query = query.where(tuple_(title_hit, n.updated_at, n.id) < cursor)
        query = query.order_by(title_hit.desc())
    return query.order_by(KnowledgeNote.updated_at.desc(), KnowledgeNote.id.desc()).limit(limit)


@router.post("/domains")
async def create_domain(
    body: NameIn, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    d = KnowledgeDomain(user_id=user.id, name=body.name)
    db.add(d)
    await _commit_unique_name(db, "同名领域已存在")
    await db.refresh(d)
    return {"id": d.id, "name": d.name}


@router.put("/domains/{domain_id}")
async def rename_domain(
    domain_id: int, body: NameIn, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    domain = await _owned(db, KnowledgeDomain, domain_id, user)
    domain.name = body.name
    await _commit_unique_name(db, "同名领域已存在")
    return {"ok": True}


@router.delete("/domains/{domain_id}")
async def delete_domain(
    domain_id: int, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    """Delete domain with all folders & notes (children first — raw FK has no
    ORM relationship, so unit-of-work ordering cannot be trusted here)."""
    d = await _owned(db, KnowledgeDomain, domain_id, user)
    from sqlalchemy import delete as sa_delete

    await db.execute(
        sa_delete(KnowledgeNote).where(
            KnowledgeNote.folder_id.in_(
                select(KnowledgeFolder.id).where(KnowledgeFolder.domain_id == domain_id)
            )
        )
    )
    await db.execute(sa_delete(KnowledgeFolder).where(KnowledgeFolder.domain_id == domain_id))
    await db.delete(d)
    await db.commit()
    return {"ok": True}


# ---------- folder ----------

@router.post("/domains/{domain_id}/folders")
async def create_folder(
    domain_id: int,
    body: NameIn,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await _owned(db, KnowledgeDomain, domain_id, user)
    f = KnowledgeFolder(user_id=user.id, domain_id=domain_id, name=body.name)
    db.add(f)
    await _commit_unique_name(db, "此领域下已有同名笔记本")
    await db.refresh(f)
    return {"id": f.id, "name": f.name}


@router.put("/folders/{folder_id}")
async def move_folder(
    folder_id: int, body: FolderMoveIn, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    folder = await _owned(db, KnowledgeFolder, folder_id, user)
    await _owned(db, KnowledgeDomain, body.domain_id, user)
    folder.domain_id = body.domain_id
    await _commit_unique_name(db, "目标领域已有同名笔记本，请选择其他领域")
    return {"ok": True}


@router.delete("/folders/{folder_id}")
async def delete_folder(
    folder_id: int, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    f = await _owned(db, KnowledgeFolder, folder_id, user)
    from sqlalchemy import delete as sa_delete

    await db.execute(sa_delete(KnowledgeNote).where(KnowledgeNote.folder_id == folder_id))
    await db.delete(f)
    await db.commit()
    return {"ok": True}


# ---------- note ----------

@router.get("/search")
async def search_notes(
    q: str = Query(min_length=1, max_length=120),
    limit: int | None = Query(None, ge=1, le=40),
    before_title: bool | None = None,
    before: dt.datetime | None = None,
    before_id: int | None = Query(None, ge=1, le=2**63 - 1),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[dict] | dict:
    cursor = (before_title, before, before_id)
    if all(value is None for value in cursor):
        cursor = None
    elif limit is None or any(value is None for value in cursor):
        raise HTTPException(422, "请同时提供页大小、标题命中标志、更新时间和笔记编号")
    term = q.strip()
    if not term:
        return [] if limit is None else {"notes": [], "next_cursor": None}

    # Sort lightweight hits first. Only retrieve bodies for the visible page,
    # in small batches so even a page of large documents has bounded memory.
    hits = note_lookup(user.id, term, limit + 1 if limit else 40, cursor=cursor).subquery()
    stmt = select(hits, KnowledgeNote.content_md).join(KnowledgeNote, KnowledgeNote.id == hits.c.id).order_by(
        hits.c.title_hit.desc(), hits.c.updated_at.desc(), hits.c.id.desc()
    )
    rows = await db.stream(stmt.execution_options(yield_per=5))
    results, last, next_cursor = [], None, None
    needle = term.lower()
    async for row in rows:
        if limit and len(results) == limit:
            next_cursor = last
            break
        index = row.content_md.lower().find(needle)
        start = max(0, index - 45)
        end = start + 120
        snippet = " ".join(row.content_md[start:end].split())
        if start:
            snippet = "…" + snippet
        if len(row.content_md) > end:
            snippet += "…"
        results.append({
            "id": row.id, "folder_id": row.folder_id, "title": row.title, "updated_at": row.updated_at,
            "folder": row.folder, "domain": row.domain, "snippet": snippet,
        })
        if limit:
            last = {"before_title": row.title_hit, "before": row.updated_at, "before_id": row.id}
    await rows.close()
    return results if limit is None else {"notes": results, "next_cursor": next_cursor}


@router.post("/notes")
async def create_note(
    body: NoteIn, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    await _owned(db, KnowledgeFolder, body.folder_id, user)
    if body.goal_id is not None:
        await _owned(db, Goal, body.goal_id, user)
    n = KnowledgeNote(
        user_id=user.id, goal_id=body.goal_id, folder_id=body.folder_id,
        title=body.title, content_md=body.content_md,
    )
    db.add(n)
    await db.commit()
    await db.refresh(n)
    return {"id": n.id, "title": n.title, "updated_at": n.updated_at.isoformat()}


@router.get("/notes/{note_id}")
async def get_note(
    note_id: int, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    n = await _owned(db, KnowledgeNote, note_id, user)
    return {
        "id": n.id, "folder_id": n.folder_id, "title": n.title,
        "content_md": n.content_md, "goal_id": n.goal_id,
        "created_at": n.created_at.isoformat(), "updated_at": n.updated_at.isoformat(),
    }


@router.put("/notes/{note_id}")
async def update_note(
    note_id: int,
    body: NoteUpdateIn,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    n = await _owned(db, KnowledgeNote, note_id, user)
    data = body.model_dump(exclude_none=True, exclude={"expected_updated_at"})
    if "goal_id" in body.model_fields_set:
        if body.goal_id is not None:
            await _owned(db, Goal, body.goal_id, user)
        data["goal_id"] = body.goal_id
    if "folder_id" in data:
        await _owned(db, KnowledgeFolder, data["folder_id"], user)
    # A restored timestamp or a process restart may be ahead of the wall clock.
    data["updated_at"] = version_timestamp(n.updated_at)
    stmt = update(KnowledgeNote).where(
        KnowledgeNote.id == note_id, KnowledgeNote.user_id == user.id,
        KnowledgeNote.updated_at == (body.expected_updated_at or n.updated_at),
    ).values(**data).execution_options(synchronize_session=False)
    if not (await db.execute(stmt)).rowcount:
        raise HTTPException(409, "笔记已有新版本，草稿已保留。再次保存可另存为新笔记。")
    await db.refresh(n)
    await db.commit()
    return {"ok": True, "updated_at": n.updated_at.isoformat()}


@router.delete("/notes/{note_id}")
async def delete_note(
    note_id: int, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    n = await _owned(db, KnowledgeNote, note_id, user)
    await db.delete(n)
    await db.commit()
    return {"ok": True}


# ---------- images ----------

KNOWLEDGE_DIR = Path(settings.files_dir) / "knowledge"


@router.post("/upload-image")
async def upload_image(
    file: UploadFile = File(...),
    user: User = Depends(get_current_user),
):
    """Upload an image for markdown embedding; returns its URL."""
    if not (file.filename or "").lower().endswith((".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp")):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "仅支持图片文件")
    user_dir = KNOWLEDGE_DIR / str(user.id)
    user_dir.mkdir(parents=True, exist_ok=True)
    name = f"{_uuid.uuid4().hex}_{file.filename}"
    if any(c in file.filename for c in "/\\:\x00"):
        raise HTTPException(400, "无效的图片名称")
    # Stage one directory above the folder read by account backup.
    async with storage.staged_upload(file, KNOWLEDGE_DIR) as temp:
        temp.replace(user_dir / name)
    return {"ok": True, "url": f"/api/knowledge/images/{user.id}/{name}"}


@router.get("/images/{user_id}/{name}")
async def get_image(user_id: int, name: str, user: User = Depends(get_current_user_or_cookie)):
    """Serve a knowledge image (owner-only). 支持 Cookie 鉴权:Markdown 预览中
    的 <img> 无法携带 Authorization 头,靠登录时写入的 lifeos_token Cookie 访问。"""
    if user_id != user.id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "无权访问他人图片")
    path = KNOWLEDGE_DIR / str(user_id) / name
    if not path.exists() or ".." in name or "/" in name or "\\" in name:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "图片不存在")
    return FileResponse(path)
