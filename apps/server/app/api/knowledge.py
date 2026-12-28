"""个人知识库:领域/文件夹/笔记 CRUD + 图片上传与访问 (Markdown 嵌入)."""
from __future__ import annotations

import datetime as dt
import sqlite3
import uuid as _uuid
from pathlib import Path
from typing import Annotated

from fastapi import Depends, File, Header, HTTPException, Path as PathParam, Query, Response, UploadFile, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import delete, func, literal, or_, select, tuple_, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ..route_group import RouteGroup
from ..auth import get_current_user, get_current_user_or_cookie
from ..config import settings
from ..db import get_db
from ..services import storage
from ..models import CaptureReceipt, Goal, KnowledgeDomain, KnowledgeFolder, KnowledgeNote, User, version_timestamp
from .knowledge_delete import Collection, OpenTabs, collection_preview, delete_collection
from .plan_writes import lock_account
from .tasks import _owned  # reuse ownership helper (task-agnostic by model)

router = RouteGroup(prefix="/api/knowledge", tags=["knowledge"])


CollectionId = Annotated[int, PathParam(gt=0, le=2**63 - 1)]


class NameIn(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]


class ExistingDomainIn(NameIn):
    expected_domain_created_at: dt.datetime | None = None


class FolderMoveIn(BaseModel):
    domain_id: int = Field(gt=0)
    expected_folder_created_at: dt.datetime | None = None
    expected_domain_created_at: dt.datetime | None = None
    expected_source_id: int | None = Field(default=None, gt=0)


class NoteIn(BaseModel):
    expected_folder_created_at: dt.datetime | None = None
    request_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    goal_id: int | None = Field(default=None, gt=0)
    folder_id: int
    title: str = Field(min_length=1, max_length=256)
    content_md: str = ""


class NoteUpdateIn(BaseModel):
    expected_folder_created_at: dt.datetime | None = None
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


async def _note_page(db, uid, folder_id=None, before=None, before_id=None, folder_created_at=None):
    # A title page is independent of body size. A secondary id keeps ties from
    # older backups deterministic even after a newer note is inserted.
    n, f, d = KnowledgeNote, KnowledgeFolder, KnowledgeDomain
    # Keep the all-books scan in row order. An IN over every folder instead
    # makes SQLite revisit the same large table pages once per notebook.
    stmt = select(n.id, n.folder_id, n.title, n.updated_at, f.name.label("folder"), d.name.label("domain")).join(
        f, n.folder_id == f.id
    ).join(d, f.domain_id == d.id).where(n.user_id == uid, f.user_id == uid, d.user_id == uid)
    if folder_id is not None:
        stmt = stmt.where(n.folder_id == folder_id)
        if folder_created_at is not None:
            stmt = stmt.where(f.created_at == folder_created_at)
    if before is not None:
        stmt = stmt.where(tuple_(n.updated_at, n.id) < (before, before_id))
    stmt = stmt.order_by(n.updated_at.desc(), n.id.desc()).limit(51)
    rows = (await db.execute(stmt)).mappings().all()
    if not rows and folder_created_at is not None:
        # Distinguish the end of this notebook from a replacement with a
        # recycled SQLite id. Normal, non-empty pages need no extra lookup.
        await require_folder(db, uid, folder_id, folder_created_at)
    return {"notes": [dict(r) for r in rows[:50]], "has_more": len(rows) > 50}


@router.get("/library")
async def library(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)) -> dict:
    """Directory, counts and the first title page in one round trip. /tree stays unpaged."""
    uid = user.id
    d, f, n = KnowledgeDomain, KnowledgeFolder, KnowledgeNote
    counts = select(n.folder_id, func.count().label("size")).where(
        n.user_id == uid
    ).group_by(n.folder_id).subquery()
    query = select(d.id, d.name, d.created_at, f.id.label("folder_id"), f.name.label("folder"),
                   f.created_at.label("folder_created"), counts.c.size).outerjoin(
        f, (f.domain_id == d.id) & (f.user_id == uid)
    ).outerjoin(counts, counts.c.folder_id == f.id).where(d.user_id == uid).order_by(d.id, f.id)
    domains = {}
    total = 0
    for row in await db.execute(query):
        domain = domains.setdefault(row.id, {"id": row.id, "name": row.name, "created_at": row.created_at, "folders": []})
        if row.folder_id is not None:
            domain["folders"].append({"id": row.folder_id, "name": row.folder, "created_at": row.folder_created,
                                      "count": row.size or 0})
            total += row.size or 0
    return {"domains": list(domains.values()), "total": total, **await _note_page(db, uid)}


