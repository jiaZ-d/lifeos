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
