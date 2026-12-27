"""Measure the same visible work in an isolated LifeOS project, with no external services.

Copy this script into either checkout and use --legacy for the unpaged client.
Results include ASGI routing, authorization, SQLite, serialization and client JSON
decoding. Browser rendering and network time are deliberately measured separately.
"""
import argparse
import asyncio
import datetime as dt
import json
import math
import os
from pathlib import Path
import shutil
import sqlite3
import statistics
import sys
import tempfile
import time

import httpx
from sqlalchemy import insert, text

ROOT = Path(__file__).resolve().parents[3]


def peak_mib():
    """Process high-water mark, including fixture setup and the in-process client."""
    if sys.platform == "win32":
        import ctypes as c
        from ctypes import wintypes as w

        class Counters(c.Structure):
            _fields_ = [("cb", w.DWORD), ("faults", w.DWORD), ("peak", c.c_size_t),
                        ("rest", c.c_size_t * 7)]

        stats = Counters()
        current = c.windll.kernel32.GetCurrentProcess
        current.restype = w.HANDLE
        if not c.windll.psapi.GetProcessMemoryInfo(w.HANDLE(current()), c.byref(stats), c.sizeof(stats)):
            raise c.WinError()
        return round(stats.peak / 2**20, 2)
    import resource
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (2**20 if sys.platform == "darwin" else 1024), 2)


async def seed(client, count):
    from app.db import SessionLocal
    from app.auth import create_token
    from app.models import Entry, Goal, Action, WorkSession, User
    from app.services import entry_index

    # The password hasher's one-off allocation would obscure the search high-water
    # mark. Insert the same synthetic account in both versions, then authenticate
    # every measured request through the app's normal token dependency.
    now = dt.datetime.combine(dt.date.today(), dt.time(8))
    async with SessionLocal() as db:
        uid = await db.scalar(insert(User).values(
            username="benchmark", password_hash="disabled").returning(User.id))
        client.headers["Authorization"] = "Bearer " + create_token(uid)
        await db.execute(insert(Goal), [dict(user_id=uid, title=f"Goal {i}") for i in range(100)])
        for first in range(0, count, 250):
            days = [now - dt.timedelta(days=i % 1460) for i in range(first, min(count, first + 250))]
            await db.execute(insert(Entry), [
                dict(user_id=uid, title=f"工作复盘 {first + i}", primary_category="work", categories=["work"],
                     content="里程碑 " + "x" * 252, tags=["进展"], created_at=day, updated_at=day)
                for i, day in enumerate(days)])
            rows = await db.execute(insert(Action).returning(Action.id, Action.date), [
                dict(user_id=uid, title=f"Task {first + i}", date=day.date(), status="done",
                     actual_minutes=25, growth_earned_on=day.date(), done_at=day)
                for i, day in enumerate(days)])
            await db.execute(insert(WorkSession), [
                dict(user_id=uid, action_id=aid, day=day - dt.timedelta(days=ago), minutes=minutes)
                for aid, day in rows for ago, minutes in ((1, 10), (0, 15))])
        await entry_index.rebuild_account(db, uid)
        await db.commit()


def summary(samples, cpu, size):
    return {"p50_ms": round(statistics.median(samples), 3),
            "samples_ms": [round(s, 3) for s in samples],
            "p95_ms": round(sorted(samples)[math.ceil(len(samples) * .95) - 1], 3),
            "cpu_ms_per_call": round(cpu * 1000 / len(samples), 3), "body_bytes": size}