@router.get("/notes")
async def list_notes(
    folder_id: int | None = Query(None, ge=1, le=2**63 - 1),
    folder_created_at: dt.datetime | None = None,
    before: dt.datetime | None = None,
    before_id: int | None = Query(None, ge=1, le=2**63 - 1),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    if (before is None) != (before_id is None):
        raise HTTPException(422, "翻页需要上页末条笔记的更新时间和编号")
    if folder_created_at is not None and folder_id is None:
        raise HTTPException(422, "请同时提供笔记本编号。")
    return await _note_page(db, user.id, folder_id, before, before_id, folder_created_at)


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


def _ascii_case(term):
    return any("a" <= ch <= "z" or "A" <= ch <= "Z" for ch in term)


def _note_match(column, term):
    # SQLite LIKE already ignores ASCII case. Avoid allocating lowercased
    # copies of large Markdown bodies, and match punctuation literally.
    if _ascii_case(term):
        return column.contains(term, autoescape=True)
    return func.instr(column, term) > 0


def note_lookup(uid, term, limit, *, compact=False, cursor=None, include_position=False,
                folder_id=None, folder_created_at=None, title_only=False):
    # Reading a handful of titles never needs all note bodies, folders or domains.
    n = KnowledgeNote
    title_hit = _note_match(n.title, term) if term else None
    cols = [n.id, n.title, KnowledgeFolder.name.label("folder")]
    if not compact:
        cols.append(KnowledgeDomain.name.label("domain"))
        if term:
            cols.append(n.folder_id)
    if not compact or include_position:
        cols.append(n.updated_at)
        if term:
            cols.append((literal(True) if title_only else title_hit).label("title_hit"))
    query = select(*cols).select_from(KnowledgeNote).join(
        KnowledgeFolder, (KnowledgeNote.folder_id == KnowledgeFolder.id) & (KnowledgeFolder.user_id == uid)
    ).where(KnowledgeNote.user_id == uid)
    if not compact:
        query = query.join(KnowledgeDomain, (KnowledgeFolder.domain_id == KnowledgeDomain.id)
                           & (KnowledgeDomain.user_id == uid))
    if folder_id is not None:
        query = query.where(n.folder_id == folder_id)
        if folder_created_at is not None:
            query = query.where(KnowledgeFolder.created_at == folder_created_at)
    if title_only:
        query = query.where(title_hit)
        if cursor is not None:
            query = query.where(tuple_(n.updated_at, n.id) < cursor[1:])
    elif term:
        query = query.where(or_(title_hit, _note_match(n.content_md, term)))
        if cursor is not None:
            query = query.where(tuple_(title_hit, n.updated_at, n.id) < cursor)
        query = query.order_by(title_hit.desc())
    elif cursor is not None:
        query = query.where(tuple_(n.updated_at, n.id) < cursor)
    return query.order_by(KnowledgeNote.updated_at.desc(), KnowledgeNote.id.desc()).limit(limit)


async def _domain_target(db, user, domain_id, expected):
    await lock_account(db, user.id)
    domain = await _owned(db, KnowledgeDomain, domain_id, user)
    if expected is not None and domain.created_at != expected:
        raise HTTPException(412, "原领域已被替换，请刷新目录后重新选择。")
    return domain


async def require_folder(db: AsyncSession, uid: int, folder_id: int, expected: dt.datetime | None):
    """Match the actual notebook under the write lock, including reused SQLite IDs."""
    created = await db.scalar(select(KnowledgeFolder.created_at).where(
        KnowledgeFolder.user_id == uid, KnowledgeFolder.id == folder_id))
    if expected is not None and created != expected:
        raise HTTPException(412, "原笔记本已删除或被替换，请重新选择笔记本。")
    if created is None:
        raise HTTPException(404, "请选择本账户的笔记本。")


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
    domain_id: int, body: ExistingDomainIn, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    domain = await _domain_target(db, user, domain_id, body.expected_domain_created_at)
    domain.name = body.name
    await _commit_unique_name(db, "同名领域已存在")
    return {"ok": True}


@router.post("/{collection}/{item_id}/delete-preview")
async def preview_deletion(
    collection: Collection, item_id: CollectionId, response: Response, opened: OpenTabs | None = None,
    revision: str | None = Header(None, alias="X-LifeOS-Preview"),
    user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    response.headers["Cache-Control"] = "no-store"
    # SQLite's legacy transaction mode otherwise treats each SELECT as
    # a separate snapshot. A savepoint starts a real read transaction.
    async with db.begin_nested():
        snapshot = await collection_preview(db, user.id, collection, item_id, opened)
    if opened and opened.page and revision != snapshot["revision"]:
        raise HTTPException(409, "查看清单时目录或笔记已变化，请重新核对。")
    return snapshot


@router.delete("/domains/{domain_id}")
async def delete_domain(
    domain_id: CollectionId, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
    revision: str | None = Header(None, alias="X-LifeOS-Preview"),
):
    return await delete_collection(db, user.id, "domains", domain_id, revision)


# ---------- folder ----------

@router.post("/domains/{domain_id}/folders")
async def create_folder(
    domain_id: int,
    body: ExistingDomainIn,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await _domain_target(db, user, domain_id, body.expected_domain_created_at)
    f = KnowledgeFolder(user_id=user.id, domain_id=domain_id, name=body.name)
    db.add(f)
    await _commit_unique_name(db, "此领域下已有同名笔记本")
    await db.refresh(f)
    return {"id": f.id, "name": f.name, "created_at": f.created_at}


@router.get("/folders")
async def list_folders(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)) -> list[dict]:
    """A filing destination needs no note rows, counts or titles."""
    d, f = KnowledgeDomain, KnowledgeFolder
    query = select(f.id, f.name, f.created_at, d.name.label("domain")).join(
        d, d.id == f.domain_id
    ).where(f.user_id == user.id, d.user_id == user.id).order_by(d.id, f.id)
    return [dict(row) for row in (await db.execute(query)).mappings()]


@router.put("/folders/{folder_id}")
async def move_folder(
    folder_id: int, body: FolderMoveIn, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    await _domain_target(db, user, body.domain_id, body.expected_domain_created_at)
    folder = await _owned(db, KnowledgeFolder, folder_id, user)
    if ((body.expected_folder_created_at is not None and folder.created_at != body.expected_folder_created_at)
            or (body.expected_source_id is not None and folder.domain_id != body.expected_source_id)):
        raise HTTPException(412, "原笔记本已移动或被替换，请刷新目录后重新选择。")
    folder.domain_id = body.domain_id
    await _commit_unique_name(db, "目标领域已有同名笔记本，请选择其他领域")
    return {"ok": True}


@router.delete("/folders/{folder_id}")
async def delete_folder(
    folder_id: CollectionId, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
    revision: str | None = Header(None, alias="X-LifeOS-Preview"),
):
    return await delete_collection(db, user.id, "folders", folder_id, revision)


# ---------- note ----------

class NoteSearchIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    q: str = Field(min_length=1, max_length=120)
    limit: int = Field(default=40, ge=1, le=40)
    folder_id: int | None = Field(default=None, gt=0, le=2**63 - 1, strict=True)
    folder_created_at: dt.datetime | None = None
    title_only: bool = Field(default=False, strict=True)
    before_title: bool | None = Field(default=None, strict=True)
    before: dt.datetime | None = None
    before_id: int | None = Field(default=None, gt=0, le=2**63 - 1, strict=True)


@router.post("/search")
async def query_notes(body: NoteSearchIn, user: User = Depends(get_current_user),
                      db: AsyncSession = Depends(get_db)) -> dict:
    """Keep new clients' queries out of the URL and allow searches within one book."""
    if body.folder_created_at is not None and body.folder_id is None:
        raise HTTPException(422, "请同时提供笔记本编号。")
    if body.title_only and body.before_title is False:
        raise HTTPException(422, "请使用标题检索的翻页位置。")
    return await _search_notes(db, user.id, **body.model_dump())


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
    return await _search_notes(db, user.id, q, limit, before_title, before, before_id)


async def _search_notes(db, uid, q, limit, before_title, before, before_id, *,
                        folder_id=None, folder_created_at=None, title_only=False):
    cursor = (before_title, before, before_id)
    if all(value is None for value in cursor):
        cursor = None
    elif limit is None or any(value is None for value in cursor):
        raise HTTPException(422, "请同时提供页大小、标题命中标志、更新时间和笔记编号")
    term = q.strip()
    if not term:
        return [] if limit is None else {"notes": [], "next_cursor": None}

    # Order and limit metadata first. The outer query reads only the visible
    # hits and projects up to 121 characters, even for very large documents.
    hits = note_lookup(uid, term, limit + 1 if limit else 40, cursor=cursor, folder_id=folder_id,
                       folder_created_at=folder_created_at, title_only=title_only).subquery()
    stmt = select(hits)
    if not title_only:
        body = KnowledgeNote.content_md
        # SQLite lower() and LIKE both fold ASCII, preserving character offsets.
        position = func.instr(func.lower(body), func.lower(term)) if _ascii_case(term) else func.instr(body, term)
        # Leave room for the entire search term. SQLite substr is one-based.
        start = func.max(1, position - min(45, 120 - len(term)))
        stmt = stmt.add_columns(start.label("start"), func.substr(body, start, 121).label("excerpt")).join(
            KnowledgeNote, KnowledgeNote.id == hits.c.id)
    stmt = stmt.order_by(hits.c.title_hit.desc(), hits.c.updated_at.desc(), hits.c.id.desc())
    rows = await db.execute(stmt)
    results, last, next_cursor = [], None, None
    for row in rows:
        if limit and len(results) == limit:
            next_cursor = last
            break
        snippet = ""
        if not title_only:
            snippet = " ".join(row.excerpt[:120].split())
            if row.start > 1:
                snippet = "…" + snippet
            if len(row.excerpt) > 120:
                snippet += "…"
        results.append({
            "id": row.id, "folder_id": row.folder_id, "title": row.title, "updated_at": row.updated_at,
            "folder": row.folder, "domain": row.domain, "snippet": snippet,
        })
        if limit:
            last = {"before_title": row.title_hit, "before": row.updated_at, "before_id": row.id}
    return results if limit is None else {"notes": results, "next_cursor": next_cursor}


def _note_receipt(note: KnowledgeNote) -> dict:
    # A freshly flushed default still has tzinfo, while SQLite returns local
    # wall time. Keep the identity consistent across create, replay and GET.
    return {"id": note.id, "title": note.title, "updated_at": note.updated_at.isoformat(),
            "created_at": note.created_at.replace(tzinfo=None).isoformat()}


@router.post("/notes")
async def create_note(
    body: NoteIn, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    await lock_account(db, user.id)
    if body.request_id:
        # Serialize the receipt lookup and insert. Compare the current note, including
        # any remapped references after restore, without storing another copy of its text.
        receipt = await db.scalar(select(CaptureReceipt).where(
            CaptureReceipt.user_id == user.id, CaptureReceipt.request_id == body.request_id))
        if receipt:
            if receipt.kind != "kb-note":
                raise HTTPException(409, "此提交编号已用于其他内容，草稿已保留。")
            saved = await db.scalar(select(KnowledgeNote).where(
                KnowledgeNote.user_id == user.id, KnowledgeNote.id == receipt.note_id))
            if saved is None:
                raise HTTPException(409, "上次保存的笔记已删除，草稿已保留。")
            if (saved.folder_id, saved.goal_id, saved.title, saved.content_md) != (
                    body.folder_id, body.goal_id, body.title, body.content_md):
                raise HTTPException(409, "上次保存的笔记与当前草稿不同，请核对两个版本。",
                                    headers={"X-LifeOS-Note-Id": str(saved.id),
                                             "X-LifeOS-Created-At": saved.created_at.isoformat()})
            return _note_receipt(saved)
    await require_folder(db, user.id, body.folder_id, body.expected_folder_created_at)
    if body.goal_id is not None:
        await _owned(db, Goal, body.goal_id, user)
    n = KnowledgeNote(
        user_id=user.id, goal_id=body.goal_id, folder_id=body.folder_id,
        title=body.title, content_md=body.content_md,
    )
    db.add(n)
    await db.flush()
    if body.request_id:
        db.add(CaptureReceipt(user_id=user.id, kind="kb-note", request_id=body.request_id, note_id=n.id))
    result = _note_receipt(n)
    await db.commit()
    return result


@router.get("/notes/{note_id}")
async def get_note(
    note_id: int, expected_updated_at: dt.datetime | None = None,
    user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    query = select(KnowledgeNote, KnowledgeFolder.created_at).join(
        KnowledgeFolder, KnowledgeNote.folder_id == KnowledgeFolder.id
    ).where(KnowledgeNote.id == note_id, KnowledgeNote.user_id == user.id, KnowledgeFolder.user_id == user.id)
    if expected_updated_at is not None:
        query = query.where(KnowledgeNote.updated_at == expected_updated_at)
    pair = (await db.execute(query)).one_or_none()
    if pair is None:
        if expected_updated_at is not None:
            raise HTTPException(412, "这篇笔记已更新、删除或被替换，请刷新列表后重新选择。")
        raise HTTPException(404, "原笔记已删除。")
    n, folder_created_at = pair
    return {
        "id": n.id, "folder_id": n.folder_id, "title": n.title, "folder_created_at": folder_created_at,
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
    await lock_account(db, user.id)
    n = await _owned(db, KnowledgeNote, note_id, user)
    data = body.model_dump(exclude_none=True, exclude={"expected_updated_at", "expected_folder_created_at"})
    if "goal_id" in body.model_fields_set:
        if body.goal_id is not None:
            await _owned(db, Goal, body.goal_id, user)
        data["goal_id"] = body.goal_id
    if "folder_id" in data:
        await require_folder(db, user.id, data["folder_id"], body.expected_folder_created_at)
    # A restored timestamp or a process restart may be ahead of the wall clock.
    data["updated_at"] = version_timestamp(n.updated_at)
    stmt = update(KnowledgeNote).where(
        KnowledgeNote.id == note_id, KnowledgeNote.user_id == user.id,
        KnowledgeNote.updated_at == (body.expected_updated_at or n.updated_at),
    ).values(**data).execution_options(synchronize_session=False)
    if not (await db.execute(stmt)).rowcount:
        raise HTTPException(409, "笔记已有新版本，草稿已保留。请核对版本或另存为新笔记。")
    await db.refresh(n)
    await db.commit()
    return {"ok": True, "updated_at": n.updated_at.isoformat()}


@router.delete("/notes/{note_id}")
async def delete_note(
    note_id: int,
    expected_updated_at: dt.datetime | None = None,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    owned = KnowledgeNote.id == note_id, KnowledgeNote.user_id == user.id
    stmt = delete(KnowledgeNote).where(*owned)
    if expected_updated_at is not None:
        stmt = stmt.where(KnowledgeNote.updated_at == expected_updated_at)
    if not (await db.execute(stmt)).rowcount:
        if not await db.scalar(select(KnowledgeNote.id).where(*owned)):
            raise HTTPException(404, "原笔记已删除。")
        raise HTTPException(409, "笔记已有新版本，未删除。请核对列表后再操作。")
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
