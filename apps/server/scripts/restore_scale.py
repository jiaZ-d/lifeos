"""Exercise a near-limit backup through real application routes, in a disposable project."""
import argparse
import asyncio
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import time

import httpx
from sqlalchemy import insert

from performance_audit import peak_mib, ROOT

MIB = 1024 * 1024


def fingerprint(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


async def chunks(path):
    with path.open("rb") as stream:
        while chunk := stream.read(512 * 1024):
            yield chunk


async def exercise(client, root, mib):
    from app.auth import create_token
    from app.config import settings
    from app.db import SessionLocal
    from app.models import User

    async with SessionLocal() as db:
        source, target = (await db.scalars(insert(User).returning(User.id), [
            {"username": name, "password_hash": "disabled"} for name in ("original", "restored")
        ])).all()
        await db.commit()

    async def post(url, **kwargs):
        r = await client.post("/api/" + url, **kwargs)
        assert r.is_success, (url, r.status_code, r.text[:250])
        return r.json()

    client.headers["Authorization"] = "Bearer " + create_token(source)
    goal = await post("goals", json={"title": "交付计划"})
    parent = None
    for level in ("year", "month", "week"):
        task = await post("tasks", json={"title": level, "goal_id": goal["id"], "parent_task_id": parent,
                                         "granularity": level})
        parent = task["id"]
    await post("actions", json={"title": "核对样稿", "task_id": parent})
    domain = await post("knowledge/domains", json={"name": "学习"})
    folder = await post(f"knowledge/domains/{domain['id']}/folders", json={"name": "图文"})
    image = await post("knowledge/upload-image", files={"file": ("测试.png", b"test-image")})
    await post("knowledge/notes", json={"folder_id": folder["id"], "title": "样稿", "goal_id": goal["id"],
                                        "content_md": f"![图]({image['url']})"})
    expected = []
    sample = root / "fixture.bin"
    for start in range(3):
        entry = await post("entries", json={"title": f"含附件的记录 {start}", "categories": ["work"],
                                            "goal_id": goal["id"]})
        for number in range(4):
            i = start * 4 + number
            with sample.open("wb") as stream:
                block = bytes([i]) * (MIB // 2)
                for _ in range(mib // 6):
                    stream.write(block)
            expected.append(fingerprint(sample))
            with sample.open("rb") as data:
                await post(f"entries/{entry['id']}/attachments", files={"file": (f"part{i}.bin", data)})
            sample.unlink()

    timings = {}
    start = time.perf_counter()
    package = await post("stats/export")
    path = root / "data/backups" / package["file"]
    length = path.stat().st_size
    assert mib * MIB < length <= 256 * MIB
    timings["export_s"] = round(time.perf_counter() - start, 3)
    client.headers["Authorization"] = "Bearer " + create_token(target)
    headers = {"Content-Length": str(length), "Content-Type": "application/octet-stream"}
    before = peak_mib()
    start = time.perf_counter()
    preview = (await client.put("/api/stats/import/preview", content=chunks(path), headers=headers)
               ).raise_for_status().json()
    timings["preview_s"] = round(time.perf_counter() - start, 3)
    assert preview["files"] == 13 and preview["space"]["state"] == "ready"
    assert preview["digest"] == fingerprint(path)
    headers["X-LifeOS-Preview"] = preview["digest"]
    start = time.perf_counter()
    result = (await client.put("/api/stats/import?conflict=restore", content=chunks(path), headers=headers)
              ).raise_for_status().json()
    timings["restore_s"] = round(time.perf_counter() - start, 3)
    assert result["files"] == 13 and result["counts"] == preview["counts"]
    after = peak_mib()
    with closing(sqlite3.connect(root / "data/lifeos.db")) as db:
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        keys = (target,)
        gid, = db.execute("SELECT id FROM goals WHERE user_id=?", keys).fetchone()
        assert gid != goal["id"]
        tasks = db.execute("SELECT id,parent_task_id,goal_id FROM tasks WHERE user_id=? ORDER BY id", keys).fetchall()
        assert len(tasks) == 3
        assert [row[1] for row in tasks] == [None, tasks[0][0], tasks[1][0]] and all(t[2] == gid for t in tasks)
        assert db.execute("SELECT task_id FROM actions WHERE user_id=?", keys).fetchone()[0] == tasks[-1][0]
        md, = db.execute("SELECT content_md FROM knowledge_notes WHERE user_id=? AND goal_id=?", (target, gid)).fetchone()
        assert md.startswith(f"![图](/api/knowledge/images/{target}/")
        new_image = md.split("](", 1)[1][:-1]
        assert (await client.get(new_image)).raise_for_status().content == b"test-image"
        got = []
        for eid, attached in db.execute("SELECT id,attachments FROM entries WHERE user_id=? AND goal_id=? ORDER BY id",
                                        (target, gid)):
            for rel in json.loads(attached):
                assert rel.startswith(f"{target}/{eid}/")
                got.append(fingerprint(settings.files_dir / rel))
        assert got == expected
    assert len((await post("entries/search", json={"q": "含附件"}))["results"]) == 3
    for pattern in (".incoming-*", ".restore-*", "*.partial"):
        assert not list(root.rglob(pattern))
    return {"package_bytes": length, "payload_mib": mib, "attachments_verified": len(got),
            "linked_image": True, "hierarchy": True, "integrity": True, "residue": 0,
            "peak_before_preview_mib": before, "peak_through_restore_mib": after, **timings}


async def run(root, mib):
    from app.config import DATA_DIR, CONFIG_DIR, settings
    from app.db import init_db, engine
    from app.main import app
    if (DATA_DIR.resolve() != root / "data" or CONFIG_DIR.resolve() != root / "config" or
            settings.database_url != f"sqlite+aiosqlite:///{root / 'data/lifeos.db'}"):
        raise RuntimeError("Expected a disposable project")
    try:
        await init_db()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            return await exercise(client, root, mib)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--mib", type=int, choices=range(6, 253, 6), default=252)
    args = parser.parse_args()
    if any(key.upper().startswith("LIFEOS_") for key in os.environ) or "app" in sys.modules:
        raise RuntimeError("Run standalone without LIFEOS_* overrides")
    scratch = ROOT / ".tmp-run"
    scratch.mkdir(exist_ok=True)
    if shutil.disk_usage(scratch).free < (4 * args.mib + 256) * MIB:
        raise RuntimeError("Insufficient space for the disposable fixture")
    with tempfile.TemporaryDirectory(dir=scratch) as tmp:
        root = Path(tmp).resolve()
        server = root / "apps/server"
        shutil.copytree(ROOT / "apps/server/app", server / "app", ignore=shutil.ignore_patterns("__pycache__"))
        sys.path.insert(0, str(server))
        os.chdir(root)
        try:
            print(json.dumps(asyncio.run(run(root, args.mib)), indent=2))
        finally:
            os.chdir(ROOT)
