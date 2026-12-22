"""每日自动备份（保留最近 N 份）与可选的 WebDAV 同步。

设置保存在 config/backup_sync.json（与 llm_config.json 同目录），属于部署级配置。
"""
from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import json
import logging
import re
import uuid
from pathlib import Path

import httpx
from sqlalchemy import select

from . import backup, drill
from .. import db as appdb
from ..models import BackupCheckpoint, User

from ..config import CONFIG_DIR, settings

log = logging.getLogger("lifeos.backup")

SETTINGS_PATH = CONFIG_DIR / "backup_sync.json"
KEEP = 14  # 自动备份保留份数（按天轮转）
DEFAULTS = {
    "auto_enabled": True,
    "webdav_enabled": False,
    "webdav_url": "",
    "webdav_username": "",
    "webdav_password": "",
}
_batch_lock = asyncio.Lock()
SYNC_RETRY = dt.timedelta(minutes=10)


def load_settings() -> dict:
    cfg = dict(DEFAULTS)
    if SETTINGS_PATH.exists():
        try:
            cfg.update(json.loads(SETTINGS_PATH.read_text(encoding="utf-8")))
        except (json.JSONDecodeError, OSError):
            log.warning("backup_sync.json 无法解析，使用默认设置")
    return cfg


def save_settings(changes: dict) -> dict:
    cfg = load_settings()
    for key, value in changes.items():
        if key in DEFAULTS:
            cfg[key] = value
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    SETTINGS_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    return cfg


def public_settings() -> dict:
    """对外暴露的设置（不回传密码本身）。"""
    cfg = load_settings()
    return {
        "auto_enabled": cfg["auto_enabled"],
        "webdav_enabled": cfg["webdav_enabled"],
        "webdav_url": cfg["webdav_url"],
        "webdav_username": cfg["webdav_username"],
        "has_webdav_password": bool(cfg["webdav_password"]),
    }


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


def _destination(cfg):
    if not (cfg["webdav_enabled"] and cfg["webdav_url"]):
        return None
    # Never send an earlier snapshot to a newly configured destination.
    endpoint = [cfg["webdav_url"], cfg["webdav_username"]]
    return hashlib.sha256(json.dumps(endpoint).encode()).hexdigest()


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
    destination = _destination(load_settings())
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
            account["sync_pending"] = bool(destination and state.pending_destination == destination)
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


def _export_verified(target, uid, knowledge_dir, database):
    candidate = target.with_suffix(f".{uuid.uuid4().hex}.candidate")
    try:
        backup.export_snapshot(candidate, uid, knowledge_dir, database)
        fingerprint = drill.verify(candidate, uid)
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
    if isinstance(exc, backup.BackupError):
        return str(exc)
    if isinstance(exc, FileNotFoundError):
        return "缺少备份或附件文件"
    return "备份或恢复演练失败，请检查服务日志"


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
    """给所有账户做当日备份并按需同步到 WebDAV。返回给调度器/接口的结果。"""
    async with _batch_lock:
        return await _run_batch(knowledge_dir, force)


async def _run_batch(knowledge_dir: Path, force: bool) -> dict:
    cfg = load_settings()
    if not cfg["auto_enabled"] and not force:
        return {"skipped": True, "reason": "自动备份未启用"}

    destination = _destination(cfg)

    today = dt.date.today()
    directory = backups_dir()
    exported, errors = [], []
    pending = {}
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
                if (destination and state.pending_destination == destination
                        and (not state.retry_at or state.retry_at <= dt.datetime.now())):
                    pending[filename] = state
                continue

            filename, fingerprint = await backup_user(uid, username, knowledge_dir)
            stat = (directory / filename).stat()
            state = BackupCheckpoint(user_id=uid, day=today, size=stat.st_size, modified_ns=stat.st_mtime_ns,
                                     digest=fingerprint, verified_at=dt.datetime.now(), verify_error=None,
                                     pending_destination=destination, retry_at=None)
            async with appdb.SessionLocal() as db:
                await db.merge(state)
                await db.commit()
            exported.append(filename)
            if destination:
                pending[filename] = state
        except Exception as exc:
            log.exception("auto backup failed for user %s", uid)
            errors.append(f"{username}: {_failure(exc)}")
            if not state or state.day != today or state.size != 0:
                try:
                    async with appdb.SessionLocal() as db:
                        await db.merge(BackupCheckpoint(user_id=uid, day=today, size=0,
                                                       verify_error=_failure(exc), digest=None, verified_at=None,
                                                       pending_destination=None, retry_at=None))
                        await db.commit()
                except Exception:
                    log.exception("backup checkpoint failed for user %s", uid)

    if not (exported or errors or pending):
        return {"skipped": True, "reason": "暂无待备份或同步的账户"}
    if exported:
        rotate()
    sync_result = {"uploaded": 0, "error": None}
    if pending:
        sync_result = await sync_webdav(pending, cfg)
        succeeded = sync_result.pop("succeeded")
        async with appdb.SessionLocal() as db:
            for name, state in pending.items():
                if name in succeeded:
                    state.pending_destination = None
                    state.retry_at = None
                else:
                    state.retry_at = dt.datetime.now() + SYNC_RETRY
                await db.merge(state)
            await db.commit()
    return {"files": exported, "errors": errors, **sync_result}


async def sync_webdav(filenames: dict[str, BackupCheckpoint], cfg: dict | None = None) -> dict:
    """把备份目录里的指定文件上传到 WebDAV（PUT {url}/{filename}）。"""
    cfg = cfg or load_settings()
    base = cfg["webdav_url"].rstrip("/")
    if not base:
        return {"uploaded": 0, "error": "未配置 WebDAV 地址", "succeeded": set()}
    auth = (cfg["webdav_username"], cfg["webdav_password"]) if cfg["webdav_username"] else None
    succeeded, error = set(), None
    async with httpx.AsyncClient(timeout=60, follow_redirects=True) as client:
        for filename in filenames:
            try:
                data = await asyncio.to_thread((backups_dir() / filename).read_bytes)
                if hashlib.sha256(data).hexdigest() != filenames[filename].digest:
                    error = "备份文件校验失败，已停止上传该文件"
                    filenames[filename].verify_error = error
                    continue
                response = await client.put(f"{base}/{filename}", content=data, auth=auth)
                if response.status_code in (200, 201, 204):
                    succeeded.add(filename)
                else:
                    error = f"WebDAV 返回 {response.status_code}"
            except (OSError, httpx.HTTPError) as exc:
                error = f"WebDAV 同步失败：{exc}"
                if isinstance(exc, httpx.ConnectError):
                    break
    return {"uploaded": len(succeeded), "error": error, "succeeded": succeeded}
