"""FTS maintenance shared by journal writes, account removal and imports."""
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import Entry


async def ensure(db: AsyncSession) -> None:
    await db.execute(
        text(
            "CREATE VIRTUAL TABLE IF NOT EXISTS entries_fts USING fts5("
            "title, content, tags, tokenize='trigram')"
        )
    )


async def upsert(db: AsyncSession, entry_id: int, e: Entry) -> None:
    """Only non-private entries enter the index (design P1-2)."""
    await ensure(db)
    await db.execute(text("DELETE FROM entries_fts WHERE rowid = :i"), {"i": entry_id})
    if not e.is_private:
        await db.execute(
            text("INSERT INTO entries_fts(rowid, title, content, tags) VALUES (:i, :t, :c, :g)"),
            {
                "i": entry_id,
                "t": e.title or "",
                "c": e.content or "",
                "g": " ".join(e.tags or []),
            },
        )


async def remove_account(db: AsyncSession, user_id: int) -> None:
    # The rowid mapping is available only until the journal rows are removed.
    if await db.scalar(text("SELECT 1 FROM sqlite_master WHERE type='table' AND name='entries_fts'")):
        await db.execute(text(
            "DELETE FROM entries_fts WHERE rowid IN (SELECT id FROM entries WHERE user_id = :u)"
        ), {"u": user_id})


async def rebuild_account(db: AsyncSession, user_id: int) -> None:
    """Rebuild only restored public rows within the import transaction, without loading their bodies into Python."""
    await ensure(db)
    await remove_account(db, user_id)
    await append_public(db, user_id, 0)


async def append_public(db: AsyncSession, user_id: int, after_id: int) -> None:
    await db.execute(text("""
        INSERT INTO entries_fts(rowid, title, content, tags)
        SELECT e.id, coalesce(e.title, ''), coalesce(e.content, ''),
               coalesce((SELECT group_concat(value, ' ') FROM json_each(e.tags)), '')
        FROM entries AS e
        WHERE e.user_id=:uid AND e.is_private=0 AND e.id>:floor
    """), {"uid": user_id, "floor": after_id})
