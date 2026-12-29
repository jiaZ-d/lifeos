"""Compare one local goal review at two account sizes. Use only trusted local builds."""
import argparse
from contextlib import closing
import datetime as dt
import json
from pathlib import Path
import sqlite3
import time
import tracemalloc

import httpx

import browser_e2e


def seed(root, goals, steps):
    today = dt.date.today()
    stamp = str(today - dt.timedelta(days=21)) + " 08:00:00.000000"
    deadline = str(today + dt.timedelta(days=9)) + " 00:00:00.000000"
    with closing(sqlite3.connect(root / "data/lifeos.db")) as db:
        uid, = db.execute("SELECT id FROM users WHERE username='review-measure'").fetchone()
        for goal in range(goals):
            gid = db.execute("""INSERT INTO goals(user_id,title,tracking,current_value,deadline,status,created_at,updated_at)
                VALUES(?,?,'plan',0,?,'active',?,?)""", (uid, f"报告{goal}", deadline, stamp, stamp)).lastrowid
            for j in range(steps):
                tid = db.execute("""INSERT INTO tasks(user_id,goal_id,granularity,title,priority,status,"order",created_at,updated_at)
                    VALUES(?,?,'week',?,2,'backlog',0,?,?)""", (uid, gid, f"核对第 {j} 页", stamp, stamp)).lastrowid
                done = j % 2 == 1
                date = today + dt.timedelta(days=-(j % 14) if done else (j + goal) % 30)
                db.execute("""INSERT INTO actions(user_id,task_id,title,date,minutes,status,done_at,postpone_count,created_at,updated_at)
                    VALUES(?,?,?,?,15,?,?,0,?,?)""", (uid, tid, f"阅读第 {j} 页", date,
                            "done" if done else "open", str(date) + " 12:00:00.000000" if done else None, stamp, stamp))
            if not goal:
                first = gid
        db.commit()
        return first


def measure(client, root, args):
    version = client.get("/api/health").raise_for_status().json()["version"]
    token = client.post("/api/auth/register", json={
        "username": "review-measure", "password": "Review-test-123"
    }).raise_for_status().json()["token"]
    client.headers["Authorization"] = "Bearer " + token
    gid = seed(root, args.goals, args.steps)
    path = f"/api/goals/{gid}/review"

    def once():
        response = client.post(path, json={"entries": []}).raise_for_status()
        status = response.json()
        assert status["goal"]["progress"] == .5 and status["goal"]["task_count"] == args.steps
        assert status["goal"]["gap"] == -20 and status["decision"] is None
        if "choices" in status:
            assert 1 <= len(status["choices"]["existing"]) <= 5
        return len(response.content)

    start = time.perf_counter()
    size = once()
    cold = (time.perf_counter() - start) * 1000
    samples = []
    start_cpu = time.process_time()
    for _ in range(args.repeats):
        start = time.perf_counter()
        assert once() == size
        samples.append(round((time.perf_counter() - start) * 1000, 3))
    cpu = 1000 * (time.process_time() - start_cpu) / args.repeats
    peak = []
    for _ in range(3):
        tracemalloc.start()
        try:
            once()
            peak.append(tracemalloc.get_traced_memory()[1])
        finally:
            tracemalloc.stop()
    return {"version": version, "goals": args.goals, "steps_per_goal": args.steps,
            "first_review_ms": round(cold, 3), "samples_ms": samples, "process_cpu_ms_per_review": round(cpu, 3),
            "response_bytes": size, "peak_python_bytes": peak}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, help="Use the backend and built web directory of the specified revision")
    parser.add_argument("--goals", type=int, default=100)
    parser.add_argument("--steps", type=int, default=100)
    parser.add_argument("--repeats", type=int, default=10)
    args = parser.parse_args()
    if not (1 <= args.goals <= 100 and 2 <= args.steps <= 100 and args.steps % 2 == 0 and 1 <= args.repeats <= 50):
        parser.error("Use 1..100 goals, 2..100 even steps and 1..50 repeats")
    if args.project:
        browser_e2e.REPO = args.project.resolve(strict=True)
    with browser_e2e.browser_scratch(prefix="lifeos-goal-measure-") as scratch:
        root = Path(scratch).resolve()
        with browser_e2e.isolated_server(root) as base, httpx.Client(base_url=base, trust_env=False, timeout=60) as client:
            print(json.dumps(measure(client, root, args)))
