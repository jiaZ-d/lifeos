"""Restore plans are local, volume-aware and rechecked under the writer lock."""
from contextlib import closing
import errno
import sqlite3
import hashlib

from app.api import stats
from app.config import settings
from app.services import backup, restore_files
from .acceptance import acceptance_client, get, post, register
from .test_reliability_restore import archive
from app.services import storage

BASE = "/api/stats/import"
PREVIEW = BASE + "/preview"
RESTORE = BASE + "?conflict=restore"
MIB = 1024 * 1024


def test_capacity_charges_each_volume_once_and_does_not_guess_missing_free_space(monkeypatch):
    def probe(path):
        if path == "unknown":
            raise OSError()
        return (1, 10 * MIB) if path == "shared" else (2, 9 * MIB)

    monkeypatch.setattr(storage, "probe", probe)
    parts = [("upload", "shared", MIB, MIB), ("db", "shared", 2 * MIB, 0), ("files", "other", MIB, 0)]
    ready = storage.estimate(parts)
    assert ready["state"] == "ready" and len(ready["volumes"]) == 2
    assert ready["volumes"][0]["required_bytes"] == ready["volumes"][0]["free_bytes"] == 11 * MIB
    parts.append(("unchecked", "unknown", 1, 0))
    assert storage.estimate(parts)["state"] == "unknown"
    report = storage.estimate(parts + [("extra", "other", 1, 0)])
    assert report["state"] == "short" and report["volumes"][1]["short_bytes"] == 1


async def sample(c):
    source = await register(c, "capacity-source")
    target = await register(c, "capacity-copy")
    entry = await post(c, source, "/api/entries", json={"categories": ["study"], "content": "附件示例"})
    await post(c, source, f"/api/entries/{entry['id']}/attachments", files={"file": ("data.txt", b"x" * 280000)})
    return target, await archive(c, source)


async def test_streamed_restore_preview_matches_package_and_releases_upload(acceptance_client):
    c = acceptance_client
    target, raw = await sample(c)
    assert (await c.put(PREVIEW, content=raw)).status_code == 401
    preview = (await c.put(PREVIEW, headers=target, content=raw)).raise_for_status().json()
    assert preview["digest"] == hashlib.sha256(raw).hexdigest()
    space = preview["space"]
    assert space["state"] == "ready" and len(space["volumes"]) == 1
    volume = space["volumes"][0]
    assert volume["required_bytes"] > len(raw) + 280000 and volume["short_bytes"] == 0
    assert str(stats.BACKUP_DIR) not in str(space) and "capacity-source" not in str(space)
    assert not list(stats.BACKUP_DIR.glob(".incoming-*"))
    verified = {**target, "X-LifeOS-Preview": preview["digest"]}
    assert (await c.put(RESTORE, headers=target, content=raw)).status_code == 428
    assert (await c.put(RESTORE, headers=verified, content=raw + b"x")).status_code == 409
    assert not await get(c, target, "/api/entries")
    result = (await c.put(RESTORE, headers=verified, content=raw)).raise_for_status().json()
    assert result["files"] == 1 and len(await get(c, target, "/api/entries")) == 1
    assert not list(stats.BACKUP_DIR.glob(".incoming-*"))


async def test_restore_refuses_new_shortage_before_writing(acceptance_client, monkeypatch):
    c = acceptance_client
    target, raw = await sample(c)
    files = {"file": ("account.db", raw)}
    good = await post(c, target, PREVIEW, files=files)
    assert good["space"]["state"] == "ready"
    original = storage.probe
    monkeypatch.setattr(storage, "probe", lambda path: (1, 9 * MIB))
    low = await post(c, target, PREVIEW, files=files)
    assert low["space"]["state"] == "short" and low["space"]["volumes"][0]["short_bytes"] > 0
    verified = {**target, "X-LifeOS-Preview": good["digest"]}
    for r in [await c.post(RESTORE, headers=target, files=files),
              await c.put(RESTORE, headers=verified, content=raw)]:
        assert r.status_code == 507 and "空间" in r.text
    assert not await get(c, target, "/api/entries")
    assert not list(stats.BACKUP_DIR.glob(".incoming-*"))
    assert not list(settings.files_dir.glob(".restore-*"))
    monkeypatch.setattr(storage, "probe", original)
    assert (await post(c, target, RESTORE, files=files))["ok"]


