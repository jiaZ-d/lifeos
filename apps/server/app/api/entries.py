"""Entries: six-category journal CRUD, privacy encryption, FTS5 search (M1a/M1b)."""
from __future__ import annotations

import asyncio
import datetime as dt
import io
import json
import re
from pathlib import Path

from cryptography.exceptions import InvalidTag
from fastapi import Depends, File, Form, HTTPException, Query, Response, UploadFile, status
from pydantic import BaseModel, Field
from sqlalchemy import delete, select, text, tuple_, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from ..route_group import RouteGroup
from .. import schemas
from ..auth import get_current_user
from ..db import get_db
from ..models import CaptureReceipt, Entry, EntryCategory, Goal, PrivacySetting, User, version_timestamp
from .tasks import _owned
from ..services import crypto, entry_index, storage

router = RouteGroup(prefix="/api/entries", tags=["entries"])

PRIVATE_NULLABLE = ("title", "content", "mood", "tags", "extra_json")  # clarify-3


def _category_values(categories: list[str]) -> list[EntryCategory]:
    return [EntryCategory(c) for c in categories]


def _to_out(e) -> schemas.EntryOut:
    # Even a legacy import with inconsistent plaintext fields must stay
    # masked. Only the PIN-verified paths overlay the decrypted values.
    return schemas.EntryOut(
        id=e.id, goal_id=None if e.is_private else e.goal_id,
        categories=e.categories or [],
        primary_category=e.primary_category.value if e.primary_category else "",
        title=None if e.is_private else e.title,
        content=None if e.is_private else e.content,
        mood=None if e.is_private else e.mood,
        tags=None if e.is_private else e.tags,
        attachments=e.attachments,
        is_private=e.is_private,
        ai_allowed=e.ai_allowed,
        extra_json=None if e.is_private else e.extra_json,
        created_at=e.created_at,
        updated_at=e.updated_at,
    )


@router.post("", response_model=schemas.EntryOut)
async def create_entry(
    body: schemas.EntryIn,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    if body.goal_id is not None:
        if body.is_private:
            raise HTTPException(422, "私密记录不能关联目标")
        await _owned(db, Goal, body.goal_id, user)
    cats = _category_values(body.categories)
    dek = None
    if body.is_private:
        if not body.pin:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "pin required for private entries")
        keys = (
            await db.execute(
                text("SELECT * FROM user_keys WHERE user_id = :u"), {"u": user.id}
            )
        ).mappings().first()
        if keys is None:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Set up PIN first (POST /api/auth/pin/setup)")
        if not crypto.verify_pin(body.pin, keys["pin_verify_salt"], keys["pin_verify_hash"]):
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Wrong PIN")
        dek = crypto.unwrap_dek(keys["wrapped_dek"], body.pin, keys["kek_salt"])

    payload = {
        "title": body.title,
        "content": body.content,
        "mood": body.mood,
        "tags": body.tags,
        "extra_json": body.extra_json,
    }
    submitted = payload
    encrypted_blob = None
    if body.is_private:
        encrypted_blob = crypto.encrypt_payload(dek, json.dumps(payload, ensure_ascii=False).encode())
        payload = {k: None for k in PRIVATE_NULLABLE}

    e = Entry(
        user_id=user.id, request_id=body.request_id, goal_id=body.goal_id,
        categories=body.categories,
        primary_category=cats[0],
        is_private=body.is_private,
        ai_allowed=body.ai_allowed,
        attachments=[],
        encrypted_blob=encrypted_blob,
        **payload,
    )
    db.add(e)
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        if not body.request_id:
            raise
        await db.refresh(user)
        original = await db.scalar(select(Entry).where(
            Entry.user_id == user.id, Entry.request_id == body.request_id))
        if original is None or original.is_private != body.is_private:
            raise HTTPException(409, "请求标识冲突，请核对记录")
        prior = (json.loads(crypto.decrypt_payload(dek, original.encrypted_blob)) if body.is_private
                 else {k: getattr(original, k) for k in submitted})
        if (prior != submitted or original.goal_id != body.goal_id or original.categories != body.categories
                or original.ai_allowed != body.ai_allowed):
            # Public rows can be compared on demand. SQLite may reuse an ID
            # between this conflict and that read, so include its creation time.
            raise HTTPException(409, "上次提交的内容已保存且与当前表单不同，请到列表核对后再编辑",
                                headers=None if body.is_private else {
                                    "X-LifeOS-Entry-Id": str(original.id),
                                    "X-LifeOS-Created-At": original.created_at.isoformat(),
                                })
        return _to_out(original)
    if body.request_id and not body.is_private:
        # The INSERT above acquired the SQLite writer. Check before indexing or
        # committing so an old window cannot recreate an explicitly deleted row.
        used = await db.scalar(select(CaptureReceipt.kind).where(
            CaptureReceipt.user_id == user.id, CaptureReceipt.request_id == body.request_id))
        if used:
            message = "上次保存的记录已删除，本次未写入。" if used == "entry-del" else "此提交编号已用于其他内容。"
            raise HTTPException(409, message, headers={"X-LifeOS-Entry-State": "retired"})
    await entry_index.upsert(db, e.id, e)
    await db.commit()
    await db.refresh(e)
    return _to_out(e)


