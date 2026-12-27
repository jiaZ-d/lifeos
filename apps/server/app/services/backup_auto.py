"""Local daily account backups, isolated recovery checks and retention."""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import re
import uuid
from contextlib import closing
from pathlib import Path

from sqlalchemy import select

from . import backup, drill, storage
from .. import db as appdb
from ..models import BackupCheckpoint, User

from ..config import CONFIG_DIR, settings

log = logging.getLogger("lifeos.backup")

SETTINGS_PATH = CONFIG_DIR / "backup.json"
KEEP = 14  # 自动备份保留份数（按天轮转）
_batch_lock = asyncio.Lock()


def _read_enabled(path: Path) -> bool:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or type(data.get("auto_enabled", True)) is not bool:
        raise ValueError("invalid backup setting")
    return data.get("auto_enabled", True)


def load_settings() -> dict:
    if not SETTINGS_PATH.is_file():
        return {"auto_enabled": True}
    try:
        return {"auto_enabled": _read_enabled(SETTINGS_PATH)}
    except (OSError, ValueError):
        log.warning("无法读取本机备份设置，使用默认设置")
        return {"auto_enabled": True}


def save_settings(enabled: bool) -> None:
    SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    temp = SETTINGS_PATH.with_suffix(".tmp")
    temp.write_text(json.dumps({"auto_enabled": enabled}), encoding="utf-8")
    temp.replace(SETTINGS_PATH)


def migrate_settings() -> None:
    """Retain only the local enable flag from older installations."""
    legacy = SETTINGS_PATH.with_name("backup_sync.json")
    if not legacy.is_file():
        return
    try:
        if not SETTINGS_PATH.exists():
            save_settings(_read_enabled(legacy))
        legacy.unlink()
    except (OSError, ValueError):
        log.warning("旧版备份配置未能清理，已禁用旧版配置读取")


def backups_dir() -> Path:
    directory = Path(settings.files_dir).parent / "backups"  # data/backups，与手动备份同目录
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def rotate(keep: int = KEEP) -> list[str]:
    """每个账户按备份日期保留最近 keep 份，返回被删除的文件名。"""
    files = sorted(
        (p for p in backups_dir().glob("auto-user*.db") if p.is_file()),
        key=lambda p: p.name,
        reverse=True,
    )
    removed = []
    counts = {}
    for item in files:
        match = re.fullmatch(r"auto-user(\d+)-\d{8}\.db", item.name)
        if not match:
            continue
        owner = match[1]
        counts[owner] = counts.get(owner, 0) + 1
        if counts[owner] > keep:
            item.unlink(missing_ok=True)
            removed.append(item.name)
    return removed


def recent_backups(limit: int = 5) -> list[dict]:
    files = sorted(
        (p for p in backups_dir().glob("auto-user*.db") if p.is_file()),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )[:limit]
    return [{"file": p.name, "at": dt.datetime.fromtimestamp(p.stat().st_mtime).isoformat(timespec="seconds")}
            for p in files]


def _unchanged(path: Path, state: BackupCheckpoint) -> bool:
    try:
        stat = path.stat()
        return not path.is_symlink() and (stat.st_size, stat.st_mtime_ns) == (state.size, state.modified_ns)
    except OSError:
        return False


async def account_files(db):
    """Only file metadata is exposed to administrators, never account contents."""
    latest = {}
    for path in sorted(backups_dir().glob("auto-user*.db")):
        match = re.fullmatch(r"auto-user(\d+)-\d{8}\.db", path.name)
        if match and path.is_file():
            stat = path.stat()
            latest[int(match[1])] = {
                "at": dt.datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds"),
                "bytes": stat.st_size,
            }
    rows = await db.execute(select(User.id, User.username, BackupCheckpoint)
                            .outerjoin(BackupCheckpoint, BackupCheckpoint.user_id == User.id))
    accounts = []
    for uid, name, state in rows:
        account = {"user_id": uid, "username": name, **latest.get(uid, {})}
        if state:
            account["verify_error"] = state.verify_error
            account["can_verify"] = bool(state.size and state.digest)
            current = backups_dir() / _filename(uid, state.day)
            if state.verified_at and not state.verify_error:
                if _unchanged(current, state):
                    account["verified_at"] = state.verified_at.isoformat(timespec="seconds")
                else:
                    account["verify_error"] = "备份缺失或文件已变化，请重新演练"
        if state and state.day == dt.date.today():
            account["export_failed"] = state.size == 0
        accounts.append(account)
    return accounts


async def current_database_file() -> Path:
    """从当前引擎读出实际的 SQLite 文件路径（PRAGMA database_list）。

    不能从 engine.url 反推：Windows 反斜杠路径在 URL 里会被 SQLAlchemy
    编码/改写成 CWD 相对路径。"""
    from sqlalchemy import text

    from ..db import engine

    async with engine.connect() as conn:
        rows = (await conn.execute(text("PRAGMA database_list"))).all()
    for row in rows:
        if row[1] == "main" and row[2]:
            return Path(row[2])
    raise RuntimeError("无法确定当前数据库文件位置")


def _filename(uid: int, day: dt.date) -> str:
    return f"auto-user{uid}-{day:%Y%m%d}.db"


def _export_verified(target, uid, knowledge_dir, database, progress=None):
    candidate = target.with_name(f"{uuid.uuid4().hex}.candidate")
    try:
        backup.export_snapshot(candidate, uid, knowledge_dir, database)
        fingerprint = drill.verify(candidate, uid, None, progress)
        candidate.replace(target)
        return fingerprint
    finally:
        candidate.unlink(missing_ok=True)


