"""Batch recovery on both sides of commit, including collisions and mixed content."""
import asyncio
import sqlite3

import pytest
from sqlalchemy import select

from app import db as database
from app.api import stats
from app.config import settings
from app.models import RestoreReceipt
from app.services import backup, restore_files
from .acceptance import acceptance_client, get, post, register


@pytest.mark.parametrize("committed", [False, True])
async def test_recover_around_commit(acceptance_client, committed):
    root = settings.files_dir
    batch = restore_files.FileBatch(root)
    targets = [root / "2/3/sample.txt", root / "knowledge/2/picture.png"]
    for path in targets:
        batch.stage(path).write_bytes(b"content")
    async with database.SessionLocal() as db:
        await batch.publish(db)
        if committed:
            await db.commit()
        # Simulate losing the session before the commit or before receipt cleanup.
    assert all(file.is_file() for file in targets)
    await restore_files.recover(root)
    await restore_files.recover(root)
    assert all(path.exists() == committed for path in targets)
    assert not batch.folder.exists()
    async with database.SessionLocal() as db:
        assert not await db.scalar(select(RestoreReceipt.token))


async def test_interrupted_staging_and_collision_preserve_user_files(acceptance_client):
    root = settings.files_dir
    first = root / "1/2/first"
    other = first.with_name("keep")
    other.parent.mkdir(parents=True)
    other.write_bytes(b"unchanged")
    partial = restore_files.FileBatch(root)
    partial.stage(first).write_bytes(b"partial")
    batch = restore_files.FileBatch(root)
    for path in (first, other):
        batch.stage(path).write_bytes(b"new")
    async with database.SessionLocal() as db:
        with pytest.raises(FileExistsError):
            await batch.publish(db)
        await db.rollback()
    await restore_files.recover(root)
    assert other.read_bytes() == b"unchanged"
    assert not first.exists() and not batch.folder.exists() and not partial.folder.exists()


async def test_large_attachment_preview_progress_and_replay(acceptance_client, monkeypatch):
    client = acceptance_client
    auth = await register(client, "large")
    target = await register(client, "recipient")
    entry = await post(client, auth, "/api/entries", json={"categories": ["study"], "title": "Large"})
    payload = bytes(range(256)) * (48 * 1024) + b"end"
    await post(client, auth, f"/api/entries/{entry['id']}/attachments", files={"file": ("large.bin", payload)})
    check = await post(client, auth, "/api/stats/recovery-check")
    assert check["ok"] and check["files"] == 1
    snapshot = stats.BACKUP_DIR / check["file"]
    package = {"file": ("sample.db", snapshot.read_bytes())}
    preview = await post(client, target, "/api/stats/import/preview", files=package)
    assert preview["files"] == 1 and preview["file_bytes"] == len(payload)
    url = "/api/stats/restore-progress"
    reached, release = asyncio.Event(), asyncio.Event()
    original = backup._restore_file

    async def pause(*args):
        await original(*args)
        reached.set()
        await release.wait()

    monkeypatch.setattr(backup, "_restore_file", pause)
    job = asyncio.create_task(post(client, target, "/api/stats/import?conflict=restore", files=package))
    try:
        await asyncio.wait_for(reached.wait(), 15)
        state = await get(client, target, url)
        assert state["bytes"] == state["total_bytes"] == len(payload) and state["files"] == 1
        assert 0 < state["rows"] <= state["total_rows"]
        assert (await get(client, auth, url)) == {"stage": "idle"}
        assert (await client.post("/api/stats/recovery-check", headers=target)).status_code == 409
    finally:
        release.set()
        await job
    assert (await get(client, target, url)) == {"stage": "idle"}
    copied = (await get(client, target, "/api/entries"))[0]
    result = await client.get(f"/api/entries/{copied['id']}/attachments/0", headers=target)
    assert result.content == payload
    assert not list(settings.files_dir.glob(".restore-*"))


async def test_missing_second_file_rolls_back_and_can_retry(acceptance_client):
    client = acceptance_client
    owner = await register(client, "owner")
    target = await register(client, "recipient")
    entry = await post(client, owner, "/api/entries", json={"categories": ["study"]})
    for name in ("one", "two"):
        await post(client, owner, f"/api/entries/{entry['id']}/attachments", files={"file": (name, b"abc")})
    path = stats.BACKUP_DIR / (await post(client, owner, "/api/stats/export"))["file"]
    good = path.read_bytes()
    conn = sqlite3.connect(path)
    try:
        conn.execute("DELETE FROM backup_files WHERE path LIKE '%two'")
        conn.commit()
    finally:
        conn.close()
    url = "/api/stats/import?conflict=restore"
    refused = await client.post(url, headers=target, files={"file": ("broken.db", path.read_bytes())})
    assert refused.status_code == 400 and "附件" in refused.text
    assert await get(client, target, "/api/entries") == []
    assert not list(settings.files_dir.glob(".restore-*"))
    assert not list((settings.files_dir / "2").rglob("*"))
    assert (await post(client, target, url, files={"file": ("good.db", good)}))["files"] == 2
