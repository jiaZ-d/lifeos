"""每日自动备份（保留最近 N 份）与可选的 WebDAV 同步。

设置保存在 config/backup_sync.json（与 llm_config.json 同目录），属于部署级配置。
"""
from __future__ import annotations

import datetime as dt
import json
import logging
from pathlib import Path

import httpx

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
# 进程内防重：调度器每分钟唤醒一次，自动备份每天只跑一次
_last_run_date: dt.date | None = None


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
    """按修改时间保留最近 keep 份自动备份，返回被删除的文件名。"""
    files = sorted(
        (p for p in backups_dir().glob("auto-user*") if p.is_file()),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    removed = []
    for stale in files[keep:]:
        stale.unlink(missing_ok=True)
        removed.append(stale.name)
    return removed


def recent_backups(limit: int = 5) -> list[dict]:
    files = sorted(
        (p for p in backups_dir().glob("auto-user*") if p.is_file()),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )[:limit]
    return [{"file": p.name, "at": dt.datetime.fromtimestamp(p.stat().st_mtime).isoformat(timespec="seconds")}
            for p in files]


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


async def backup_user(user_id: int, username: str, knowledge_dir: Path) -> str:
    """为单个账户生成当日自动备份（覆盖同名文件），返回文件名。"""
    from starlette.concurrency import run_in_threadpool

    from ..services.backup import export_snapshot

    filename = f"auto-user{user_id}-{dt.date.today():%Y%m%d}.db"
    target = backups_dir() / filename
    database = await current_database_file()
    await run_in_threadpool(export_snapshot, target, user_id, knowledge_dir, database)
    removed = rotate()
    if removed:
        log.info("auto backup rotation removed: %s", removed)
    return filename


async def run_nightly(knowledge_dir: Path, *, force: bool = False) -> dict:
    """给所有账户做当日备份并按需同步到 WebDAV。返回给调度器/接口的结果。"""
    global _last_run_date
    today = dt.date.today()
    if not force and _last_run_date == today:
        return {"skipped": True, "reason": "今日已备份"}

    from .. import db as appdb
    from sqlalchemy import select
    from ..models import User

    cfg = load_settings()
    if not cfg["auto_enabled"] and not force:
        return {"skipped": True, "reason": "自动备份未启用"}

    exported: list[str] = []
    errors: list[str] = []
    async with appdb.SessionLocal() as db:
        users = (await db.execute(select(User.id, User.username))).all()
    for user_id, username in users:
        try:
            exported.append(await backup_user(user_id, username, knowledge_dir))
        except Exception as exc:  # 单个账户失败不影响其余账户
            log.exception("auto backup failed for user %s", user_id)
            errors.append(f"{username}: {exc}")

    sync_result = {"uploaded": 0, "error": None}
    if cfg["webdav_enabled"] and cfg["webdav_url"] and exported:
        sync_result = await sync_webdav(exported, cfg)

    _last_run_date = today
    return {"files": exported, "errors": errors, **sync_result}


async def sync_webdav(filenames: list[str], cfg: dict | None = None) -> dict:
    """把备份目录里的指定文件上传到 WebDAV（PUT {url}/{filename}）。"""
    cfg = cfg or load_settings()
    base = cfg["webdav_url"].rstrip("/")
    if not base:
        return {"uploaded": 0, "error": "未配置 WebDAV 地址"}
    auth = (cfg["webdav_username"], cfg["webdav_password"]) if cfg["webdav_username"] else None
    uploaded, error = 0, None
    try:
        async with httpx.AsyncClient(timeout=60, follow_redirects=True) as client:
            for filename in filenames:
                path = backups_dir() / filename
                response = await client.put(f"{base}/{filename}", content=path.read_bytes(), auth=auth)
                if response.status_code in (200, 201, 204):
                    uploaded += 1
                else:
                    error = f"WebDAV 返回 {response.status_code}"
                    break
    except httpx.HTTPError as exc:
        error = f"WebDAV 连接失败：{exc}"
    return {"uploaded": uploaded, "error": error}
