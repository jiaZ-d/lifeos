"""Review a knowledge collection and delete only the version that was reviewed."""
import datetime as dt
import hashlib
import json
from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import KnowledgeDomain as Domain, KnowledgeFolder as Folder, KnowledgeNote as Note
from .plan_writes import lock_account

Collection = Literal["domains", "folders"]
ItemId = Annotated[int, Field(gt=0, le=2**63 - 1, strict=True)]


PAGE_SIZE = 10


class OpenTabs(BaseModel):
    """Find open notes even if another window moved them since the list loaded."""
    model_config = ConfigDict(extra="forbid")
    note_ids: set[ItemId] = Field(default_factory=set, max_length=512)
    folder_ids: set[ItemId] = Field(default_factory=set, max_length=512)
    page: int | None = Field(None, gt=0, le=2**31 - 1, strict=True)
    members: Literal["notes", "folders"] = "notes"


def _folders(uid, kind, key):
    return (Folder.user_id == uid, Folder.id == key if kind == "folders" else Folder.domain_id == key)


def _notes(uid, kind, key):
    if kind == "folders":
        return Note.user_id == uid, Note.folder_id == key
    ids = select(Folder.id).where(*_folders(uid, kind, key))
    return Note.user_id == uid, Note.folder_id.in_(ids)


async def _preview_rows(db, uid, kind, key, books):
    metadata = func.json_array(Note.id, Note.folder_id, Note.title, Note.updated_at, Note.created_at, Note.goal_id)
    query = select(Note.id, metadata).order_by(Note.updated_at.desc(), Note.id.desc())
    filters = _notes(uid, kind, key)
    if kind == "domains" and books > 1:
        # Two covering counts, no note text. Jumping from notebook to
        # notebook revisits the same table pages in a densely interleaved
        # library. Keep indexed seeks for small subsets and single books.
        count = select(func.count()).select_from(Note)
        included = count.where(*filters).scalar_subquery()
        all_notes = count.where(Note.user_id == uid).scalar_subquery()
        if await db.scalar(select(included * 2 >= all_notes)):
            return query.join(Folder, Note.folder_id == Folder.id).where(
                Note.user_id == uid, *_folders(uid, kind, key))
    return query.where(*filters)


