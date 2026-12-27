"""Upgrade v1.5 through v2.1 databases and import their archives using disposable source copies."""
import asyncio
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[3]
BASELINES = {"v1.5": "f476397", "v1.6": "303204a", "v1.7": "cf300d7", "v1.8": "d177bc6", "v1.9": "2153b7a", "v2.0": "2673c8c",
             "v2.1": "660b9ef"}


async def exercise(root: Path, stage: str, version: str):
    import httpx
    sys.path.insert(0, str(root / stage / "apps/server"))
    from app.config import DATA_DIR
    from app.db import engine, init_db
    from app.main import app

    assert DATA_DIR == root / stage / "data"
    await init_db()
    credentials = {"username": "owner", "password": "Upgrade-test-123"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test/api/") as client:
        async def call(method, path, **kwargs):
            response = await client.request(method, path, **kwargs)
            response.raise_for_status()
            return response.json()

        async def auth(path, username):
            result = await call("POST", path, json={**credentials, "username": username})
            client.headers["Authorization"] = "Bearer " + result["token"]

        if stage == "old":
            await auth("auth/register", "owner")
            goal = await call("POST", "goals", json={"title": "Original", "tracking": "numeric", "target": 50})
            url = f"goals/{goal['id']}/review"
            review = await call("POST", url)
            decision = await call("POST", url + "/decision", json={
                "day": review["day"], "decision": "accepted", "title": "Original action",
            })
            if version in ("v1.8", "v1.9", "v2.0", "v2.1"):
                path = f"actions/{decision['action_id']}"
                await call("POST", path + "/complete")
                await call("PUT", path + "/actual", json={"minutes": 27})
            if version in ("v1.9", "v2.0", "v2.1"):
                await call("POST", "auth/pin/setup", json={"pin": "812590"})
                await call("POST", "entries", json={"content": "Private", "categories": ["study"],
                                                    "pin": "812590", "is_private": True})
                link = {"goal_id": goal["id"]} if version in ("v2.0", "v2.1") else {}
                await call("POST", "entries", json={"title": "Legacy", "categories": ["study"], **link})
                domain = await call("POST", "knowledge/domains", json={"name": "Legacy"})
                folder = await call("POST", f"knowledge/domains/{domain['id']}/folders", json={"name": "Folder"})
                await call("POST", "knowledge/notes", json={"folder_id": folder["id"], "title": "Old note", **link})
            sync = await call("POST", "stats/backup-now" if version in ("v1.7", "v1.8", "v1.9", "v2.0", "v2.1") else "stats/backup-sync")
            assert not sync["errors"]
            shutil.copyfile(DATA_DIR / "backups" / sync["files"][0], root / "old.db")
        else:
            await init_db()
            from app.services import backup_auto
            backup_auto.migrate_settings()
            assert backup_auto.load_settings() == {"auto_enabled": False}
            assert not (root / stage / "config/backup_sync.json").exists()
            from sqlalchemy import text
            async with engine.connect() as connection:
                columns = (await connection.execute(text("PRAGMA table_info(backup_checkpoints)"))).all()
                assert not {"pending_destination", "retry_at"}.intersection(c[1] for c in columns)
            await auth("auth/login", "owner")
            for mode in ("in-place", "archive"):
                if mode == "archive":
                    await auth("auth/register", "recipient")
                    await call("POST", "stats/import?conflict=restore",
                               files={"file": ("old.db", (root / "old.db").read_bytes())})
                today = await call("GET", "today")
                assert today["budget"]["limit"] is None
                assert today["timer"] is None
                assert (await call("GET", "today/focus"))["intention"] is None
                assert not (await call("GET", "plans/history"))["items"]
                assert [a["title"] for a in today["actions"]] == ["Original action"]
                action = today["actions"][0]
                if version in ("v1.8", "v1.9", "v2.0", "v2.1"):
                    assert action["original_date"] == action["date"]
                    assert action["original_minutes"] == 15 and action["actual_minutes"] == 27
                else:
                    assert all(action[key] is None for key in ("original_date", "original_minutes", "actual_minutes"))
                assert (await call("GET", "goals/weekly-results?weeks_ago=0"))["total"] == 0
                if version in ("v1.9", "v2.0", "v2.1"):
                    entries = await call("GET", "entries")
                    assert len(entries) == 2 and sum(e["is_private"] for e in entries) == 1
                    target = (await call("GET", "goals"))[0]["id"] if version in ("v2.0", "v2.1") else None
                    assert all(e.get("goal_id") == (None if e["is_private"] else target) for e in entries)
                    note = (await call("GET", "knowledge/recent"))[0]
                    assert (await call("GET", f"knowledge/notes/{note['id']}"))["goal_id"] == target
                assert (await call("GET", "stats/long-term"))["periods"][0]["observed"] == 1
                assert (await call("GET", "stats/review-impact"))["pending"] == 1
                assert (await call("POST", "stats/recovery-check"))["ok"]
                assert (await call("GET", "stats/execution"))["schedule"]["due"] == 0
                goals = await call("GET", "goals")
                assert len(goals) == 1 and goals[0]["title"] == "Original"
                review = await call("POST", f"goals/{goals[0]['id']}/review")
                assert review["decision"] == "accepted" and review["follow_up"]["pending"] == 1
                if mode == "in-place":
                    assert not (await call("POST", "stats/backup-now"))["errors"]
                    assert (await call("POST", "stats/backup-verify/1"))["ok"]
                print("PASS", version, mode, "to current, goal, decision and budget")
    await engine.dispose()


def main(version, baseline):
    scratch = ROOT / ".tmp-run"
    scratch.mkdir(exist_ok=True)
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("LIFEOS_", "PYTHONPATH"))}
    with tempfile.TemporaryDirectory(dir=scratch) as temp:
        root = Path(temp).resolve()
        archive = root / "old.zip"
        subprocess.run(["git", "archive", "-o", str(archive), baseline, "apps/server/app"], cwd=ROOT, check=True)
        with zipfile.ZipFile(archive) as bundle:
            bundle.extractall(root / "old")
        shutil.copytree(ROOT / "apps/server/app", root / "new/apps/server/app",
                        ignore=shutil.ignore_patterns("__pycache__"))
        for stage in ("old", "new"):
            if stage == "new":
                shutil.copytree(root / "old/data", root / "new/data")
                config = root / "new/config"
                config.mkdir()
                (config / "backup_sync.json").write_text('{"auto_enabled":false,"webdav_enabled":true}')
            subprocess.run([sys.executable, __file__, str(root), stage, version], check=True, env=env, cwd=root)


if __name__ == "__main__":
    if len(sys.argv) == 1:
        for version, baseline in BASELINES.items():
            main(version, baseline)
    else:
        asyncio.run(exercise(Path(sys.argv[1]), sys.argv[2], sys.argv[3]))
