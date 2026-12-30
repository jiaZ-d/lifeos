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
    # SQLite lower() only handles ASCII. Keep the palette's existing Unicode
    # goal matching semantics while applying the result limit inside SQLite.
    dbapi_conn.create_function("lifeos_lower", 1, str.lower, deterministic=True)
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
        # Schema inspection and DDL are startup-only. Keep compiled statement
        # space for normal reads without changing their cache or query plans.
        await conn.execution_options(compiled_cache=None)
        await conn.run_sync(Base.metadata.create_all)
        # --- inline migrations for columns added after first release ---
        from sqlalchemy import text

        def _has_column(columns: list, name: str) -> bool:
            return any(c[1] == name for c in columns)

        # SQLite permits any number of NULLs under these uniqueness constraints.
        # Preserve the constraints for real keys, without storing every empty key.
        full_indexes = set(await conn.scalars(text(
            "SELECT name FROM sqlite_master WHERE type='index' AND instr(upper(sql),' WHERE ')=0"
        )))

        async def sparse_index(name, table, columns, key, *, unique=False):
            # Only called with fixed schema names. A savepoint also protects
            # existing databases if an index rebuild fails midway through DDL.
            sql = text(f"CREATE {'UNIQUE ' if unique else ''}INDEX IF NOT EXISTS {name} "
                       f"ON {table}({columns}) WHERE {key} IS NOT NULL")
            if name in full_indexes:
                async with conn.begin_nested():
                    await conn.execute(text(f"DROP INDEX {name}"))
                    await conn.execute(sql)
            else:
                await conn.execute(sql)

        additions = {
            "users": {"daily_budget": "INTEGER"},
            "tasks": {"needs_confirmation": "BOOLEAN NOT NULL DEFAULT 0"},
            "capture_receipts": {"payload_key": "VARCHAR(64)"},
            "work_sessions": {"payload_key": "VARCHAR(64)"},
            "backup_checkpoints": {"modified_ns": "INTEGER", "digest": "VARCHAR(64)", "verified_at": "DATETIME",
                                   "verify_error": "VARCHAR(128)"},
            "actions": {
                "session_only": "BOOLEAN NOT NULL DEFAULT 0",
                "check_on": "DATE", "wait_reason": "VARCHAR(256)",
                "reserve_date": "DATE", "reserve_minutes": "INTEGER",
                "rollover_count": "INTEGER NOT NULL DEFAULT 0",
                "series_id": "VARCHAR(32)", "occurrence": "INTEGER NOT NULL DEFAULT 0",
                "auto_planned_on": "DATE", "original_date": "DATE",
                "original_minutes": "INTEGER", "actual_minutes": "INTEGER",
                "week_start": "DATE", "week_base_minutes": "INTEGER", "week_suggested_minutes": "INTEGER",
                "week_suggested_date": "DATE",
            },
            "goal_snapshots": {"decision_context": "JSON", "scheduled": "BOOLEAN NOT NULL DEFAULT 0"},
            "goals": {"tracking": "VARCHAR(16) NOT NULL DEFAULT 'plan'", "target": "FLOAT",
                      "current_value": "FLOAT NOT NULL DEFAULT 0", "unit": "VARCHAR(16)", "priority_month": "DATE"},
            "reports": {"source": "VARCHAR(16)", "previous_content": "TEXT", "previous_source": "VARCHAR(16)"},
            "daily_summaries": {"source": "VARCHAR(16)"},
            "entries": {"request_id": "VARCHAR(64)", "goal_id": "INTEGER REFERENCES goals(id) ON DELETE SET NULL"},
            "knowledge_notes": {"goal_id": "INTEGER REFERENCES goals(id) ON DELETE SET NULL"},
        }
        for table, fields in additions.items():
            existing = (await conn.execute(text(f"PRAGMA table_info({table})"))).fetchall()
            for name, declaration in fields.items():
                if not _has_column(existing, name):
                    await conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {declaration}"))
            if table == "actions" and not _has_column(existing, "session_only") and _has_column(existing, "task_id"):
                # Old manual and automatic items may share titles. Trust only recorded provenance.
                await conn.execute(text(
                    "UPDATE actions SET session_only=1 WHERE task_id IS NOT NULL "
                    "AND (auto_planned_on IS NOT NULL OR week_start IS NOT NULL)"
                ))
            if table in ("entries", "knowledge_notes") and _has_column(existing, "user_id"):
                await sparse_index(f"ix_{table}_user_goal_id", table, "user_id, goal_id", "goal_id")
            if table == "work_sessions" and _has_column(existing, "request_id"):
                await sparse_index("ix_work_session_receipt", table, "user_id, request_id", "request_id", unique=True)
        checkpoint_columns = (await conn.execute(text("PRAGMA table_info(backup_checkpoints)"))).fetchall()
        for obsolete in ("pending_destination", "retry_at"):
            if _has_column(checkpoint_columns, obsolete):
                await conn.execute(text(f"ALTER TABLE backup_checkpoints DROP COLUMN {obsolete}"))

        await sparse_index("ix_entry_request", "entries", "user_id, request_id", "request_id", unique=True)
        if "ix_privacy_user_cat" in full_indexes:
            await conn.execute(text("DROP INDEX IF EXISTS ix_privacy_settings_user_id"))

        user_cols = (await conn.execute(text("PRAGMA table_info(users)"))).fetchall()
        if not _has_column(user_cols, "auto_ai_review"):
            await conn.execute(text("ALTER TABLE users ADD COLUMN auto_ai_review BOOLEAN NOT NULL DEFAULT 0"))
        res = await conn.execute(text("PRAGMA table_info(projections)"))
        cols = res.fetchall()
        if cols and not _has_column(cols, "suggestions_json"):
            await conn.execute(text("ALTER TABLE projections ADD COLUMN suggestions_json JSON"))
        action_cols = (await conn.execute(text("PRAGMA table_info(actions)"))).fetchall()
        if _has_column(action_cols, "user_id"):
            await sparse_index("ix_action_occurrence", "actions", "user_id, series_id, occurrence",
                               "series_id", unique=True)
        if not _has_column(action_cols, "goal_id"):
            await conn.execute(text("ALTER TABLE actions ADD COLUMN goal_id INTEGER REFERENCES goals(id)"))
        if not _has_column(action_cols, "growth_earned_on"):
            await conn.execute(text("ALTER TABLE actions ADD COLUMN growth_earned_on DATE"))
        if not _has_column(action_cols, "recurrence"):
            await conn.execute(text("ALTER TABLE actions ADD COLUMN recurrence VARCHAR(16)"))
        # User+date already covers all calendar lookups. Reuse the space of the
        # old single-column and mostly-NULL indexes for common scoped reads.
        action_fields = {col[1] for col in action_cols}
        if {"user_id", "status", "task_id", "date", "done_at"} <= action_fields:
            # Keep the short user_id index for text searches in rowid order.
            await conn.execute(text("CREATE INDEX IF NOT EXISTS ix_actions_user_id ON actions(user_id)"))
            await conn.execute(text("CREATE INDEX IF NOT EXISTS ix_actions_user_date ON actions(user_id, date)"))
            for obsolete in ("ix_actions_date", "ix_actions_user_week_start", "ix_actions_user_done", "ix_actions_owner_state"):
                await conn.execute(text(f"DROP INDEX IF EXISTS {obsolete}"))
            # Cover the daily points GROUP BY, while retaining the status prefix.
            await conn.execute(text(
                "CREATE INDEX IF NOT EXISTS ix_actions_state_earned ON actions(user_id, status, growth_earned_on)"
            ))
            await conn.execute(text(
                "CREATE INDEX IF NOT EXISTS ix_actions_linked ON actions(user_id) "
                "WHERE task_id IS NOT NULL OR goal_id IS NOT NULL"
            ))
            await conn.execute(text(
                "CREATE INDEX IF NOT EXISTS ix_actions_present_done_at ON actions(user_id, done_at) "
                "WHERE done_at IS NOT NULL"
            ))
            await conn.execute(text(
                "CREATE INDEX IF NOT EXISTS ix_actions_scheduled ON actions(user_id, week_start, reserve_date) "
                "WHERE week_start IS NOT NULL OR reserve_date IS NOT NULL"
            ))
        # Earlier mappings declared these five user indexes twice, once via
        # index=True and once via __table_args__. Keep one lookup per table.
        for table, duplicate in (
            ("rewards", "ix_rewards_user"),
            ("reward_redemptions", "ix_redemptions_user"),
            ("custom_achievements", "ix_custom_ach_user"),
            ("api_tokens", "ix_api_tokens_user"),
            ("mcp_audit_logs", "ix_mcp_audit_user"),
        ):
            await conn.execute(text(f"CREATE INDEX IF NOT EXISTS ix_{table}_user_id ON {table}(user_id)"))
            await conn.execute(text(f"DROP INDEX IF EXISTS {duplicate}"))
        growth_cols = (await conn.execute(text("PRAGMA table_info(growth_preferences)"))).fetchall()
        if growth_cols and not _has_column(growth_cols, "custom_points_label"):
            await conn.execute(text("ALTER TABLE growth_preferences ADD COLUMN custom_points_label VARCHAR(16)"))
        audit_cols = (await conn.execute(text("PRAGMA table_info(mcp_audit_logs)"))).fetchall()
        if audit_cols and not _has_column(audit_cols, "credential"):
            await conn.execute(text("ALTER TABLE mcp_audit_logs ADD COLUMN credential VARCHAR(64)"))
