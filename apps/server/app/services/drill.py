"""Replay an account backup with the real importer, isolated from the running app."""
from __future__ import annotations

import asyncio
import hashlib
import re
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from sqlalchemy import URL, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from ..db import Base
from ..models import User
from . import backup
from .growth import DAILY_CAP, POINTS_PER_ACTION


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _check_images(conn, files, source_uid, owner):
    # Check local Markdown images including names containing URL-encoded spaces.
    pattern = re.compile(r"!\[[^\]]*\]\(<?/api/knowledge/images/(\d+)/([a-f0-9]{32}[^)>]*)")
    for (content,) in conn.execute("SELECT content_md FROM knowledge_notes"):
        for uid, name in pattern.findall(content):
            if uid == str(owner) and re.fullmatch(r"[a-f0-9]{32}\.\w+", name.split()[0]):
                if (files / "knowledge" / uid / name.split()[0]).is_file():
                    continue
            if uid in (str(source_uid), str(owner)):
                raise backup.BackupError("笔记引用的图片缺失或未正确迁移")


def _balance(conn):
    earned = sum(min(DAILY_CAP, n * POINTS_PER_ACTION) for (n,) in conn.execute(
        "SELECT count(*) FROM actions WHERE status='done' AND growth_earned_on IS NOT NULL "
        "GROUP BY growth_earned_on"))
    redeemed = conn.execute("SELECT coalesce(sum(cost), 0) FROM reward_redemptions").fetchone()[0]
    return earned, redeemed


async def _replay(path: Path, database: Path, files: Path, uid: int, progress):
    engine = create_async_engine(URL.create("sqlite+aiosqlite", database=str(database)))
    try:
        async with engine.begin() as conn:
            await conn.execute(text("PRAGMA foreign_keys=ON"))
            await conn.run_sync(Base.metadata.create_all)
        async with AsyncSession(engine) as db:
            db.add(User(id=uid, username="drill", password_hash=""))
            await db.commit()
            return await backup.restore_snapshot(path, db, uid, files / "knowledge", files_dir=files, progress=progress)
    finally:
        await engine.dispose()


def _check(path: Path, uid: int, expected: str | None, progress) -> str:
    progress["stage"] = "checking"
    if not path.is_file() or path.is_symlink():
        raise backup.BackupError("备份文件缺失或路径无效")
    fingerprint = digest(path)
    if expected and fingerprint != expected:
        raise backup.BackupError("文件校验值变化，请重新备份")
    with TemporaryDirectory(dir=path.parent, prefix=".drill-") as temp, closing(backup._open_snapshot(path)) as src:
        if backup._source_user(src) != uid:
            raise backup.BackupError("备份账户不匹配")
        if src.execute("PRAGMA integrity_check").fetchone()[0] != "ok" or src.execute("PRAGMA foreign_key_check").fetchone():
            raise backup.BackupError("备份结构或数据关联损坏")
        database, files = Path(temp) / "drill.db", Path(temp) / "files"
        # Use a different account ID to exercise attachment and owner remapping.
        restored = asyncio.run(_replay(path, database, files, uid + 1, progress))
        progress["stage"] = "verifying"
        with closing(backup._open_snapshot(database)) as dest:
            if dest.execute("PRAGMA foreign_key_check").fetchone() or dest.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise backup.BackupError("恢复后数据关联或结构异常")
            for table, count in restored["counts"].items():
                actual = dest.execute(f'SELECT count(*) FROM "{table}" WHERE user_id=?', (uid + 1,)).fetchone()[0]
                if actual != count:
                    raise backup.BackupError("恢复后记录数不一致")
            _check_images(dest, files, uid, uid + 1)
            if _balance(src) != _balance(dest):
                raise backup.BackupError("恢复后成长值或兑换总额不一致")
        original = Counter()
        for (row_id,) in src.execute("SELECT rowid FROM backup_files"):
            with src.blobopen("backup_files", "content", row_id, readonly=True) as blob:
                checksum = hashlib.sha256()
                while chunk := blob.read(backup.CHUNK):
                    checksum.update(chunk)
                original[checksum.hexdigest()] += 1
        recovered = Counter(digest(file) for file in files.rglob("*") if file.is_file())
        if original != recovered:
            raise backup.BackupError("恢复后附件或图片不一致")
    return fingerprint


def verify(path: Path, uid: int, expected: str | None = None, progress=None) -> str:
    """Run on a worker thread. Return only a fingerprint, never account contents."""
    try:
        return _check(path, uid, expected, progress if progress is not None else {})
    except backup.BackupError:
        raise
    except (KeyError, ValueError, TypeError, IndexError, sqlite3.DatabaseError) as exc:
        raise backup.BackupError("备份损坏或数据关系无效") from exc
