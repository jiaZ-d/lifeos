"""Publish staged files with a database receipt so restart can distinguish a commit from a rollback."""
import json
import logging
import os
from pathlib import Path
import re
import uuid

from sqlalchemy import delete, select

from .. import db as appdb
from ..models import RestoreReceipt

log = logging.getLogger("lifeos.restore")


def _target(root, relative):
    path = Path(relative)
    parts = path.parts
    if (len(parts) != 3 or path.is_absolute() or path.drive or not parts[1].isdigit()
            or not (parts[0].isdigit() or parts[0] == "knowledge")
            or parts[2] in (".", "..") or ":" in parts[2]):
        raise ValueError("无效的恢复路径")
    target = root / path
    if target.resolve() != target or not target.is_relative_to(root):
        raise ValueError("恢复路径不能指向其他目录")
    return target


class FileBatch:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.token = uuid.uuid4().hex
        self.folder = self.root / (".restore-" + self.token)
        self.targets = []

    def stage(self, target):
        relative = target.relative_to(self.root).as_posix()
        _target(self.root, relative)
        if not self.targets:
            self.folder.mkdir(parents=True)
        self.targets.append(relative)
        return self.folder / str(len(self.targets))

    async def publish(self, db):
        if not self.targets:
            return
        # The receipt is visible after restart iff all imported rows committed.
        db.add(RestoreReceipt(token=self.token))
        await db.flush()
        pairs = []
        for i, relative in enumerate(self.targets, 1):
            path = self.folder / str(i)
            pairs.append([relative, path.stat().st_ino])
        with (self.folder / "manifest.tmp").open("x", encoding="utf8") as stream:
            json.dump(pairs, stream)
            stream.flush()
            os.fsync(stream.fileno())
        (self.folder / "manifest.tmp").rename(self.folder / "manifest")
        for i, (relative, _) in enumerate(pairs, 1):
            target = _target(self.root, relative)
            target.parent.mkdir(parents=True, exist_ok=True)
            source = self.folder / str(i)
            # Both operations fail if another file already occupies this destination.
            if os.name == "nt":
                source.rename(target)
            else:
                os.link(source, target)


def _cleanup(folder, committed):
    manifest = folder / "manifest"
    if not committed and manifest.is_file() and not manifest.is_symlink():
        for i, (relative, identity) in enumerate(json.loads(manifest.read_text(encoding="utf8")), 1):
            target = _target(folder.parent, relative)
            if not target.is_file():
                continue
            # Never remove an existing destination or a later replacement.
            if os.name == "nt":
                ours = not (folder / str(i)).exists() and identity and target.stat().st_ino == identity
            else:
                source = folder / str(i)
                ours = source.is_file() and source.samefile(target)
            if ours:
                target.unlink()
    for path in folder.iterdir():
        if path.name.isdigit() or path.name in ("manifest", "manifest.tmp"):
            path.unlink()
    folder.rmdir()


async def settle(db, folder):
    if not folder.exists():
        return
    token = folder.name.removeprefix(".restore-")
    committed = await db.scalar(select(RestoreReceipt.token).where(RestoreReceipt.token == token))
    _cleanup(folder, bool(committed))
    if committed:
        await db.execute(delete(RestoreReceipt).where(RestoreReceipt.token == token))
        await db.commit()


async def recover(root, backup_dir=None):
    """Single-server startup, before accepting writes or running scheduled backups."""
    if backup_dir:
        for path in backup_dir.glob(".incoming-*.upload"):
            if re.fullmatch(r"\.incoming-[a-f0-9]{32}\.upload", path.name) and path.is_file() and not path.is_symlink():
                try:
                    path.unlink()
                except OSError:
                    log.warning("Cannot remove interrupted upload %s", path.name)
    async with appdb.SessionLocal() as db:
        for folder in Path(root).resolve().glob(".restore-*"):
            if (not re.fullmatch(r"\.restore-[a-f0-9]{32}", folder.name) or not folder.is_dir()
                    or folder.is_symlink() or folder.resolve() != folder):
                continue
            try:
                await settle(db, folder)
            except (OSError, ValueError, TypeError):
                log.exception("Cannot clean up interrupted import %s. Retained for inspection.", folder.name)
        # A crash after removing the staging directory can leave an unused receipt.
        for receipt in await db.scalars(select(RestoreReceipt)):
            if not (Path(root) / (".restore-" + receipt.token)).exists():
                await db.delete(receipt)
        await db.commit()
