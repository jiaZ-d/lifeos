"""Estimate peak local restore space. Never return server paths or device names."""
from __future__ import annotations

from contextlib import asynccontextmanager
import errno
from pathlib import Path
import shutil
import sqlite3
import uuid

from sqlalchemy import text

MIB = 1024 * 1024
RESERVE = 8 * MIB


@asynccontextmanager
async def staged_upload(file, folder, *, encrypted=None):
    """Stage public data in bounded chunks. Private data must already be encrypted."""
    temp = folder / f".upload-{uuid.uuid4().hex}.partial"
    try:
        with temp.open("xb") as out:
            if encrypted is not None:
                out.write(encrypted)
            else:
                while chunk := await file.read(512 * 1024):
                    out.write(chunk)
        yield temp
    finally:
        temp.unlink(missing_ok=True)


class InsufficientSpace(OSError):
    pass


def disk_full(exc):
    cause = getattr(exc, "orig", exc)
    return (isinstance(cause, InsufficientSpace) or getattr(cause, "errno", None) == errno.ENOSPC
            or getattr(cause, "sqlite_errorcode", None) == sqlite3.SQLITE_FULL)


def probe(path):
    parent = Path(path).resolve()
    while not parent.is_dir():
        if parent == parent.parent:
            raise OSError("Cannot locate volume")
        parent = parent.parent
    return parent.stat().st_dev or parent.anchor, shutil.disk_usage(parent).free


def require_staging(folder, size):
    try:
        _, available = probe(folder)
    except OSError:
        return  # The streaming limit and write-time errors remain authoritative.
    if size + RESERVE > available:
        raise InsufficientSpace("备份暂存空间不足，请清理本机空间后重新检查")


def estimate(parts):
    """Combine simultaneous demands on each device and reserve headroom only once."""
    grouped = {}
    for label, folder, required, staged in parts:
        if not required:
            continue
        try:
            key, free = probe(folder)
        except OSError:
            key, free = object(), None
        volume = grouped.setdefault(key, {"areas": [], "free_bytes": free, "staged_bytes": 0,
                                          "required_bytes": RESERVE, "short_bytes": None})
        volume["areas"].append(label)
        volume["required_bytes"] += required
        volume["staged_bytes"] += staged
        if free is not None:
            volume["free_bytes"] = min(volume["free_bytes"], free)
    volumes = list(grouped.values())
    state = "ready"
    for volume in volumes:
        if volume["free_bytes"] is None:
            if state == "ready":
                state = "unknown"
            continue
        # Compare gross demand to availability before this request's upload.
        volume["free_bytes"] += volume["staged_bytes"]
        volume["short_bytes"] = max(0, volume["required_bytes"] - volume["free_bytes"])
        if volume["short_bytes"]:
            state = "short"
    return {"state": state, "buffer_bytes": RESERVE, "volumes": volumes}


async def plan(db, path, preview, files_dir, *, upload=False, entries_only=False):
    size = path.stat().st_size
    parts = [("备份暂存", path.parent, size, size)] if upload else []
    database = next((p for _, name, p in await db.execute(text("PRAGMA database_list")) if name == "main"), "")
    if database:
        # Include database pages, FTS, secondary indexes and transaction journal.
        # This is an estimate. Actual ENOSPC still rolls back the whole import.
        rows = sum(preview["counts"].values())
        growing = max(2 * MIB, 3 * max(0, size - preview["file_bytes"]) + rows * 256)
        parts.append(("数据与索引", Path(database).parent, growing, 0))
    if not entries_only and preview["files"]:
        parts.append(("附件与图片", files_dir, preview["file_bytes"] + preview["files"] * 4096, 0))
    return estimate(parts)


def require(report):
    if report["state"] == "short":
        raise InsufficientSpace("恢复空间不足，请清理本机空间后重新检查")