# Neither the journal nor public searches need the private ciphertext, the
# idempotency key or ORM identity tracking.
_ENTRY_COLUMNS = tuple(Entry.__table__.c[name] for name in schemas.EntryOut.model_fields)


@router.get("", response_model=list[schemas.EntryOut])
async def list_entries(
    entry_id: int | None = Query(default=None, gt=0, le=2**63 - 1),
    entry_at: dt.datetime | None = None,
    category: EntryCategory | None = None,
    tag: str | None = None,
    start: dt.date | None = None,
    end: dt.date | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    before: dt.datetime | None = None,
    before_id: int | None = Query(None, ge=1, le=2**63 - 1),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Timeline. Category filter uses primary_category (statistic scope, P0-2)."""
    if (before is None) != (before_id is None) or (before is not None and (offset or entry_id)):
        raise HTTPException(422, "连续翻页需要上页末条记录的时间和编号，请勿同时指定偏移量或单条记录")
    q = select(*_ENTRY_COLUMNS).where(Entry.user_id == user.id)
    if before is not None:
        q = q.where(tuple_(Entry.created_at, Entry.id) < (before, before_id))
    if entry_at is not None:
        if entry_id is None or entry_at.tzinfo:
            raise HTTPException(422, "请提供记录编号和原始创建时间")
        q = q.where(Entry.created_at == entry_at)
    if entry_id is not None:
        q = q.where(Entry.id == entry_id)
    if category:
        q = q.where(Entry.primary_category == category)
    if tag:
        q = q.where(Entry.tags.contains([tag]))
    if start:
        q = q.where(Entry.created_at >= start)
    if end:
        q = q.where(Entry.created_at < end + dt.timedelta(days=1))
    q = q.order_by(Entry.created_at.desc(), Entry.id.desc()).limit(limit).offset(offset)
    return [_to_out(e) for e in (await db.execute(q))]


class SearchIn(BaseModel):
    q: str = Field(min_length=1, max_length=120)
    pin: str | None = Field(default=None, max_length=32)
    limit: int | None = Field(default=None, ge=1, le=100, strict=True)
    after_id: int | None = Field(default=None, ge=1, le=2**63 - 1, strict=True)
    compact: bool = False


_SEARCH_FIELDS = ", ".join(f"e.{col.name}" for col in _ENTRY_COLUMNS)


async def public_hits(db, uid, q, body):
    # Apply account and privacy filters *before* LIMIT. Let FTS5 walk rowids
    # in order and stop as soon as a page and its single lookahead are found.
    fields = ("e.id, e.title, CASE WHEN coalesce(e.title, '') = '' THEN substr(e.content, 1, 32) END AS content"
              if body.compact else _SEARCH_FIELDS)
    params = {"uid": uid, "after": body.after_id or 0, "count": body.limit + 1 if body.limit else -1}

    async def fetch(source, condition, order):
        statement = text(f"SELECT {fields} FROM {source} WHERE e.user_id=:uid AND e.is_private=0 "
                         f"AND {condition} ORDER BY {order} LIMIT :count")
        if body.compact:
            return [dict(r) for r in (await db.execute(statement, params)).mappings()]
        typed = statement.columns(*_ENTRY_COLUMNS)
        if body.limit:
            rows = await db.execute(typed, params)
            return [_to_out(item).model_dump(mode="json") for item in rows]
        items = []
        rows = await db.stream(typed, params)
        try:
            async for batch in rows.partitions(256):
                items.extend(_to_out(item).model_dump(mode="json") for item in batch)
        finally:
            await rows.close()
        return items

    if len(q) >= 3:
        params["phrase"] = '"' + q.replace('"', '""') + '"'
        try:
            results = await fetch(
                "entries_fts CROSS JOIN entries AS e ON e.id=entries_fts.rowid",
                "entries_fts MATCH :phrase AND entries_fts.rowid>:after", "entries_fts.rowid",
            )
            if results:
                return results
        except OperationalError as exc:
            # Early databases may not have initialized the optional index yet.
            if "fts" not in str(exc.orig).lower():
                raise
            await db.rollback()
    params["term"] = "%" + q.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"
    return await fetch("entries AS e", "e.id>:after AND (e.title LIKE :term ESCAPE '!' "
                       "OR e.content LIKE :term ESCAPE '!')", "e.id")


@router.post("/search")
async def search_entries(
    body: SearchIn,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """FTS5 search (trigram, >=3 chars; shorter falls back to LIKE).
    Private entries are searched only in-session over decrypted set (clarify-5),
    which requires the PIN; otherwise they are skipped. The PIN travels in the
    request body so it never reaches URLs or access logs."""
    q, pin = body.q.strip(), body.pin
    if (body.compact and pin) or (body.limit is None and (body.compact or body.after_id is not None)):
        raise HTTPException(422, "精简搜索仅限公开记录，分页和精简搜索必须指定每页条数")
    uid = user.id
    items = await public_hits(db, uid, q, body)
    cursor = None
    if body.limit is not None and len(items) > body.limit:
        items.pop()
        cursor = items[-1]["id"]

    decrypted: list[dict] = []
    if pin:
        keys = (
            await db.execute(
                text("SELECT * FROM user_keys WHERE user_id = :u"), {"u": uid}
            )
        ).mappings().first()
        if keys and crypto.verify_pin(pin, keys["pin_verify_salt"], keys["pin_verify_hash"]):
            dek = crypto.unwrap_dek(keys["wrapped_dek"], pin, keys["kek_salt"])
            priv = await db.stream_scalars(
                select(Entry).where(Entry.user_id == uid, Entry.is_private.is_(True))
                .execution_options(yield_per=64)
            )
            async for p in priv:
                try:
                    data = json.loads(crypto.decrypt_payload(dek, p.encrypted_blob))
                except Exception:
                    continue
                if q in (data.get("title") or "") or q in (data.get("content") or ""):
                    decrypted.append(
                        {
                            **_to_out(p).model_dump(mode="json"),
                            "title": data.get("title"),
                            "content": data.get("content"),
                            "mood": data.get("mood"),
                            "tags": data.get("tags"),
                            "extra_json": data.get("extra_json"),
                        }
                    )
    return {"results": items, "private_hits": decrypted,
            **({"next_after": cursor} if body.limit is not None else {})}


@router.post("/unlock/{entry_id}", response_model=schemas.EntryOut)
async def unlock_entry(
    entry_id: int,
    body: schemas.PinVerifyIn,
    entry_at: dt.datetime | None = None,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Decrypt one private entry. PIN in the body: query strings end up in access logs."""
    pin = body.pin
    e = (
        await db.execute(select(Entry).where(Entry.id == entry_id, Entry.user_id == user.id))
    ).scalar_one_or_none()
    if e is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Entry not found")
    if entry_at is not None and entry_at != e.created_at:
        raise HTTPException(412, "原记录已被替换，请重新打开列表。")
    if not e.is_private:
        return _to_out(e)
    keys = (
        await db.execute(text("SELECT * FROM user_keys WHERE user_id = :u"), {"u": user.id})
    ).mappings().first()
    if keys is None or not crypto.verify_pin(pin, keys["pin_verify_salt"], keys["pin_verify_hash"]):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Wrong PIN")
    dek = crypto.unwrap_dek(keys["wrapped_dek"], pin, keys["kek_salt"])
    data = json.loads(crypto.decrypt_payload(dek, e.encrypted_blob))
    out = _to_out(e).model_dump(mode="json")
    out.update({k: data.get(k) for k in PRIVATE_NULLABLE})
    return schemas.EntryOut(**out)


# ---------- attachments (P0-1) ----------

def _matches_upload(path: Path, incoming, dek: bytes | None) -> bool:
    """Compare the original file with a replay without creating a plaintext copy on disk."""
    source = path.open("rb") if dek is None else io.BytesIO(crypto.decrypt_payload(dek, path.read_text("ascii")))
    with source:
        incoming.seek(0)
        while chunk := incoming.read(512 * 1024):
            if source.read(len(chunk)) != chunk:
                return False
        return not source.read(1)


@router.post("/{entry_id}/attachments")
async def upload_attachment(
    entry_id: int,
    file: UploadFile = File(...),
    pin: str | None = Form(default=None),
    upload_id: str | None = Form(default=None, pattern=r"^[a-f0-9]{32}$"),
    expected_updated_at: dt.datetime | None = Form(default=None),
    match_submission: bool = Form(default=False),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Upload an image/file to an entry. Private entries encrypt the file (P0-1);
    their PIN is sent as a form field, not as a query parameter."""
    import uuid as _uuid

    from ..config import settings as cfg

    def stale():
        return HTTPException(409, "无法确认原记录的版本，附件未写入。请核对记录列表。",
                             headers={"X-LifeOS-Entry-State": "stale"})

    def check_version():
        # The row number alone can be reused by SQLite. Older browser drafts
        # can only prove ownership of a new record with their submission id.
        if expected_updated_at is not None and expected_updated_at != e.updated_at:
            raise stale()
        if match_submission and (not upload_id or e.request_id != upload_id):
            raise stale()

    e = (
        await db.execute(select(Entry).where(Entry.id == entry_id, Entry.user_id == user.id))
    ).scalar_one_or_none()
    if e is None:
        raise HTTPException(404, "原记录已删除，附件未写入。", headers={"X-LifeOS-Entry-State": "stale"})

    if not file.filename or any(c in file.filename for c in "/\\:\x00"):
        raise HTTPException(400, "无效的附件名称")
    dek = None
    prefix = upload_id or _uuid.uuid4().hex
    stored_name = f"{prefix}_{file.filename}"
    rel_dir = Path(cfg.files_dir) / str(user.id) / str(entry_id)
    out_path = rel_dir / stored_name
    rel = f"{user.id}/{entry_id}/{stored_name}"

    def previous_upload():
        if upload_id:
            return next((p for p in e.attachments or () if Path(p).name.startswith(prefix + "_")), None)

    # A public draft can point to a reused, now private row number. Reject the
    # wrong version before asking for a PIN, except for a possible lost receipt.
    existing = previous_upload()
    if not existing:
        check_version()
    if e.is_private:
        keys = (
            await db.execute(text("SELECT * FROM user_keys WHERE user_id = :u"), {"u": user.id})
        ).mappings().first()
        if keys is None or not crypto.verify_pin(pin or "", keys["pin_verify_salt"], keys["pin_verify_hash"]):
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Wrong PIN")
        dek = crypto.unwrap_dek(keys["wrapped_dek"], pin, keys["kek_salt"])

    async def replay(prior):
        if prior is None:
            return None
        # Another choice can share the original name. Drop any SQLite lock
        # before comparing the immutable file. This branch never writes a row.
        await db.rollback()
        try:
            same = prior == rel and await asyncio.to_thread(_matches_upload, out_path, file.file, dek)
        except (OSError, ValueError, InvalidTag):
            raise HTTPException(409, "无法核对已保存的附件，请结束上传后检查原附件。") from None
        if not same:
            raise HTTPException(409, "所选文件与已保存的附件不同。请选择原文件，或结束上传后核对附件。")
        return {"ok": True, "path": prior, "name": file.filename}

    # A lost response is common on reload. Avoid writing another temporary
    # copy, but recheck under the write lock for two concurrent requests.
    if receipt := await replay(existing):
        return receipt
    rel_dir.mkdir(parents=True, exist_ok=True)
    encrypted = _encrypt_bytes(dek, await file.read()) if dek is not None else None
    async with storage.staged_upload(file, rel_dir, encrypted=encrypted) as temp:
        locked = await db.execute(text("UPDATE entries SET id=id WHERE id=:id AND user_id=:uid"),
                                  {"id": entry_id, "uid": user.id})
        if not locked.rowcount:
            raise stale()
        was_private = e.is_private
        await db.refresh(e)
        if was_private != e.is_private:
            raise stale()
        if receipt := await replay(previous_upload()):
            return receipt
        # The original upload may itself have bumped updated_at. Check its
        # receipt first, then reject any new file on a changed target.
        check_version()
        temp.replace(out_path)
        e.attachments = list(e.attachments or []) + [rel]
        await db.commit()
        return {"ok": True, "path": rel, "name": file.filename}


def _encrypt_bytes(dek: bytes, data: bytes) -> bytes:
    return crypto.encrypt_payload(dek, data).encode()


async def _owned_attachment(db: AsyncSession, user: User, entry_id: int, index: int) -> tuple[Entry, str]:
    e = (
        await db.execute(select(Entry).where(Entry.id == entry_id, Entry.user_id == user.id))
    ).scalar_one_or_none()
    if e is None or not e.attachments or not 0 <= index < len(e.attachments):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Attachment not found")
    return e, e.attachments[index]


def _attachment_name(rel: str) -> str:
    """Stored names are `<uuid>_<original name>`; show the original part."""
    return rel.split("/")[-1][33:] if re.match(r"^[0-9a-f]{32}_", rel.split("/")[-1]) else rel.split("/")[-1]


@router.get("/{entry_id}/attachments/{index}")
async def download_attachment(
    entry_id: int,
    index: int,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Download a public attachment. Private ones need the PIN (POST below)."""
    from fastapi.responses import FileResponse

    from ..config import settings as cfg

    e, rel = await _owned_attachment(db, user, entry_id, index)
    if e.is_private:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "私密附件需要 PIN")
    path = Path(cfg.files_dir) / rel
    if not path.exists():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "File missing")
    return FileResponse(path, filename=_attachment_name(rel))


