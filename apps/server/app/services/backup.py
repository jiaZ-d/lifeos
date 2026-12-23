"""Portable per-account SQLite backups and versioned restore."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import sqlite3
import uuid
from collections import defaultdict
from contextlib import closing
from pathlib import Path
from urllib.parse import unquote

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings
from ..db import Base
from . import restore_files

CHUNK = 512 * 1024

VERSION = 2
V2_TABLES = ("rewards", "reward_redemptions", "custom_achievements", "goal_snapshots")
MAX_BYTES = 256 * 1024 * 1024
OPTIONAL_PREFERENCES = "growth_preferences"
TABLES = (
    "goals", "entries", "tasks", "actions", "projections", "reports", "daily_summaries",
    "privacy_settings", "auto_plan_logs", "user_keys", "knowledge_domains",
    "knowledge_folders", "knowledge_notes", OPTIONAL_PREFERENCES, *V2_TABLES,
)
REFERENCES = {
    "entries": {"goal_id": "goals"},
    "reward_redemptions": {"reward_id": "rewards"},
    "goal_snapshots": {"goal_id": "goals", "action_id": "actions"},
    "tasks": {"goal_id": "goals", "parent_task_id": "tasks"},
    "actions": {"task_id": "tasks", "goal_id": "goals"},
    "knowledge_folders": {"domain_id": "knowledge_domains"},
    "knowledge_notes": {"folder_id": "knowledge_folders", "goal_id": "goals"},
}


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
        if version not in (0, 1, VERSION):
            raise BackupError("不支持此备份版本")
        counts = {
            table: snapshot.execute(f'SELECT count(*) FROM "{table}" WHERE user_id=?', (owner,)).fetchone()[0]
            for table in TABLES if table in tables
        }
        missing = [t for t in V2_TABLES if t not in tables]
        if version == VERSION and missing:
            raise BackupError("备份缺少成长或目标历史数据表")
        files, size = (0, 0)
        if version:
            files, size = snapshot.execute("SELECT count(*), coalesce(sum(length(content)), 0) FROM backup_files").fetchone()
        return {"version": version, "counts": counts, "missing": missing, "files": files, "file_bytes": size}


def legacy_entries(path: Path) -> list[sqlite3.Row]:
    with closing(_open_snapshot(path)) as snapshot:
        return snapshot.execute("SELECT * FROM entries WHERE user_id=?", (_source_user(snapshot),)).fetchall()


async def restore_snapshot(path: Path, db: AsyncSession, user_id: int, knowledge_dir: Path,
                           *, files_dir: Path | None = None, progress=None) -> dict:
    files_dir = Path(files_dir if files_dir is not None else settings.files_dir).resolve()
    knowledge_dir = knowledge_dir.resolve()
    progress = progress if progress is not None else {}
    progress.update(stage="checking")
    preview = inspect_snapshot(path)
    if preview["version"] not in (1, VERSION):
        raise BackupError("旧版备份只支持导入记录")
    # Serialize restore against other writes, including a second restore to this account.
    await db.execute(text("UPDATE users SET id=id WHERE id=:owner"), {"owner": user_id})
    for table in TABLES:
        if table == OPTIONAL_PREFERENCES:
            continue
        if (await db.execute(text(f'SELECT 1 FROM "{table}" WHERE user_id=:owner LIMIT 1'),
                             {"owner": user_id})).first():
            raise BackupError("完整恢复需要一个没有数据的新账户")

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
                columns = Base.metadata.tables[table].columns.keys()
                if table not in preview["counts"]:
                    if table == OPTIONAL_PREFERENCES or (table in V2_TABLES and preview["version"] == 1):
                        continue
                    raise BackupError("备份缺少必要的数据表")
                parent_links = []
                insert_row = None
                for row in snapshot.execute(f'SELECT * FROM "{table}" WHERE user_id=?', (owner,)):
                    values = {k: row[k] for k in row.keys() if k in columns and k != "id"}
                    if table == "entries" and "goal_id" in values and values.get("is_private"):
                        values["goal_id"] = None
                    if table == "actions":
                        # A restored action is user-selected, never part of this installation's undo batch.
                        values.pop("auto_planned_on", None)
                    values["user_id"] = user_id
                    parent = values.pop("parent_task_id", None) if table == "tasks" else None
                    for field, target in REFERENCES.get(table, {}).items():
                        if values.get(field) is not None:
                            values[field] = ids[target][values[field]]
                    if table == "user_keys":
                        values.update(admin_wrapped_dek=None, admin_kek_salt=None)
                    if table == OPTIONAL_PREFERENCES:
                        await db.execute(text("DELETE FROM growth_preferences WHERE user_id=:owner"),
                                         {"owner": user_id})
                    if table == "knowledge_notes":
                        values["content_md"] = pattern.sub(replace_image, values["content_md"])
                    if insert_row is None:
                        column_sql = ", ".join('"' + key + '"' for key in values)
                        insert_row = text(f'INSERT INTO "{table}" ({column_sql}) '
                                          f'VALUES ({",".join(f":{k}" for k in values)})')
                    result = await db.execute(insert_row, values)
                    progress["rows"] += 1
                    if "id" in row.keys():
                        ids[table][row["id"]] = result.lastrowid
                    if parent is not None:
                        parent_links.append((result.lastrowid, parent))
                    if table == "entries" and values.get("attachments") not in (None, "null", "[]"):
                        rels = []
                        for rel in json.loads(values.get("attachments") or "null") or []:
                            parts = rel.split("/")
                            if len(parts) != 3 or parts[:2] != [str(owner), str(row["id"])]:
                                raise BackupError("备份中的附件引用无效")
                            new_rel = f"{user_id}/{result.lastrowid}/{_filename(parts[2])}"
                            await _restore_file(snapshot, rel, files_dir / new_rel, batch, progress)
                            rels.append(new_rel)
                        await db.execute(text("UPDATE entries SET attachments=:rels WHERE id=:id"),
                                         {"rels": json.dumps(rels), "id": result.lastrowid})
                for child, parent in parent_links:
                    await db.execute(text("UPDATE tasks SET parent_task_id=:parent WHERE id=:child"),
                                     {"parent": ids["tasks"][parent], "child": child})
            for old_name, new_name in image_names.items():
                await _restore_file(snapshot, f"knowledge/{owner}/{old_name}",
                                    knowledge_dir / str(user_id) / new_name, batch, progress)
        from . import entry_index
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