async def backup_user(user_id: int, username: str, knowledge_dir: Path) -> tuple[str, str]:
    filename = _filename(user_id, dt.date.today())
    database = await current_database_file()
    fingerprint = await asyncio.to_thread(_export_verified, backups_dir() / filename,
                                          user_id, knowledge_dir, database)
    return filename, fingerprint


def _failure(exc):
    if storage.disk_full(exc):
        return "本机可用空间不足，请清理空间后重试"
    if isinstance(exc, backup.BackupError):
        return str(exc)
    if isinstance(exc, FileNotFoundError):
        return "缺少备份或附件文件"
    return "备份或恢复演练失败，请检查服务日志"


def _recovery_check(target, uid, knowledge_dir, database, checkpoint, progress):
    # Report the automatic copy independently. Never overwrite it to fix a failed check.
    automatic = {"state": "none", "day": None}
    if checkpoint:
        automatic["day"] = checkpoint.day
        path = backups_dir() / _filename(uid, checkpoint.day)
        try:
            if not checkpoint.digest or checkpoint.verify_error or not checkpoint.verified_at:
                automatic["state"] = "failed"
            elif path.is_symlink() or not path.is_file() or drill.digest(path) != checkpoint.digest:
                automatic["state"] = "changed"
            else:
                automatic["state"] = "verified"
        except OSError:
            automatic["state"] = "changed"
    result = {"automatic": automatic, "ok": False, "file": None}
    try:
        progress["stage"] = "export"
        _export_verified(target, uid, knowledge_dir, database, progress)
        with closing(backup._open_snapshot(target)) as conn:
            files = conn.execute("SELECT count(*) FROM backup_files").fetchone()[0]
        result.update(ok=True, file=target.name, size=target.stat().st_size, files=files,
                      counts=backup.inspect_snapshot(target)["counts"])
    except Exception as exc:
        log.exception("Recovery check failed for account %s", uid)
        result["error"] = _failure(exc)
    result["at"] = dt.datetime.now().isoformat(timespec="seconds")
    return result


async def recovery_check(target, uid, knowledge_dir, progress=None):
    """Build a separately downloadable, drill-tested account copy on request."""
    async with _batch_lock:
        database = await current_database_file()
        async with appdb.SessionLocal() as db:
            checkpoint = await db.get(BackupCheckpoint, uid)
        return await asyncio.to_thread(_recovery_check, target, uid, knowledge_dir, database, checkpoint,
                                       progress if progress is not None else {})


async def verify_checkpoint(uid: int) -> dict:
    async with _batch_lock, appdb.SessionLocal() as db:
        state = await db.get(BackupCheckpoint, uid)
        if not state or not state.digest or not state.size:
            raise backup.BackupError("没有可复验的自动备份，请先备份")
        path = backups_dir() / _filename(uid, state.day)
        try:
            if path.is_file() and path.stat().st_size != state.size:
                raise backup.BackupError("文件大小变化，请重新备份")
            await asyncio.to_thread(drill.verify, path, uid, state.digest)
            state.modified_ns = path.stat().st_mtime_ns
            state.verify_error = None
            state.verified_at = dt.datetime.now()
        except Exception as exc:
            log.exception("backup recheck failed for user %s", uid)
            state.verify_error = _failure(exc)
            state.verified_at = None
        await db.commit()
        return {"ok": not state.verify_error, "error": state.verify_error}


async def run_nightly(knowledge_dir: Path, *, force: bool = False) -> dict:
    """在本机为所有账户生成当日备份并执行恢复演练。"""
    async with _batch_lock:
        return await _run_batch(knowledge_dir, force)


async def _run_batch(knowledge_dir: Path, force: bool) -> dict:
    cfg = load_settings()
    if not cfg["auto_enabled"] and not force:
        return {"skipped": True, "reason": "自动备份未启用"}

    today = dt.date.today()
    directory = backups_dir()
    exported, errors = [], []
    async with appdb.SessionLocal() as db:
        rows = (await db.execute(select(User.id, User.username, BackupCheckpoint)
            .outerjoin(BackupCheckpoint, BackupCheckpoint.user_id == User.id)
            .order_by(User.id))).all()

    for uid, username, state in rows:
        filename = _filename(uid, today)
        path = directory / filename
        try:
            if (not force and state and state.day == today and state.size > 0 and state.digest and not state.verify_error
                    and _unchanged(path, state)):
                continue

            filename, fingerprint = await backup_user(uid, username, knowledge_dir)
            stat = (directory / filename).stat()
            state = BackupCheckpoint(user_id=uid, day=today, size=stat.st_size, modified_ns=stat.st_mtime_ns,
                                     digest=fingerprint, verified_at=dt.datetime.now(), verify_error=None)
            async with appdb.SessionLocal() as db:
                await db.merge(state)
                await db.commit()
            exported.append(filename)
        except Exception as exc:
            log.exception("auto backup failed for user %s", uid)
            errors.append(f"{username}: {_failure(exc)}")
            if not state or state.day != today or state.size != 0:
                try:
                    async with appdb.SessionLocal() as db:
                        await db.merge(BackupCheckpoint(user_id=uid, day=today, size=0,
                                                       verify_error=_failure(exc), digest=None, verified_at=None))
                        await db.commit()
                except Exception:
                    log.exception("backup checkpoint failed for user %s", uid)

    if not (exported or errors):
        return {"skipped": True, "reason": "暂无待备份的账户"}
    if exported:
        rotate()
    return {"files": exported, "errors": errors}