@router.post("/{entry_id}/attachments/{index}")
async def unlock_attachment(
    entry_id: int,
    index: int,
    body: schemas.PinVerifyIn,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Download an encrypted attachment. PIN in the body, never in the URL."""
    from urllib.parse import quote

    from ..config import settings as cfg

    e, rel = await _owned_attachment(db, user, entry_id, index)
    path = Path(cfg.files_dir) / rel
    if not e.is_private or not path.exists():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Attachment not found")
    keys = (
        await db.execute(text("SELECT * FROM user_keys WHERE user_id = :u"), {"u": user.id})
    ).mappings().first()
    if keys is None or not crypto.verify_pin(body.pin, keys["pin_verify_salt"], keys["pin_verify_hash"]):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Wrong PIN")
    dek = crypto.unwrap_dek(keys["wrapped_dek"], body.pin, keys["kek_salt"])
    data = crypto.decrypt_payload(dek, path.read_bytes().decode())
    name = _attachment_name(rel)
    return Response(
        content=data,
        media_type="application/octet-stream",
        headers={"Content-Disposition": f"attachment; filename=\"file-{index}\"; filename*=UTF-8''{quote(name)}"},
    )


# ---------- privacy settings (declared before /{entry_id} routes to avoid path conflicts) ----------

@router.get("/privacy", response_model=list[dict])
async def get_privacy(
    user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    rows = (
        await db.execute(select(PrivacySetting).where(PrivacySetting.user_id == user.id))
    ).scalars().all()
    return [
        {
            "category": r.category.value,
            "visible": r.visible,
            "pin_required": r.pin_required,
            "ai_allowed": r.ai_allowed,
        }
        for r in rows
    ]


@router.put("/privacy")
async def set_privacy(
    body: schemas.PrivacyCategoryIn,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    row = (
        await db.execute(
            select(PrivacySetting).where(
                PrivacySetting.user_id == user.id,
                PrivacySetting.category == EntryCategory(body.category),
            )
        )
    ).scalar_one_or_none()
    if row is None:
        row = PrivacySetting(user_id=user.id, category=EntryCategory(body.category))
        db.add(row)
    if body.visible is not None:
        row.visible = body.visible
    if body.pin_required is not None:
        row.pin_required = body.pin_required
    if body.ai_allowed is not None:
        row.ai_allowed = body.ai_allowed
    await db.commit()
    return {"ok": True}


@router.put("/{entry_id}", response_model=schemas.EntryOut)
async def update_entry(
    entry_id: int,
    body: schemas.EntryUpdateIn,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Edit an entry. Private entries are re-encrypted; the PIN is `body.pin`."""
    pin = body.pin
    e = (
        await db.execute(select(Entry).where(Entry.id == entry_id, Entry.user_id == user.id))
    ).scalar_one_or_none()
    if e is None or (e.is_private and not pin and body.expected_updated_at
                     and body.expected_updated_at != e.updated_at):
        raise HTTPException(404, "原记录已删除。", headers={"X-LifeOS-Entry-State": "retired"})

    if body.goal_id is not None:
        if e.is_private:
            raise HTTPException(422, "私密记录不能关联目标")
        await _owned(db, Goal, body.goal_id, user)
    updates = body.model_dump(exclude_unset=True, exclude={"pin", "expected_updated_at"})
    if e.is_private:
        if not pin:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "pin required for private entry")
        keys = (
            await db.execute(text("SELECT * FROM user_keys WHERE user_id = :u"), {"u": user.id})
        ).mappings().first()
        if keys is None or not crypto.verify_pin(pin, keys["pin_verify_salt"], keys["pin_verify_hash"]):
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Wrong PIN")
        dek = crypto.unwrap_dek(keys["wrapped_dek"], pin, keys["kek_salt"])
        data = json.loads(crypto.decrypt_payload(dek, e.encrypted_blob))
        for k in PRIVATE_NULLABLE:
            if k in updates:
                data[k] = updates.pop(k)
        updates["encrypted_blob"] = crypto.encrypt_payload(dek, json.dumps(data, ensure_ascii=False).encode())
    if body.categories:
        updates["primary_category"] = EntryCategory(body.categories[0])
    updates["updated_at"] = version_timestamp(e.updated_at)
    stmt = update(Entry).where(
        Entry.id == entry_id, Entry.user_id == user.id,
        Entry.updated_at == (body.expected_updated_at or e.updated_at),
    ).values(**updates).execution_options(synchronize_session=False)
    if not (await db.execute(stmt)).rowcount:
        raise HTTPException(409, "记录已有新版本。请保留当前修改，刷新后核对再编辑。")
    await db.refresh(e)
    await entry_index.upsert(db, e.id, e)
    await db.commit()
    await db.refresh(e)
    return _to_out(e)


