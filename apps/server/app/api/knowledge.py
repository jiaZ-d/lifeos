"""个人知识库:领域/文件夹/笔记 CRUD + 图片上传与访问 (Markdown 嵌入)."""
from __future__ import annotations

import datetime as dt
import sqlite3
import uuid as _uuid
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth import get_current_user, get_current_user_or_cookie
from ..config import settings
from ..db import get_db
from ..models import Goal, KnowledgeDomain, KnowledgeFolder, KnowledgeNote, User
from .tasks import _owned  # reuse ownership helper (task-agnostic by model)

router = APIRouter(prefix="/api/knowledge", tags=["knowledge"])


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
):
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
            .where(KnowledgeNote.user_id == user.id).order_by(KnowledgeNote.updated_at.desc())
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
):
    """最近更新的笔记(按 updated_at 倒序,含所属位置,用于快速再次打开)。"""
    limit = max(1, min(limit, 20))
    notes = (
        await db.execute(
            select(KnowledgeNote)
            .where(KnowledgeNote.user_id == user.id)
            .order_by(KnowledgeNote.updated_at.desc())
            .limit(limit)
        )
    ).scalars().all()
    folders = {
        f.id: f
        for f in (
            await db.execute(select(KnowledgeFolder).where(KnowledgeFolder.user_id == user.id))
        ).scalars().all()
    }
    domains = {
        d.id: d.name
        for d in (
            await db.execute(select(KnowledgeDomain).where(KnowledgeDomain.user_id == user.id))
        ).scalars().all()
    }
    return [
        {
            "id": n.id,
            "title": n.title,
            "updated_at": n.updated_at.isoformat(),
            "domain": domains.get(folders[n.folder_id].domain_id, "") if n.folder_id in folders else "",
            "folder": folders[n.folder_id].name if n.folder_id in folders else "",
        }
        for n in notes
    ]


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
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    term = q.strip()
    if not term:
        return []
    title_match = KnowledgeNote.title.icontains(term, autoescape=True)
    body_match = KnowledgeNote.content_md.icontains(term, autoescape=True)
    rows = (await db.execute(
        select(
            KnowledgeNote.id, KnowledgeNote.folder_id, KnowledgeNote.title, KnowledgeNote.updated_at, KnowledgeNote.content_md,
            KnowledgeFolder.name.label("folder"), KnowledgeDomain.name.label("domain"),
        )
        .join(KnowledgeFolder, KnowledgeNote.folder_id == KnowledgeFolder.id)
        .join(KnowledgeDomain, KnowledgeFolder.domain_id == KnowledgeDomain.id)
        .where(KnowledgeNote.user_id == user.id, or_(title_match, body_match))
        .order_by(title_match.desc(), KnowledgeNote.updated_at.desc(), KnowledgeNote.id.desc())
        .limit(40)
    )).all()
    results = []
    for row in rows:
        index = row.content_md.lower().find(term.lower())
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
    return results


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
    (user_dir / name).write_bytes(await file.read())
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
