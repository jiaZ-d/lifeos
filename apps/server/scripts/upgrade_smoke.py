"""Upgrade a real v1.5 database and import its archive using disposable source copies."""
import asyncio
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[3]
BASELINE = "f476397fc67f5f2de6396461e5922b168d765379"


async def exercise(root: Path, stage: str):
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
            await call("POST", url + "/decision", json={
                "day": review["day"], "decision": "accepted", "title": "Original action",
            })
            sync = await call("POST", "stats/backup-sync")
            assert not sync["errors"]
            shutil.copyfile(DATA_DIR / "backups" / sync["files"][0], root / "old.db")
        else:
            await init_db()
            await auth("auth/login", "owner")
            for mode in ("in-place", "archive"):
                if mode == "archive":
                    await auth("auth/register", "recipient")
                    await call("POST", "stats/import?conflict=restore",
                               files={"file": ("old.db", (root / "old.db").read_bytes())})
                today = await call("GET", "today")
                assert today["budget"]["limit"] is None
                assert [a["title"] for a in today["actions"]] == ["Original action"]
                goals = await call("GET", "goals")
                assert len(goals) == 1 and goals[0]["title"] == "Original"
                review = await call("POST", f"goals/{goals[0]['id']}/review")
                assert review["decision"] == "accepted" and review["follow_up"]["pending"] == 1
                if mode == "in-place":
                    assert not (await call("POST", "stats/backup-sync"))["errors"]
                    assert (await call("POST", "stats/backup-verify/1"))["ok"]
                print("PASS v1.5", mode, "to current, goal, decision and budget")
    await engine.dispose()


def main():
    scratch = ROOT / ".tmp-run"
    scratch.mkdir(exist_ok=True)
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("LIFEOS_", "PYTHONPATH"))}
    with tempfile.TemporaryDirectory(dir=scratch) as temp:
        root = Path(temp).resolve()
        archive = root / "old.zip"
        subprocess.run(["git", "archive", "-o", str(archive), BASELINE, "apps/server/app"], cwd=ROOT, check=True)
        with zipfile.ZipFile(archive) as bundle:
            bundle.extractall(root / "old")
        shutil.copytree(ROOT / "apps/server/app", root / "new/apps/server/app",
                        ignore=shutil.ignore_patterns("__pycache__"))
        for stage in ("old", "new"):
            if stage == "new":
                shutil.copytree(root / "old/data", root / "new/data")
            subprocess.run([sys.executable, __file__, str(root), stage], check=True, env=env, cwd=root)


if __name__ == "__main__":
    if len(sys.argv) == 1:
        main()
    else:
        asyncio.run(exercise(Path(sys.argv[1]), sys.argv[2]))
