"""Portable per-account SQLite backups and versioned restore."""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import os
import re
import sqlite3
import time
import uuid
from collections import defaultdict
from contextlib import closing
from pathlib import Path
from urllib.parse import unquote

from sqlalchemy import column, delete, func, insert, select, table, text
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings
from ..db import Base
from ..models import Entry
from . import entry_index, restore_files, storage

CHUNK = 512 * 1024

VERSION = 4
V4_TABLES = ("work_sessions", "week_steps")
V3_TABLES = ("plan_batches", "plan_members", "week_focus", "focus_timers", "capture_receipts")
V2_TABLES = ("rewards", "reward_redemptions", "custom_achievements", "goal_snapshots")
MAX_BYTES = 256 * 1024 * 1024
OPTIONAL_PREFERENCES = "growth_preferences"
TABLES = (
    "goals", "entries", "tasks", "actions", "projections", "reports", "daily_summaries",
    "privacy_settings", "auto_plan_logs", "user_keys", "knowledge_domains",
    "knowledge_folders", "knowledge_notes", OPTIONAL_PREFERENCES, *V2_TABLES, *V3_TABLES, *V4_TABLES,
)
REFERENCES = {
    "week_steps": {"focus_id": "week_focus", "action_id": "actions"},
    "work_sessions": {"action_id": "actions"},
    "capture_receipts": {"action_id": "actions", "entry_id": "entries", "note_id": "knowledge_notes"},
    "focus_timers": {"action_id": "actions"},
    "plan_members": {"batch_id": "plan_batches", "task_id": "tasks", "action_id": "actions"},
    "week_focus": {"goal_id": "goals", "action_id": "actions"},
    "entries": {"goal_id": "goals"},
    "reward_redemptions": {"reward_id": "rewards"},
    "goal_snapshots": {"goal_id": "goals", "action_id": "actions"},
    "tasks": {"goal_id": "goals", "parent_task_id": "tasks"},
    "actions": {"task_id": "tasks", "goal_id": "goals"},
    "knowledge_folders": {"domain_id": "knowledge_domains"},
    "knowledge_notes": {"folder_id": "knowledge_folders", "goal_id": "goals"},
}


REFERENCED = {target for fields in REFERENCES.values() for target in fields.values()}
BATCH_ROWS = 256


class BackupError(ValueError):
    pass


def _filename(value: str) -> str:
    if not value or value in (".", "..") or any(c in value for c in '/\\:\x00'):
        raise BackupError("备份中包含无效的附件文件名")
    return value