async def measure(client, args):
    from app.db import SessionLocal
    start, cpu = time.perf_counter(), time.process_time()
    await seed(client, args.rows)
    setup = {"wall_ms": round((time.perf_counter() - start) * 1000), "cpu_ms": round((time.process_time() - cpu) * 1000)}
    async with SessionLocal() as db:
        pages = await db.scalar(text("PRAGMA page_count"))
        free = await db.scalar(text("PRAGMA freelist_count"))
        setup["database_bytes"] = (pages - free) * await db.scalar(text("PRAGMA page_size"))
    result = {"setup": setup, "setup_peak_mib": peak_mib(), "rows": args.rows, "repeats": args.repeats, "legacy_client": args.legacy, "cases": {}}

    if args.imports_only:
        await measure_imports(client, args.rows, result)
        result["peak_process_mib"] = peak_mib()
        return result

    async def timed(name, call, validate):
        async def once():
            start = time.perf_counter()
            response = (await call()).raise_for_status()
            data = response.json()
            elapsed = (time.perf_counter() - start) * 1000
            validate(data)
            return elapsed, len(response.content)

        first, _ = await once()
        start = time.process_time()
        samples = [await once() for _ in range(args.repeats)]
        result["cases"][name] = summary([s[0] for s in samples], time.process_time() - start, samples[-1][1])
        result["cases"][name]["first_ms"] = round(first, 3)

    if args.category_only:
        def check_category(data):
            assert data["total"] == args.rows and data["minutes"] == 0
            assert len(data["recent"]) == 10
            assert all(item["title"].startswith("工作复盘 ") for item in data["recent"])
            assert data["avg_sleep"] is data["avg_diet_health"] is None

        # All seeded rows are inside this window in both versions.
        await timed("category", lambda: client.get("/api/stats/category/work?days=1460"), check_category)
        result["peak_process_mib"] = peak_mib()
        return result

    if args.full_results:
        def check_full(data):
            assert set(data) == {"results", "private_hits"} and not data["private_hits"]
            assert len(data["results"]) == args.rows
            for i, entry in enumerate(data["results"]):
                assert entry["id"] == i + 1 and entry["title"] == f"工作复盘 {i}"
                assert entry["content"] == "里程碑 " + "x" * 252
                assert entry["categories"] == ["work"] and entry["tags"] == ["进展"]
                assert "request_id" not in entry and "encrypted_blob" not in entry

        await timed("unpaged", lambda: client.post(
            "/api/entries/search", json={"q": "里程碑"}), check_full)
        result["peak_process_mib"] = peak_mib()
        return result

    pages = [("里程碑", 5, True), ("复盘", 5, True), ("里程碑", 30, False)]
    for term, limit, compact in ([] if args.common_only else pages):
        body = {"q": term}
        if not args.legacy:
            body.update(limit=limit, compact=compact)

        def check(data):
            rows = data["results"]
            assert len(rows) == (args.rows if args.legacy else limit)
            assert [(r["id"], r["title"]) for r in rows[:limit]] == [
                (i + 1, f"工作复盘 {i}") for i in range(limit)]
            assert not data["private_hits"]
            if not compact:
                assert all(r["content"] == "里程碑 " + "x" * 252 for r in rows[:limit])

        await timed(f'{"palette" if compact else "records"}_{len(term)}', lambda: client.post(
            "/api/entries/search", json=body), check)

    if not args.search_only:
        # Include sparse queries so a fast first page cannot hide a full scan.
        for name, word, ids in (("single_hit", f"工作复盘 {args.rows - 1}", [args.rows]),
                                ("absent_2", "空白", []), ("absent_3", "独角兽", [])):
            body = {"q": word}
            if not args.legacy:
                body.update(limit=30)

            def check_sparse(data):
                assert [row["id"] for row in data["results"]] == ids
                assert not data["private_hits"] and not data.get("next_after")

            await timed(name, lambda: client.post("/api/entries/search", json=body), check_sparse)

    if not (args.common_only or args.search_only):
        def check_palette(data):
            assert len(data["entries"]) == 5 and not data["failed"]

        def check_year(data):
            total = len(data["entries"]) if args.legacy else data["overview"]["entries"]
            assert total == sum(x["count"] for x in data["periods"] if x["current"])
            assert data["usable_entries"] == total

        if not args.legacy:
            await timed("quick_all_sections", lambda: client.post("/api/search/quick", json={"q": "里程碑"}), check_palette)
            await timed("goal_workspace", lambda: client.get("/api/goals/workspace"), lambda data: None)
        url = "/api/timeline?view=year" + ("" if args.legacy else "&limit=50")
        await timed("year_first_screen", lambda: client.get(url), check_year)

    if not args.search_only:
        for route in ("today", "today/focus", "goals", "board?dimension=goal", "growth", "stats/heatmap",
                      "stats/execution?days=90", "stats/long-term?unit=quarter", "actions/browse?q=Task",
                      "timeline?view=year", "goals/next-week", "goals/weekly-results"):
            def check_route(data):
                assert isinstance(data, (list, dict))
                if route == "goals":
                    assert len(data) == 100
                elif route.startswith("actions/"):
                    assert data["total"] == args.rows and len(data["items"]) == 30
                elif route.startswith("timeline"):
                    assert data["usable_entries"] == len(data["entries"])

            await timed(route, lambda: client.get("/api/" + route), check_route)
    result["peak_process_mib"] = peak_mib()
    return result


