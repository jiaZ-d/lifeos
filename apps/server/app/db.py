"""Async SQLAlchemy engine / session."""
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from .config import settings

engine = create_async_engine(
    settings.database_url,
    echo=False,
    connect_args={"timeout": 30},  # wait up to 30s for SQLite write lock
)


@event.listens_for(engine.sync_engine, "connect")
def _set_sqlite_pragma(dbapi_conn, _record):
    cursor = dbapi_conn.cursor()
    cursor.execute("PRAGMA journal_mode=WAL")  # readers don't block writer
    cursor.execute("PRAGMA busy_timeout=30000")
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()
SessionLocal = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


async def get_db() -> AsyncSession:
    async with SessionLocal() as session:
        yield session


async def init_db() -> None:
    """Create tables on startup + lightweight column migrations (v1: pre-Alembic)."""
    from . import models  # noqa: F401

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        # --- inline migrations for columns added after first release ---
        from sqlalchemy import text

        def _has_column(columns: list, name: str) -> bool:
            return any(c[1] == name for c in columns)

        additions = {
            "users": {"daily_budget": "INTEGER"},
            "backup_checkpoints": {"modified_ns": "INTEGER", "digest": "VARCHAR(64)", "verified_at": "DATETIME",
                                   "verify_error": "VARCHAR(128)"},
            "actions": {
                "auto_planned_on": "DATE", "original_date": "DATE",
                "original_minutes": "INTEGER", "actual_minutes": "INTEGER",
                "week_start": "DATE", "week_base_minutes": "INTEGER", "week_suggested_minutes": "INTEGER",
            },
            "goal_snapshots": {"decision_context": "JSON", "scheduled": "BOOLEAN NOT NULL DEFAULT 0"},
            "goals": {"tracking": "VARCHAR(16) NOT NULL DEFAULT 'plan'", "target": "FLOAT",
                      "current_value": "FLOAT NOT NULL DEFAULT 0", "unit": "VARCHAR(16)"},
            "reports": {"source": "VARCHAR(16)"},
            "daily_summaries": {"source": "VARCHAR(16)"},
            "entries": {"request_id": "VARCHAR(64)", "goal_id": "INTEGER REFERENCES goals(id) ON DELETE SET NULL"},
            "knowledge_notes": {"goal_id": "INTEGER REFERENCES goals(id) ON DELETE SET NULL"},
        }
        for table, fields in additions.items():
            existing = (await conn.execute(text(f"PRAGMA table_info({table})"))).fetchall()
            for name, declaration in fields.items():
                if not _has_column(existing, name):
                    await conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {declaration}"))
            if table in ("entries", "knowledge_notes", "actions") and _has_column(existing, "user_id"):
                key = "week_start" if table == "actions" else "goal_id"
                await conn.execute(text(
                    f"CREATE INDEX IF NOT EXISTS ix_{table}_user_{key} ON {table}(user_id, {key})"
                ))
        checkpoint_columns = (await conn.execute(text("PRAGMA table_info(backup_checkpoints)"))).fetchall()
        for obsolete in ("pending_destination", "retry_at"):
            if _has_column(checkpoint_columns, obsolete):
                await conn.execute(text(f"ALTER TABLE backup_checkpoints DROP COLUMN {obsolete}"))

        await conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ix_entry_request ON entries(user_id, request_id)"))

        user_cols = (await conn.execute(text("PRAGMA table_info(users)"))).fetchall()
        if not _has_column(user_cols, "auto_ai_review"):
            await conn.execute(text("ALTER TABLE users ADD COLUMN auto_ai_review BOOLEAN NOT NULL DEFAULT 0"))
        res = await conn.execute(text("PRAGMA table_info(projections)"))
        cols = res.fetchall()
        if cols and not _has_column(cols, "suggestions_json"):
            await conn.execute(text("ALTER TABLE projections ADD COLUMN suggestions_json JSON"))
        action_cols = (await conn.execute(text("PRAGMA table_info(actions)"))).fetchall()
        if _has_column(action_cols, "user_id") and _has_column(action_cols, "done_at"):
            await conn.execute(text(
                "CREATE INDEX IF NOT EXISTS ix_actions_user_done ON actions(user_id, done_at)"
            ))
        if not _has_column(action_cols, "goal_id"):
            await conn.execute(text("ALTER TABLE actions ADD COLUMN goal_id INTEGER REFERENCES goals(id)"))
        if not _has_column(action_cols, "growth_earned_on"):
            await conn.execute(text("ALTER TABLE actions ADD COLUMN growth_earned_on DATE"))
        if not _has_column(action_cols, "recurrence"):
            await conn.execute(text("ALTER TABLE actions ADD COLUMN recurrence VARCHAR(16)"))
        growth_cols = (await conn.execute(text("PRAGMA table_info(growth_preferences)"))).fetchall()
        if growth_cols and not _has_column(growth_cols, "custom_points_label"):
            await conn.execute(text("ALTER TABLE growth_preferences ADD COLUMN custom_points_label VARCHAR(16)"))
        audit_cols = (await conn.execute(text("PRAGMA table_info(mcp_audit_logs)"))).fetchall()
        if audit_cols and not _has_column(audit_cols, "credential"):
            await conn.execute(text("ALTER TABLE mcp_audit_logs ADD COLUMN credential VARCHAR(64)"))