@router.delete("/{entry_id}")
async def delete_entry(
    entry_id: int,
    expected_updated_at: dt.datetime | None = None,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    e = (
        await db.execute(select(Entry).where(Entry.id == entry_id, Entry.user_id == user.id))
    ).scalar_one_or_none()
    if e is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Entry not found")
    # Delete exactly the version the user confirmed. Only retire its submission
    # and remove the search row after the conditional delete succeeds.
    stmt = delete(Entry).where(
        Entry.id == entry_id, Entry.user_id == user.id,
        Entry.updated_at == (expected_updated_at or e.updated_at),
    ).execution_options(synchronize_session=False)
    if not (await db.execute(stmt)).rowcount:
        raise HTTPException(409, "记录已有新版本，未删除。请核对列表后再操作。")
    if not e.is_private and e.request_id and re.fullmatch(r"[a-f0-9]{32}", e.request_id):
        # Retain only the submission number, never the deleted record or its ID.
        await db.execute(sqlite_insert(CaptureReceipt).values(
            user_id=user.id, request_id=e.request_id, kind="entry-del",
        ).on_conflict_do_nothing(index_elements=["user_id", "request_id"]))
    await entry_index.ensure(db)
    await db.execute(text("DELETE FROM entries_fts WHERE rowid = :i"), {"i": entry_id})
    await db.commit()
    return {"ok": True}
