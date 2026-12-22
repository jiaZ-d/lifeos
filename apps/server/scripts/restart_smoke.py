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
                        batch = client.post("/api/stats/backup-now").raise_for_status().json()
                        snapshot = root / "data/backups" / batch["files"][0]
                        saved_at = snapshot.stat().st_mtime_ns
                    else:
                        client.headers["Authorization"] = f"Bearer {token}"
                        assert client.get("/api/auth/me").raise_for_status().json()["username"] == credentials["username"]
                        assert client.get("/api/goals").raise_for_status().json()[0]["title"] == "Restart goal"
                        assert client.get("/api/llm/daily-summary").raise_for_status().json()["auto_ai_review"]
                        totals = client.get("/api/stats/execution").raise_for_status().json()["totals"]
                        assert totals["measured"] == 31 and totals["estimated"] == 25
                        db = sqlite3.connect(root / "data/lifeos.db")
                        try:
                            assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
                            assert db.execute("SELECT size FROM backup_checkpoints").fetchall() == [(snapshot.stat().st_size,)]
                            assert snapshot.stat().st_mtime_ns == saved_at
                            assert not db.execute("PRAGMA foreign_key_check").fetchall()
                        finally:
                            db.close()
            finally:
                proc.terminate()
                proc.wait(timeout=10)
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
