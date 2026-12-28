"""Measure first-page, latest-record and local year-report requests on synthetic SQLite data."""
import argparse
from contextlib import closing
import datetime as dt
import json
from pathlib import Path
import sqlite3
import statistics
import time
import tracemalloc

import httpx

from browser_e2e import browser_scratch, isolated_server

YEAR = "/api/timeline?view=year&date=2024-06-01&limit=50"


def populate(root, count, length):
    with closing(sqlite3.connect(root / "data/lifeos.db")) as db:
        uid, = db.execute("SELECT id FROM users WHERE username='timeline-bench'").fetchone()
        start = dt.date(2024, 1, 1)
        categories = ("work", "study", "work", "exercise", "routine", "work", "diet", "work")

        def fixture(i):
            stamp = f"{start + dt.timedelta(days=i % 366)} 08:00:00.000000"
            category = categories[i % len(categories)]
            return (uid, f"核对 {i:05d}", "x" * length, json.dumps([category]), category, stamp)

        db.executemany("""
            INSERT INTO entries(user_id,title,content,categories,primary_category,is_private,ai_allowed,created_at,updated_at)
            VALUES (?1,?2,?3,?4,?5,0,1,?6,?6)
        """, (fixture(i) for i in range(count)))
        db.commit()
        size = db.execute("PRAGMA page_count").fetchone()[0] * db.execute("PRAGMA page_size").fetchone()[0]
        last = db.execute("SELECT id FROM entries WHERE user_id=? ORDER BY created_at DESC,id DESC LIMIT 50", (uid,))
        return size, [key for key, in last][::-1]


def measure(client, root, args):
    from app.services import llm

    # Both versions run without an actual provider, even if the host has one.
    async def offline(*_, **__):
        raise llm.LLMUnavailable("isolated local report")

    llm.generate_json = offline
    auth = client.post("/api/auth/register", json={
        "username": "timeline-bench", "password": "Local-bench-211",
    }).raise_for_status().json()
    client.headers["Authorization"] = "Bearer " + auth["token"]
    size, expected = populate(root, args.rows, args.length)
    first = client.get(YEAR).raise_for_status().json()
    assert first["overview"]["entries"] == first["usable_entries"] == args.rows
    assert first["next_cursor"] and len(first["entries"]) == 50

    def overview():
        response = client.get(YEAR).raise_for_status()
        assert response.json() == first
        return 1, len(response.content)

    def latest():
        # Begin with the identical first page already visible. The old
        # client can only follow the next cursors. Keep at most 50 IDs.
        cursor = first["next_cursor"]
        calls = received = 0
        ids = []
        while cursor:
            args_ = {"after_at": cursor["at"], "after_id": cursor["id"]} if args.legacy else {"edge": "last"}
            response = client.get(YEAR + "&" + str(httpx.QueryParams(args_))).raise_for_status()
            payload = response.json()
            received += len(response.content)
            calls += 1
            ids = (ids + [item["id"] for item in payload["entries"]])[-50:]
            cursor = payload["next_cursor"]
            assert calls <= args.rows // 50
        assert ids == expected and calls == ((args.rows - 1) // 50 if args.legacy else 1)
        return calls, received

    def report():
        body = {"period_type": "year", "period_key": "2024"}
        if not args.legacy:
            body["compact"] = True
        response = client.post("/api/timeline/reports/generate", json=body).raise_for_status()
        payload = response.json()
        assert payload["source"] == "local" and payload["facts"]["total_entries"] == args.rows
        assert sum(payload["facts"]["category_counts"].values()) == args.rows
        if args.legacy:
            assert len(payload["facts"]["entries"]) == args.rows
        else:
            assert "entries" not in payload["facts"] and payload["facts"]["sample_size"] == 40
        return 1, len(response.content)

    cases = {"overview": overview, "latest": latest, "report": report}
    samples = {key: [] for key in cases}
    for n in range(args.repeats + 1):
        for name in list(cases)[::(1 if n % 2 == 0 else -1)]:
            start, cpu = time.perf_counter(), time.process_time()
            calls, received = cases[name]()
            elapsed = (time.perf_counter() - start) * 1000
            cpu = (time.process_time() - cpu) * 1000
            if n:
                samples[name].append({"ms": round(elapsed, 3), "cpu_ms": round(cpu, 3),
                                      "requests": calls, "bytes": received})
    # Allocations for the server and HTTP client. Excludes native SQLite
    # buffers. Never enable tracing while measuring wall-clock latency.
    peak = []
    if args.trace:
        for _ in range(3):
            tracemalloc.start()
            try:
                report()
                peak.append(tracemalloc.get_traced_memory()[1])
            finally:
                tracemalloc.stop()
    return {"rows": args.rows, "length": args.length, "legacy": args.legacy, "db_bytes": size,
            "latest_id": expected[-1], "report_peak_python_bytes": peak,
            "median_ms": {k: statistics.median(r["ms"] for r in v) for k, v in samples.items()}, "samples": samples}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, default=10000)
    parser.add_argument("--length", type=int, default=256)
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--legacy", action="store_true", help="Use v2.10 API paths on a separate baseline checkout")
    parser.add_argument("--trace", action="store_true")
    options = parser.parse_args()
    if (not 100 <= options.rows <= 10000 or not 1 <= options.repeats <= 20
            or not 1 <= options.length <= 131072 or options.length * options.rows > 64 * 1024**2):
        parser.error("Use 100..10000 rows, 1..20 repeats and at most 64 MiB of text")
    with browser_scratch(prefix="lifeos-period-bench-") as tmp:
        directory = Path(tmp).resolve()
        with isolated_server(directory) as base, httpx.Client(
            base_url=base, timeout=90, trust_env=False
        ) as http:
            print(json.dumps(measure(http, directory, options), indent=2))