def _open_snapshot(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA trusted_schema=OFF")
    return conn


def _source_user(conn: sqlite3.Connection) -> int:
    rows = conn.execute("SELECT id FROM users LIMIT 2").fetchall()
    if len(rows) != 1:
        raise BackupError("请选择只包含一个账户的 LifeOS 备份")
    return rows[0]["id"]


def _copy_rows(live: sqlite3.Connection, snapshot: sqlite3.Connection, table: str, user_id: int) -> None:
    rows = live.execute(f'SELECT * FROM "{table}" WHERE user_id = ?', (user_id,))
    placeholders = ",".join("?" for _ in rows.description)
    snapshot.executemany(f'INSERT INTO "{table}" VALUES ({placeholders})', rows)


def _copy_file(snapshot, path, rel):
    size = path.stat().st_size
    if size > MAX_BYTES:
        raise BackupError("备份超过 256 MiB，请先清理大附件")
    row = snapshot.execute("INSERT OR IGNORE INTO backup_files VALUES (?, zeroblob(?))", (rel, size))
    if not row.rowcount:
        return
    with path.open("rb") as source, snapshot.blobopen("backup_files", "content", row.lastrowid) as dest:
        while chunk := source.read(CHUNK):
            if dest.tell() + len(chunk) > size:
                raise BackupError("备份时附件发生变化，请重试")
            dest.write(chunk)
        if dest.tell() != size:
            raise BackupError("备份时附件发生变化，请重试")


def export_snapshot(target: Path, user_id: int, knowledge_dir: Path, database: Path | None = None) -> None:
    # database 缺省取配置路径；自动备份会传入 PRAGMA database_list 解析出的实际文件
    # （不能从 engine.url 反推：Windows 反斜杠路径会被 SQLAlchemy 编码/改写）
    if database is None:
        database = Path(settings.database_url.removeprefix("sqlite+aiosqlite:///"))
    # Keep SQLite and its journal below Windows path limits even for nested verified exports.
    temporary = target.with_name(f"{uuid.uuid4().hex}.partial")
    try:
        with closing(_open_snapshot(database)) as live, closing(sqlite3.connect(temporary)) as snapshot:
            live.execute("BEGIN")
            for name, ddl in live.execute(
                "SELECT name, sql FROM sqlite_master WHERE type='table' AND sql IS NOT NULL"
            ):
                if name in (*TABLES, "users"):
                    snapshot.execute(ddl)
            snapshot.execute("CREATE TABLE backup_version (version INTEGER NOT NULL)")
            snapshot.execute("INSERT INTO backup_version VALUES (?)", (VERSION,))
            snapshot.execute("CREATE TABLE backup_files (path TEXT PRIMARY KEY, content BLOB NOT NULL)")
            account = live.execute(
                "SELECT id, username, created_at, daily_budget FROM users WHERE id = ?", (user_id,)
            ).fetchone()
            if account is None:
                raise BackupError("找不到当前账户")
            snapshot.execute(
                "INSERT INTO users (id, username, password_hash, is_admin, created_at, daily_budget) VALUES (?, ?, '', 0, ?, ?)",
                tuple(account),
            )
            for table in TABLES:
                _copy_rows(live, snapshot, table, user_id)
            # Freeze the clock in the archive, so restoring years later adds no elapsed time.
            snapshot.execute("UPDATE focus_timers SET elapsed_ms=elapsed_ms+max(0, ?-started_ms), "
                             "started_ms=NULL WHERE started_ms IS NOT NULL", (time.time_ns() // 1_000_000,))
            snapshot.execute("UPDATE user_keys SET admin_wrapped_dek=NULL, admin_kek_salt=NULL")

            for entry_id, attachments in live.execute(
                "SELECT id, attachments FROM entries WHERE user_id = ?", (user_id,)
            ):
                for rel in json.loads(attachments or "null") or []:
                    parts = rel.split("/")
                    if len(parts) != 3 or parts[:2] != [str(user_id), str(entry_id)]:
                        raise BackupError("记录附件位置无效")
                    path = settings.files_dir / str(user_id) / str(entry_id) / _filename(parts[2])
                    _copy_file(snapshot, path, rel)
            for path in (knowledge_dir / str(user_id)).glob("*"):
                if path.is_file() and not path.is_symlink():
                    rel = f"knowledge/{user_id}/{_filename(path.name)}"
                    _copy_file(snapshot, path, rel)
            snapshot.commit()
            if snapshot.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise BackupError("备份文件校验失败，保留原备份")
            if snapshot.execute("PRAGMA foreign_key_check").fetchone():
                raise BackupError("备份数据关联不完整，保留原备份")
        if temporary.stat().st_size > MAX_BYTES:
            raise BackupError("备份超过 256 MiB，请先清理大附件")
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


def inspect_snapshot(path: Path) -> dict:
    with closing(_open_snapshot(path)) as snapshot:
        owner = _source_user(snapshot)
        tables = {row[0] for row in snapshot.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        version = snapshot.execute("SELECT version FROM backup_version").fetchone()[0] if "backup_version" in tables else 0
        if version not in (0, 1, 2, 3, VERSION):
            raise BackupError("不支持此备份版本")
        counts = {
            table: snapshot.execute(f'SELECT count(*) FROM "{table}" WHERE user_id=?', (owner,)).fetchone()[0]
            for table in TABLES if table in tables
        }
        missing = [t for t in V2_TABLES if t not in tables]
        if version >= 4 and not set(V4_TABLES).issubset(tables):
            raise BackupError("备份缺少分段用时或本周成果步骤表")
        if version >= 3 and not set(V3_TABLES).issubset(tables):
            raise BackupError("备份缺少计划、计时或收件箱记录表")
        if version >= 2 and missing:
            raise BackupError("备份缺少成长或目标历史数据表")
        files, size = (0, 0)
        if version:
            files, size = snapshot.execute("SELECT count(*), coalesce(sum(length(content)), 0) FROM backup_files").fetchone()
        if size > MAX_BYTES:
            raise BackupError("附件总大小超过恢复限制")
        return {"version": version, "counts": counts, "missing": missing, "files": files, "file_bytes": size}


def _entry_batches(snapshot):
    batch, size = [], 0
    for row in snapshot.execute("SELECT * FROM entries WHERE user_id=?", (_source_user(snapshot),)):
        batch.append(row)
        size += sum(len(v) for v in row if isinstance(v, (str, bytes)))
        if len(batch) >= BATCH_ROWS or size >= CHUNK:
            yield batch
            batch, size = [], 0
    if batch:
        yield batch


async def import_entries(path, db, uid, conflict, progress):
    """Import public records only. Keep the original timestamp conflict semantics."""
    preview = inspect_snapshot(path)
    await db.execute(text("UPDATE users SET id=id WHERE id=:uid"), {"uid": uid})
    storage.require(await storage.plan(db, path, preview, settings.files_dir, entries_only=True))
    progress.update(stage="rows", rows=0, total_rows=preview["counts"].get("entries", 0))
    imported = skipped = 0
    try:
        await entry_index.ensure(db)
        with closing(_open_snapshot(path)) as snapshot:
            for batch in _entry_batches(snapshot):
                public = [(dt.datetime.fromisoformat(r["created_at"]).replace(tzinfo=None), r)
                          for r in batch if not r["is_private"]]
                skipped += len(batch) - len(public)
                if public:
                    count = await _insert_entries(db, uid, conflict, public)
                    imported += count
                    skipped += len(public) - count
                progress["rows"] += len(batch)
        await db.commit()
    except BaseException:
        await db.rollback()
        raise
    return {"ok": True, "imported": imported, "skipped": skipped, "conflict": conflict}


async def _insert_entries(db, uid, conflict, public):
    dates = {created for created, _ in public}
    filters = (Entry.user_id == uid, Entry.created_at.in_(dates), Entry.is_private.is_(False))
    seen = set()
    if conflict == "skip":
        seen = set(await db.execute(select(Entry.created_at, Entry.title).where(*filters)))
    elif conflict == "overwrite":
        fts = table("entries_fts", column("rowid"))
        await db.execute(delete(fts).where(fts.c.rowid.in_(select(Entry.id).where(*filters))))
        await db.execute(delete(Entry.__table__).where(*filters))

    records = []
    latest = {}
    for created, row in public:
        key = (created, row["title"])
        if conflict == "skip":
            if key in seen:
                continue
            seen.add(key)
        values = {name: row[name] for name in ("primary_category", "title", "content", "mood", "ai_allowed")}
        for name in ("categories", "tags", "extra_json"):
            values[name] = json.loads(row[name]) if row[name] else None
        values.update(user_id=uid, created_at=created, updated_at=dt.datetime.fromisoformat(row["updated_at"]),
                      attachments=[], is_private=False)
        if conflict == "overwrite":
            latest[created] = len(records)
        records.append(values)
    if records:
        # One writer. Only index the new rowids, leaving older matches alone.
        floor = await db.scalar(select(func.coalesce(func.max(Entry.id), 0)))
        chosen = [records[i] for i in sorted(latest.values())] if latest else records
        await db.execute(insert(Entry.__table__), chosen)
        await entry_index.append_public(db, uid, floor)
    return len(records)


async def restore_snapshot(path: Path, db: AsyncSession, user_id: int, knowledge_dir: Path,
                           *, files_dir: Path | None = None, progress=None) -> dict:
    files_dir = Path(files_dir if files_dir is not None else settings.files_dir).resolve()
    knowledge_dir = knowledge_dir.resolve()
    progress = progress if progress is not None else {}
    progress.update(stage="checking")
    preview = inspect_snapshot(path)
    # inspect_snapshot has already rejected unknown versions. Only unversioned
    # exports lack the relational data needed for a full account restore.
    if preview["version"] == 0:
        raise BackupError("旧版备份只支持导入记录")
    # Serialize restore against other writes, including a second restore to this account.
    await db.execute(text("UPDATE users SET id=id WHERE id=:owner"), {"owner": user_id})
    for table in TABLES:
        if table == OPTIONAL_PREFERENCES:
            continue
        if (await db.execute(text(f'SELECT 1 FROM "{table}" WHERE user_id=:owner LIMIT 1'),
                             {"owner": user_id})).first():
            raise BackupError("完整恢复需要一个没有数据的新账户")

    storage.require(await storage.plan(db, path, preview, files_dir))
    ids: dict[str, dict[int, int]] = defaultdict(dict)
    batch = restore_files.FileBatch(files_dir)
    progress.update(stage="rows", rows=0, total_rows=sum(preview["counts"].values()),
                    bytes=0, total_bytes=preview["file_bytes"], files=0, total_files=preview["files"])
    try:
        with closing(_open_snapshot(path)) as snapshot:
            owner = _source_user(snapshot)
            if any(col[1] == "daily_budget" for col in snapshot.execute("PRAGMA table_info(users)")):
                budget = snapshot.execute("SELECT daily_budget FROM users").fetchone()[0]
                if budget is not None:
                    if not isinstance(budget, int) or not 0 <= budget <= 1440:
                        raise BackupError("备份中的每日时间预算无效")
                    await db.execute(text("UPDATE users SET daily_budget=:budget WHERE id=:uid"),
                                     {"budget": budget, "uid": user_id})
            # 图片只通过笔记 URL 引用。每次恢复都重新分配定长名称，避免多次迁移叠加 UUID。
            image_names = {}
            prefix = f"knowledge/{owner}/"
            for (rel,) in snapshot.execute("SELECT path FROM backup_files WHERE path LIKE ?", (prefix + "%",)):
                old_name = _filename(rel.removeprefix(prefix))
                image_names[old_name] = uuid.uuid4().hex + Path(old_name).suffix
            pattern = re.compile(
                rf"(/api/knowledge/images/){owner}/([^\n<>]+?\.(?:png|jpe?g|gif|webp|svg|bmp))(?=[)\s?#<>\"']|$)",
                re.IGNORECASE,
            )

            def replace_image(match):
                name = match[2] if match[2] in image_names else unquote(match[2])
                if name in image_names:
                    return f"{match[1]}{user_id}/{image_names[name]}"
                return match[0]

            for table in TABLES:
                if table not in preview["counts"]:
                    if (table == OPTIONAL_PREFERENCES or (table in V2_TABLES and preview["version"] == 1)
                            or (table in V3_TABLES and preview["version"] < 3)
                            or (table in V4_TABLES and preview["version"] < 4)):
                        continue
                    raise BackupError("备份缺少必要的数据表")
                if preview["counts"][table]:
                    await _restore_rows(snapshot, owner, table, await db.connection(), user_id, ids,
                                        lambda content: pattern.sub(replace_image, content), batch, progress)
            for old_name, new_name in image_names.items():
                await _restore_file(snapshot, f"knowledge/{owner}/{old_name}",
                                    knowledge_dir / str(user_id) / new_name, batch, progress)
        progress["stage"] = "index"
        await entry_index.rebuild_account(db, user_id)
        progress["stage"] = "commit"
        await batch.publish(db)
        await db.commit()
    except BaseException:
        await db.rollback()
        raise
    finally:
        if batch.targets:
            try:
                await restore_files.settle(db, batch.folder)
            except Exception:
                logging.getLogger("lifeos.restore").exception("Deferred cleanup until restart")
    return {**preview, "files": len(batch.targets)}


async def _restore_rows(snapshot, owner, table, connection, user_id, ids, rewrite_image, batch, progress):
    """Bounded executemany on the existing transaction. Never infer IDs from returned row order."""
    if table == OPTIONAL_PREFERENCES:
        await connection.exec_driver_sql("DELETE FROM growth_preferences WHERE user_id=?", (user_id,))
    references = REFERENCES.get(table, {})
    remap = table in REFERENCED
    if remap:
        # restore_snapshot already owns SQLite's writer lock. No other account
        # can allocate a conflicting rowid before commit. Only keep maps needed
        # by later tables, never one for every time segment or receipt.
        start = await connection.exec_driver_sql(f'SELECT coalesce(max(id), 0) FROM "{table}"')
        next_id = start.scalar_one() + 1

    allowed = set(Base.metadata.tables[table].columns.keys())
    cursor = snapshot.execute(f'SELECT * FROM "{table}" WHERE user_id=?', (owner,))
    cursor.row_factory = None
    fields = [col[0] for col in cursor.description]
    parent_links, pending, attachments = [], [], []
    sql, size = None, 0

    async def flush():
        await connection.exec_driver_sql(sql, pending)
        progress["rows"] += len(pending)
        pending.clear()
        for source, target in attachments:
            await _restore_file(snapshot, source, target, batch, progress)
        attachments.clear()
        progress["stage"] = "rows"

    for row in cursor:
        values = {key: val for key, val in zip(fields, row) if key in allowed}
        values["user_id"] = user_id
        old = values.pop("id", None)
        if remap:
            if not isinstance(old, int) or old in ids[table] or next_id > 2**63 - 1:
                raise BackupError("备份中的数据编号无效或重复")
            ids[table][old] = values["id"] = next_id
            next_id += 1
        if table == "tasks":
            parent = values.pop("parent_task_id", None)
            if parent is not None:
                parent_links.append((parent, values["id"]))
        elif table == "entries":
            if "goal_id" in values and values.get("is_private"):
                values["goal_id"] = None
            if values.get("attachments") not in (None, "null", "[]"):
                rels = []
                for rel in json.loads(values["attachments"] or "null") or []:
                    parts = rel.split("/")
                    if len(parts) != 3 or parts[:2] != [str(owner), str(old)]:
                        raise BackupError("备份中的附件引用无效")
                    new_rel = f"{user_id}/{values['id']}/{_filename(parts[2])}"
                    attachments.append((rel, batch.root / new_rel))
                    rels.append(new_rel)
                values["attachments"] = json.dumps(rels)
        elif table == "actions":
            if "session_only" not in values:
                values["session_only"] = int(bool(values.get("task_id") and (
                    values.get("auto_planned_on") or values.get("week_start"))))
            # Restored actions aren't part of this installation's undo batch.
            values.pop("auto_planned_on", None)
        elif table == "focus_timers":
            values.update(started_ms=None, version=uuid.uuid4().hex)
        elif table == "user_keys":
            values.update(admin_wrapped_dek=None, admin_kek_salt=None)
        elif table == "knowledge_notes":
            values["content_md"] = rewrite_image(values["content_md"])

        for field, target in references.items():
            if values.get(field) is not None:
                values[field] = ids[target][values[field]]
        if sql is None:
            # All identifiers come from the local metadata allowlist, never
            # arbitrary archive columns. Each row shares this table's layout.
            columns = ", ".join(f'"{key}"' for key in values)
            sql = f'INSERT INTO "{table}" ({columns}) VALUES ({",".join("?" for _ in values)})'
        pending.append(tuple(values.values()))
        size += sum(len(v) for v in row if isinstance(v, (str, bytes)))
        if len(pending) >= BATCH_ROWS or size >= CHUNK:
            await flush()
            size = 0
    if pending:
        await flush()
    for pos in range(0, len(parent_links), BATCH_ROWS):
        await connection.exec_driver_sql("UPDATE tasks SET parent_task_id=? WHERE id=?", [
            (ids["tasks"][parent], child) for parent, child in parent_links[pos:pos + BATCH_ROWS]])


async def _restore_file(snapshot, rel, target, batch, progress):
    item = snapshot.execute("SELECT rowid FROM backup_files WHERE path=?", (rel,)).fetchone()
    if item is None:
        raise BackupError("备份缺少附件文件")
    progress["stage"] = "files"
    with snapshot.blobopen("backup_files", "content", item[0], readonly=True) as source:
        if progress["bytes"] + len(source) > MAX_BYTES:
            raise BackupError("附件总大小超过恢复限制")
        with batch.stage(target).open("xb") as stream:
            while chunk := source.read(CHUNK):
                stream.write(chunk)
                progress["bytes"] += len(chunk)
                await asyncio.sleep(0)
            stream.flush()
            os.fsync(stream.fileno())
    progress["files"] += 1
    progress["stage"] = "rows"
