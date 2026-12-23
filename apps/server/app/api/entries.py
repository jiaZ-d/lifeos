"""Entries: six-category journal CRUD, privacy encryption, FTS5 search (M1a/M1b)."""
from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile, status
from pydantic import BaseModel, Field
from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from .. import schemas
from ..auth import get_current_user
from ..db import get_db
from ..models import Entry, EntryCategory, Goal, PrivacySetting, User
from .tasks import _owned
from ..services import crypto, entry_index

router = APIRouter(prefix="/api/entries", tags=["entries"])

PRIVATE_NULLABLE = ("title", "content", "mood", "tags", "extra_json")  # clarify-3


def _category_values(categories: list[str]) -> list[EntryCategory]:
    return [EntryCategory(c) for c in categories]


def _to_out(e: Entry) -> schemas.EntryOut:
    return schemas.EntryOut(
        id=e.id, goal_id=None if e.is_private else e.goal_id,
        categories=e.categories or [],
        primary_category=e.primary_category.value if e.primary_category else "",
        title=e.title,
        content=e.content,
        mood=e.mood,
        tags=e.tags,
        attachments=e.attachments,
        is_private=e.is_private,
        ai_allowed=e.ai_allowed,
        extra_json=e.extra_json,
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
        if original is None or original.is_private != body.is_private or original.goal_id != body.goal_id:
            raise HTTPException(409, "请求标识冲突，请核对记录")
        prior = (json.loads(crypto.decrypt_payload(dek, original.encrypted_blob)) if body.is_private
                 else {k: getattr(original, k) for k in submitted})
        if prior != submitted or original.categories != body.categories or original.ai_allowed != body.ai_allowed:
            raise HTTPException(409, "上次提交的内容已保存且与当前表单不同，请到列表核对后再编辑")
        return _to_out(original)
    await entry_index.upsert(db, e.id, e)
    await db.commit()
    await db.refresh(e)
    return _to_out(e)


@router.get("", response_model=list[schemas.EntryOut])
async def list_entries(
    entry_id: int | None = Query(default=None, gt=0),
    category: str | None = None,
    tag: str | None = None,
    start: dt.date | None = None,
    end: dt.date | None = None,
    limit: int = Query(default=50, le=200),
    offset: int = 0,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Timeline. Category filter uses primary_category (statistic scope, P0-2)."""
    q = select(Entry).where(Entry.user_id == user.id)
    if entry_id is not None:
        q = q.where(Entry.id == entry_id)
    if category:
        q = q.where(Entry.primary_category == EntryCategory(category))
    if tag:
        q = q.where(Entry.tags.contains([tag]))
    if start:
        q = q.where(Entry.created_at >= start)
    if end:
        q = q.where(Entry.created_at < end + dt.timedelta(days=1))
    q = q.order_by(Entry.created_at.desc()).limit(limit).offset(offset)
    return [_to_out(e) for e in (await db.execute(q)).scalars().all()]


class SearchIn(BaseModel):
    q: str = Field(min_length=1, max_length=120)
    pin: str | None = Field(default=None, max_length=32)


@router.post("/search")
async def search_entries(
    body: SearchIn,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """FTS5 search (trigram, >=3 chars; shorter falls back to LIKE).
    Private entries are searched only in-session over decrypted set (clarify-5),
    which requires the PIN; otherwise they are skipped. The PIN travels in the
    request body so it never reaches URLs or access logs."""
    q, pin = body.q.strip(), body.pin
    await entry_index.ensure(db)
    ids: list[int] = []
    if len(q) >= 3:
        # a quoted phrase keeps "-", ":" and friends from being read as FTS5 operators
        phrase = '"' + q.replace('"', '""') + '"'
        try:
            rows = await db.execute(
                text("SELECT rowid FROM entries_fts WHERE entries_fts MATCH :m"), {"m": phrase}
            )
            ids = [r[0] for r in rows]
        except OperationalError:  # any other syntax the index rejects: fall through to LIKE
            await db.rollback()
            ids = []
    if not ids:
        like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        rows = await db.execute(
            text(
                "SELECT id FROM entries WHERE user_id=:u AND is_private=0 "
                "AND (title LIKE :l ESCAPE '\\' OR content LIKE :l ESCAPE '\\')"
            ),
            {"u": user.id, "l": like},
        )
        ids = [r[0] for r in rows]

    items = (
        await db.execute(
            select(Entry).where(Entry.id.in_(ids), Entry.user_id == user.id, Entry.is_private == False)  # noqa: E712
        )
    ).scalars().all()

    decrypted: list[dict] = []
    if pin:
        keys = (
            await db.execute(
                text("SELECT * FROM user_keys WHERE user_id = :u"), {"u": user.id}
            )
        ).mappings().first()
        if keys and crypto.verify_pin(pin, keys["pin_verify_salt"], keys["pin_verify_hash"]):
            dek = crypto.unwrap_dek(keys["wrapped_dek"], pin, keys["kek_salt"])
            priv = (
                await db.execute(
                    select(Entry).where(Entry.user_id == user.id, Entry.is_private == True)  # noqa: E712
                )
            ).scalars().all()
            for p in priv:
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
    return {"results": [_to_out(e).model_dump(mode="json") for e in items], "private_hits": decrypted}


@router.post("/unlock/{entry_id}", response_model=schemas.EntryOut)
async def unlock_entry(
    entry_id: int,
    body: schemas.PinVerifyIn,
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

@router.post("/{entry_id}/attachments")
async def upload_attachment(
    entry_id: int,
    file: UploadFile = File(...),
    pin: str | None = Form(default=None),
    upload_id: str | None = Form(default=None, pattern=r"^[a-f0-9]{32}$"),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Upload an image/file to an entry. Private entries encrypt the file (P0-1);
    their PIN is sent as a form field, not as a query parameter."""
    import uuid as _uuid

    from ..config import settings as cfg

    e = (
        await db.execute(select(Entry).where(Entry.id == entry_id, Entry.user_id == user.id))
    ).scalar_one_or_none()
    if e is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Entry not found")

    raw = await file.read()
    prefix = upload_id or _uuid.uuid4().hex
    stored_name = f"{prefix}_{file.filename}"
    rel_dir = Path(cfg.files_dir) / str(user.id) / str(entry_id)
    rel_dir.mkdir(parents=True, exist_ok=True)
    out_path = rel_dir / stored_name

    if e.is_private:
        keys = (
            await db.execute(text("SELECT * FROM user_keys WHERE user_id = :u"), {"u": user.id})
        ).mappings().first()
        if keys is None or not crypto.verify_pin(pin or "", keys["pin_verify_salt"], keys["pin_verify_hash"]):
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Wrong PIN")
        dek = crypto.unwrap_dek(keys["wrapped_dek"], pin, keys["kek_salt"])
        raw = _encrypt_bytes(dek, raw)
    # Lock only after reading the upload. Recheck the attachment list inside the write transaction.
    await db.execute(text("UPDATE entries SET id=id WHERE id=:id AND user_id=:uid"),
                     {"id": entry_id, "uid": user.id})
    await db.refresh(e)
    if upload_id:
        prior = next((rel for rel in e.attachments or [] if Path(rel).name.startswith(prefix + "_")), None)
        if prior:
            return {"ok": True, "path": prior, "name": file.filename}
    out_path.write_bytes(raw)

    rel = f"{user.id}/{entry_id}/{stored_name}"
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
    if e is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Entry not found")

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
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    e = (
        await db.execute(select(Entry).where(Entry.id == entry_id, Entry.user_id == user.id))
    ).scalar_one_or_none()
    if e is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Entry not found")
    await entry_index.ensure(db)
    await db.execute(text("DELETE FROM entries_fts WHERE rowid = :i"), {"i": entry_id})
    await db.delete(e)
    await db.commit()
    return {"ok": True}