async def test_limits_stream_errors_and_mid_restore_disk_full_roll_back(acceptance_client, monkeypatch):
    c = acceptance_client
    target, raw = await sample(c)
    async def pieces():
        yield raw[:5000]
        yield raw[5000:]
    with monkeypatch.context() as m:
        m.setattr(backup, "MAX_BYTES", 5120)
        assert (await c.put(PREVIEW, headers=target, content=raw)).status_code == 413
        assert (await c.put(PREVIEW, headers=target, content=pieces())).status_code == 413
    def fail(*args):
        raise OSError(errno.ENOSPC, "fixture")
    with monkeypatch.context() as m:
        m.setattr(restore_files.FileBatch, "publish", fail)
        r = await c.post(RESTORE, headers=target, files={"file": ("fixture.db", raw)})
        assert r.status_code == 507
    assert not await get(c, target, "/api/entries")
    assert not list(stats.BACKUP_DIR.glob(".incoming-*"))
    assert not list(settings.files_dir.glob(".restore-*"))
    assert (await get(c, target, "/api/stats/restore-progress"))["stage"] == "idle"
    assert (await post(c, target, RESTORE, files={"file": ("fixture.db", raw)}))["files"] == 1


async def test_public_import_collision_rules_and_atomicity_across_batches(acceptance_client, tmp_path, monkeypatch):
    client = acceptance_client
    user = await register(client, "import-public")
    other = await register(client, "other-public")
    original = await post(client, other, "/api/entries", json={"categories": ["work"], "title": "其他账户"})
    monkeypatch.setattr(backup, "BATCH_ROWS", 2)
    raw = tmp_path / "v0.db"
    with closing(sqlite3.connect(raw)) as con:
        con.executescript("""
            CREATE TABLE users(id INTEGER PRIMARY KEY);
            INSERT INTO users VALUES (41);
            CREATE TABLE entries(user_id, title, content, primary_category, categories, mood, ai_allowed, tags,
                                 extra_json, created_at, updated_at, is_private);
        """)
        con.executemany("""INSERT INTO entries VALUES
            (41, ?, ?, 'work', '["work"]', 3, 0, '["导入标签"]', null, ?, ?, ?)""", [
            (title, content, original["created_at"], original["updated_at"], private)
            for title, content, private in [
                ("共同标题", "较早一条", 0), ("共同标题", "组内重复", 0), ("共同标题", "跨组重复", 0),
                ("私密标题", "不要导入", 1), (None, "没有标题", 0), ("结尾标题", "末条正文", 0)
            ]])
        con.commit()

    async def apply(conflict):
        return await post(client, user, f"{BASE}?conflict={conflict}", files={"file": ("old.db", raw.read_bytes())})

    async def hits(q):
        return (await post(client, user, "/api/entries/search", json={"q": q}))["results"]

    assert (await apply("skip"))["imported"] == 3
    assert (await apply("skip"))["skipped"] == 6
    assert len(await hits("导入标签")) == 3
    assert (await apply("duplicate"))["imported"] == 5
    assert len(await hits("导入标签")) == 8
    assert (await apply("overwrite"))["imported"] == 5
    assert [item["content"] for item in await hits("导入标签")] == ["末条正文"]
    assert not await hits("较早一条") and not await hits("私密标题")
    assert len(await get(client, other, "/api/entries")) == 1
    with closing(sqlite3.connect(raw)) as con:
        con.execute("UPDATE entries SET tags='invalid-json' WHERE title='结尾标题'")
        con.commit()
    res = await client.post(BASE + "?conflict=duplicate", headers=user, files={"file": ("old.db", raw.read_bytes())})
    assert res.status_code == 400
    assert len(await get(client, user, "/api/entries")) == len(await hits("导入标签")) == 1