async def measure_imports(client, count, result):
    """Same multipart interface on both versions. No network and no live files."""
    from app.auth import create_token
    from app.config import DATA_DIR
    from app.db import SessionLocal
    from app.models import User

    async def fresh(username):
        async with SessionLocal() as db:
            uid = await db.scalar(insert(User).values(username=username, password_hash="disabled").returning(User.id))
            await db.commit()
        client.headers["Authorization"] = "Bearer " + create_token(uid)

    package = (await client.post("/api/stats/export")).raise_for_status().json()
    archive = DATA_DIR / "backups" / package["file"]
    result["package_bytes"] = archive.stat().st_size
    result["repeats"] = 1
    for name, mode in (("skip_existing", "skip"), ("copy_public", "skip"), ("restore_account", "restore")):
        if name != "skip_existing":
            await fresh(name)
        start, cpu = time.perf_counter(), time.process_time()
        with archive.open("rb") as stream:
            res = await client.post("/api/stats/import?conflict=" + mode, files={"file": ("account.db", stream)})
        data = res.raise_for_status().json()
        result["cases"][name] = {"wall_ms": round((time.perf_counter() - start) * 1000, 1),
                                 "cpu_ms": round((time.process_time() - cpu) * 1000, 1)}
        if mode == "restore":
            assert data["counts"]["entries"] == data["counts"]["actions"] == count
            assert data["counts"]["work_sessions"] == 2 * count
        else:
            assert data["skipped"] == (count if name == "skip_existing" else 0)
            assert data["imported"] + data["skipped"] == count
        assert len((await client.get("/api/entries?limit=1")).raise_for_status().json()) == 1


async def run(root, args):
    from app.config import DATA_DIR, CONFIG_DIR, settings
    from app.db import init_db, engine
    from app.main import app

    if (DATA_DIR.resolve() != root / "data" or CONFIG_DIR.resolve() != root / "config"
            or settings.database_url != f"sqlite+aiosqlite:///{root / 'data/lifeos.db'}"):
        raise RuntimeError("Expected an isolated project")
    try:
        await init_db()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            report = await measure(client, args)
            report["server"] = app.version
            report["python"] = sys.version.split()[0]
            report["sqlite"] = sqlite3.sqlite_version
            return report
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, default=10000)
    parser.add_argument("--repeats", type=int, default=10)
    parser.add_argument("--legacy", action="store_true")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--search-only", action="store_true")
    mode.add_argument("--category-only", action="store_true", help="Aggregate the entire 1460-day fixture")
    mode.add_argument("--full-results", action="store_true", help="Unpaged result with identical payload on both versions")
    mode.add_argument("--common-only", action="store_true", help="Only sparse searches and the 12 shared GET requests")
    mode.add_argument("--imports-only", action="store_true", help="One write per case into isolated accounts")
    args = parser.parse_args()
    if not 30 <= args.rows <= 100000 or not 1 <= args.repeats <= 200:
        parser.error("Use 30..100000 rows and 1..200 repeats")
    if any(key.upper().startswith("LIFEOS_") for key in os.environ) or "app" in sys.modules:
        raise RuntimeError("Run standalone without LIFEOS_* overrides")
    scratch = ROOT / ".tmp-run"
    scratch.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=scratch) as tmp:
        root = Path(tmp).resolve()
        server = root / "apps/server"
        shutil.copytree(ROOT / "apps/server/app", server / "app", ignore=shutil.ignore_patterns("__pycache__"))
        sys.path.insert(0, str(server))
        os.chdir(root)
        try:
            print(json.dumps(asyncio.run(run(root, args)), indent=2, ensure_ascii=False))
        finally:
            os.chdir(ROOT)
