"""Verify the desktop server entry point using disposable data and a loopback port."""
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx

REPO = Path(__file__).resolve().parents[3]


# Exits deliberately skip Python cleanup in a disposable child process.
INTERRUPT = """
import asyncio, os, sys
from pathlib import Path
from app import db
from app.config import DATA_DIR, settings
from app.services import backup, restore_files

async def run():
    assert DATA_DIR.resolve() == Path.cwd().parents[1] / "data"
    before = sys.argv[2] == "before"
    source = DATA_DIR / "backups" / sys.argv[1]
    uploaded = source.with_name(".incoming-" + ("a" if before else "b") * 32 + ".upload")
    uploaded.write_bytes(source.read_bytes())
    original = restore_files.FileBatch.publish
    async def publish(self, session):
        await original(self, session)
        assert self.targets
        if before:
            os._exit(73)
    async def settled(*args):
        os._exit(74)
    restore_files.FileBatch.publish = publish
    restore_files.settle = settled
    async with db.SessionLocal() as session:
        await backup.restore_snapshot(uploaded, session, 3 if before else 4, settings.files_dir / "knowledge")
asyncio.run(run())
"""


def main():
    scratch = REPO / ".tmp-run"
    scratch.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=scratch) as temp:
        root = Path(temp)
        server = root / "apps/server"
        shutil.copytree(REPO / "apps/server/app", server / "app", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(REPO / "apps/web/dist", root / "apps/web/dist")
        (root / "config").mkdir()
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("LIFEOS_", "PYTHONPATH"))}
        credentials = {"username": "restart-check", "password": "Smoke-test123"}
        for attempt in range(2):
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                host, port = sock.getsockname()
            (root / "config/server.json").write_text(json.dumps({"host": host, "port": port}))
            proc = subprocess.Popen([sys.executable, "-m", "app.main"], cwd=server, env=env)
            try:
                with httpx.Client(base_url=f"http://{host}:{port}", trust_env=False) as client:
                    for _ in range(100):
                        if proc.poll() is not None:
                            raise RuntimeError("Server exited during startup")
                        try:
                            assert client.get("/api/health").raise_for_status().json()["status"] == "ok"
                            break
                        except httpx.ConnectError:
                            time.sleep(0.1)
                    else:
                        raise TimeoutError("Server unavailable")
                    assert (root / "data/lifeos.db").is_file()
                    assert "text/html" in client.get("/knowledge").headers["content-type"]
                    if attempt == 0:
                        token = client.post("/api/auth/register", json=credentials).raise_for_status().json()["token"]
                        client.headers["Authorization"] = f"Bearer {token}"
                        client.post("/api/goals", json={"title": "Restart goal"}).raise_for_status()
                        client.put("/api/llm/auto-review", json={"enabled": True}).raise_for_status()
                        action = client.post("/api/actions", json={"title": "Read", "minutes": 25}).raise_for_status().json()
                        path = f"/api/actions/{action['id']}"
                        client.post(path + "/complete").raise_for_status()
                        client.put(path + "/actual", json={"minutes": 31}).raise_for_status()
                        domain = client.post("/api/knowledge/domains", json={"name": "Test"}).raise_for_status().json()
                        book = client.post(f"/api/knowledge/domains/{domain['id']}/folders",
                                           json={"name": "Notebook"}).raise_for_status().json()
                        note = {"folder_id": book["id"], "title": "Persistent", "request_id": "a" * 32}
                        receipt = client.post("/api/knowledge/notes", json=note).raise_for_status().json()
                        batch = client.post("/api/stats/backup-now").raise_for_status().json()
                        snapshot = root / "data/backups" / batch["files"][0]
                        saved_at = snapshot.stat().st_mtime_ns
                        for username in ("sender", "before", "after"):
                            who = client.post("/api/auth/register", json={**credentials, "username": username}).raise_for_status().json()
                            if username == "after":
                                restored_token = who["token"]
                            if username == "sender":
                                client.headers["Authorization"] = "Bearer " + who["token"]
                                removed = {"categories": ["work"], "content": "Removed", "request_id": "c" * 32}
                                prior = client.post("/api/entries", json=removed).raise_for_status().json()
                                client.delete(f"/api/entries/{prior['id']}").raise_for_status()
                                entry = client.post("/api/entries", json={"categories": ["work"]}).raise_for_status().json()
                                client.post(f"/api/entries/{entry['id']}/attachments",
                                            files={"file": ("proof.bin", b"restore proof")}).raise_for_status()
                                package = client.post("/api/stats/export").raise_for_status().json()["file"]
                    else:
                        client.headers["Authorization"] = f"Bearer {token}"
                        assert client.get("/api/auth/me").raise_for_status().json()["username"] == credentials["username"]
                        assert client.get("/api/goals").raise_for_status().json()[0]["title"] == "Restart goal"
                        assert client.get("/api/llm/daily-summary").raise_for_status().json()["auto_ai_review"]
                        totals = client.get("/api/stats/execution").raise_for_status().json()["totals"]
                        assert totals["measured"] == 31 and totals["estimated"] == 25
                        assert client.post("/api/knowledge/notes", json=note).raise_for_status().json() == receipt
                        assert len(client.get("/api/knowledge/recent").raise_for_status().json()) == 1
                        client.headers["Authorization"] = "Bearer " + restored_token
                        retry = client.post("/api/entries", json=removed)
                        assert retry.status_code == 409 and retry.headers["X-LifeOS-Entry-State"] == "retired"
                        assert len(client.get("/api/entries").raise_for_status().json()) == 1
                        print("PASS note retry after restart and deleted entry retry after interrupted backup restore")
                        db = sqlite3.connect(root / "data/lifeos.db")
                        try:
                            assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
                            assert db.execute("SELECT size FROM backup_checkpoints").fetchall() == [(snapshot.stat().st_size,)]
                            assert snapshot.stat().st_mtime_ns == saved_at
                            assert not db.execute("PRAGMA foreign_key_check").fetchall()
                            assert not db.execute("SELECT token FROM restore_receipts").fetchall()
                            assert not db.execute("SELECT id FROM entries WHERE user_id=3").fetchall()
                            linked = db.execute("SELECT attachments FROM entries WHERE user_id=4").fetchone()[0]
                            files = root / "data/files"
                            assert (files / json.loads(linked)[0]).read_bytes() == b"restore proof"
                            assert not list((files / "3").rglob("*.bin"))
                            assert not list(files.glob(".restore-*"))
                            assert not list(snapshot.parent.glob(".incoming-*.upload"))
                            print("PASS process interruption before and after restore commit")
                        finally:
                            db.close()
            finally:
                proc.terminate()
                proc.wait(timeout=10)
            if attempt == 0:
                for phase, code in [("before", 73), ("after", 74)]:
                    result = subprocess.run([sys.executable, "-c", INTERRUPT, package, phase],
                                            cwd=server, env=env, timeout=20)
                    assert result.returncode == code
                assert len(list((root / "data/files").glob(".restore-*"))) == 2
        # Reopen after the worker exits, allowing Windows to release WAL handles.
        for retry in range(6):
            db = sqlite3.connect(root / "data/lifeos.db")
            try:
                assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
                assert db.execute("SELECT title FROM goals").fetchall() == [("Restart goal",)]
                break
            except sqlite3.OperationalError as exc:
                if retry == 5 or "disk I/O" not in str(exc):
                    raise
                print("Retrying offline check", exc.sqlite_errorname)
            finally:
                db.close()
            time.sleep(0.5)
        print("PASS restart, SPA, session, goal, review preference, execution, backup checkpoint and SQLite integrity")


if __name__ == "__main__":
    main()