async def collection_preview(db: AsyncSession, uid: int, kind: Collection, key: int,
                             opened: OpenTabs | None = None, *, details: bool = True) -> dict:
    # Call inside a read transaction or after acquiring the SQLite writer.
    scope = select(Domain.id, Domain.name, Domain.created_at).where(Domain.user_id == uid)
    if kind == "folders":
        scope = scope.join(Folder, Folder.domain_id == Domain.id).where(*_folders(uid, kind, key))
    else:
        scope = scope.where(Domain.id == key)
    parent = (await db.execute(scope)).one_or_none()
    if parent is None:
        raise HTTPException(404, "原目录已不存在，请刷新后查看。")

    digest = hashlib.sha256()

    def add(row):
        # Encode each metadata tuple separately. Names may contain delimiters or newlines.
        digest.update(json.dumps(tuple(row), ensure_ascii=False, default=str).encode("utf-8"))
        digest.update(b"\n")

    add((uid, kind, key, *parent))
    result = {
        "id": key, "name": parent.name, "created_at": parent.created_at,
        "domain_id": parent.id, "domain": parent.name,
        "folder_count": 0, "folders": [],
        "affected_notes": [], "affected_folders": [],
    }
    page = opened.page if opened else None
    list_books = opened is not None and opened.members == "folders"
    if list_books and (kind != "domains" or page is None):
        raise HTTPException(422, "请指定领域及笔记本清单页码。")
    start = (page - 1) * PAGE_SIZE if page else 0
    end = start + (PAGE_SIZE if page else 3)
    shown = []
    folders = select(Folder.id, Folder.name, Folder.created_at).where(*_folders(uid, kind, key)).order_by(Folder.id)
    async for row in await db.stream(folders.execution_options(yield_per=128)):
        add(row)
        if list_books and start <= result["folder_count"] < end:
            shown.append({"id": row.id, "name": row.name})
        result["folder_count"] += 1
        if kind == "folders":
            result.update(name=row.name, created_at=row.created_at)
        if len(result["folders"]) < 3:
            result["folders"].append(row.name)
        if opened and row.id in opened.folder_ids:
            result["affected_folders"].append(row.id)

    # A body change advances updated_at. Include goal_id because SQLite may
    # detach a deleted goal without advancing that timestamp. Never read Markdown.
    # Serialize in SQLite and hash in batches. Only decode the visible rows.
    # The same signature covers all pages, including changes outside the sample.
    notes = await _preview_rows(db, uid, kind, key, result["folder_count"])
    stream = await db.stream(notes.execution_options(yield_per=256))
    watched = opened.note_ids if opened else set()
    count = 0
    async for batch in stream.partitions():
        for note_id, encoded in batch:
            digest.update(encoded.encode("utf-8"))
            if note_id in watched:
                result["affected_notes"].append(note_id)
            if details and not list_books and start <= count < end:
                _, folder_id, title, updated, _, _ = json.loads(encoded)
                shown.append({"id": note_id, "title": title, "folder_id": folder_id,
                              "updated_at": dt.datetime.fromisoformat(updated)})
            count += 1
    result["note_count"] = count
    if list_books and shown:
        # Empty notebooks are also part of the deletion. Count just this page
        # through the existing (user_id, folder_id) index.
        ids = [row["id"] for row in shown]
        counts = dict((await db.execute(select(Note.folder_id, func.count()).where(
            Note.user_id == uid, Note.folder_id.in_(ids)
        ).group_by(Note.folder_id))).all())
        for row in shown:
            row["note_count"] = counts.get(row["id"], 0)
    elif kind == "domains" and shown and (page or result["folder_count"] > 1):
        names = dict((await db.execute(select(Folder.id, Folder.name).where(
            *_folders(uid, kind, key), Folder.id.in_({row["folder_id"] for row in shown})
        ))).all())
        for row in shown:
            row["folder"] = names[row["folder_id"]]
    if page:
        total = result["folder_count"] if list_books else count
        result.update(members=shown, page=page, pages=(total + PAGE_SIZE - 1) // PAGE_SIZE)
    else:
        result["recent"] = shown
    return {**result, "revision": digest.hexdigest()}


async def delete_collection(db: AsyncSession, uid: int, kind: Collection, key: int, revision: str | None):
    if not revision:
        target = Folder if kind == "folders" else Domain
        if not await db.scalar(select(target.id).where(target.id == key, target.user_id == uid)):
            raise HTTPException(404, "原目录已不存在，请刷新后查看。")
        raise HTTPException(428, "请刷新页面，先核对要删除的内容。")
    await lock_account(db, uid)
    current = await collection_preview(db, uid, kind, key, details=False)
    if revision != current["revision"]:
        raise HTTPException(409, "目录或笔记已变化，未删除任何内容。请重新核对。")
    try:
        # Children first, with explicit ownership filters at every level.
        removed = await db.execute(delete(Note).where(*_notes(uid, kind, key)).execution_options(
            synchronize_session=False))
        books = await db.execute(delete(Folder).where(*_folders(uid, kind, key)))
        if removed.rowcount != current["note_count"] or books.rowcount != current["folder_count"]:
            raise HTTPException(409, "目录中的内容已变化，未删除任何内容。")
        if kind == "domains":
            await db.execute(delete(Domain).where(Domain.id == key, Domain.user_id == uid))
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(409, "目录中还有关联内容，未删除任何内容。请重新核对。") from exc
    return {"ok": True, "note_count": current["note_count"], "folder_count": current["folder_count"]}
