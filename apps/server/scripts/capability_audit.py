"""Cross-feature checks with synthetic data. Run with the server venv, no live instance needed."""
import argparse
import asyncio
import datetime as dt
import json
import os
import shutil
import statistics
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
from sqlalchemy import insert

ROOT = Path(__file__).resolve().parents[3]


@contextmanager
def local_services():
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append(body)
            message = {"role": "assistant", "content": '{"summary":"local-model-ok","report":"period-ok"}'}
            reply = json.dumps({"object": "chat.completion", "model": "fixture", "id": "fixture",
                                "created": 1, "choices": [{"index": 0, "message": message,
                                                           "finish_reason": "stop"}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(reply)))
            self.end_headers()
            self.wfile.write(reply)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1", requests
        finally:
            server.shutdown()
            worker.join()


async def measure(client, uid):
    from app.db import SessionLocal
    from app.models import Action, Entry, Goal, WorkSession

    results = {}
    now = dt.datetime.now()
    async with SessionLocal() as db:
        await db.execute(insert(Goal), [{"user_id": uid, "title": f"Goal {i}"} for i in range(100)])
        await db.commit()

    for size, lower in [(100, 0), (10000, 100)]:
        async with SessionLocal() as db:
            for start in range(lower, size, 500):
                dates = [now - dt.timedelta(days=i % 1460) for i in range(start, min(size, start + 500))]
                await db.execute(insert(Entry), [
                    dict(user_id=uid, title="Journal", categories=["work"], primary_category="work",
                         created_at=day, content="x" * 256) for day in dates])
                # Each completion took 25 minutes, 10 of which were spent the day before.
                actions = await db.execute(insert(Action).returning(Action.id, Action.date), [
                    dict(user_id=uid, title=f"Task {start + i}", date=day.date(), status="done",
                         actual_minutes=25, done_at=day, growth_earned_on=day.date()) for i, day in enumerate(dates)])
                await db.execute(insert(WorkSession), [
                    dict(user_id=uid, action_id=aid, day=day - dt.timedelta(days=ago), minutes=value)
                    for aid, day in actions for ago, value in ((1, 10), (0, 15))])
            await db.commit()

        timings = {}
        for route in ["today", "entries", "goals", "board?dimension=goal", "growth",
                      "stats/heatmap", "stats/trend", "stats/execution?days=90", "stats/review-impact", "goals/next-week",
                      "today/focus", "goals/weekly-results", "stats/long-term?unit=quarter", "timeline?view=year",
                      "actions/browse?q=Task", "goals/weekly-results?weeks_ago=0"]:
            samples = []
            for _ in range(6):
                start = time.perf_counter()
                response = await client.get("/api/" + route)
                response.raise_for_status()
                samples.append((time.perf_counter() - start) * 1000)
            timings[route] = round(statistics.median(samples[1:]), 1)
        results[size] = timings
    return results


async def exercise(client):
    from app.api.knowledge import KNOWLEDGE_DIR
    from app.db import SessionLocal
    from app.main import run_daily_jobs
    from app.models import User
    from app.services import backup_auto

    async def call(method, path, **kw):
        response = await client.request(method, "/api/" + path, **kw)
        return response.raise_for_status().json()

    async def register(name):
        user = await call("POST", "auth/register", json={"username": name, "password": "test-only-123"})
        client.headers["Authorization"] = "Bearer " + user["token"]
        return user["user_id"]

    async def growth_state():
        rewards = await call("GET", "growth/rewards")
        badges = await call("GET", "growth/achievements")
        return {"available": rewards["available"], "rewards": len(rewards["rewards"]),
                "redeemed": sum(r["redeemed_count"] for r in rewards["rewards"]),
                "custom": sum(b["key"].startswith("custom-") for b in badges)}

    result = {}
    owner = await register("owner")
    day = dt.date.today()
    goal = await call("POST", "goals", json={"title": "Read", "deadline": day.isoformat()})
    parent = None
    for level in ("year", "month", "week"):
        task = await call("POST", "tasks", json={"granularity": level, "title": level,
                          "goal_id": goal["id"], "parent_task_id": parent})
        parent = task["id"]
    action = await call("POST", "actions", json={"task_id": parent, "title": "Read 10 pages"})
    await call("POST", f"actions/{action['id']}/complete")
    board = await call("GET", "board?dimension=goal")
    card = next(c for col in board["columns"].values() for c in col if c["id"] == goal["id"])
    result["progress"] = {"goals": (await call("GET", "goals"))[0]["progress"], "board": card["progress"]}

    gaps = []
    for year in (2024, 2025, 2026):
        for month in range(1, 13):
            anchor = dt.date(year, month, 1).isoformat()
            strip = (await call("GET", f"timeline?view=month&date={anchor}"))["periods"]
            actual = [p["key"] for p in strip]
            expected = []
            for offset in range(-6, 6):
                y, m = divmod(year * 12 + month - 1 + offset, 12)
                expected.append(f"{y}-{m + 1:02d}")
            if actual != expected:
                gaps.append({"anchor": anchor, "actual": actual, "expected": expected})
    result["month_strip"] = {"tested": 36, "failed": len(gaps), "example": gaps[:1]}

    reward = await call("POST", "growth/rewards", json={"title": "Book", "cost": 10})
    await call("POST", f"growth/rewards/{reward['id']}/redeem")
    await call("POST", "growth/achievements", json={"title": "Writing", "metric": "entries", "target": 1})
    await call("POST", "auth/pin/setup", json={"pin": "782641"})
    for label, other in [("visible-example", {}), ("denied-example", {"ai_allowed": False}),
                         ("social-example", {"categories": ["work", "social"]}),
                         ("private-example", {"is_private": True, "pin": "782641"})]:
        await call("POST", "entries", json={"categories": ["work"], "title": label, **other})

    report_body = {"period_type": "month", "period_key": day.strftime("%Y-%m")}
    report_path = "timeline/reports/month/" + report_body["period_key"]
    local = await call("POST", "timeline/reports/generate", json=report_body)
    result["offline_report"] = {"degraded": local["degraded"],
                                "stored_as_ai": (await call("GET", report_path))["ai_generated"]}
    with local_services() as (url, requests):
        await call("PUT", "llm/config", json={"api_key": "fixture", "base_url": url, "model": "fixture"})
        await call("PUT", "llm/auto-review", json={"enabled": True})
        now = dt.datetime.combine(day, dt.time(23, 0))
        await run_daily_jobs(now, catch_up=True)
        saved = await call("GET", "llm/daily-summary")
        await call("PUT", f"llm/daily-summary/{day}", json={"content_md": "manual"})
        await run_daily_jobs(now, catch_up=True)
        prompt = json.dumps(requests, ensure_ascii=False)
        result["scheduled_review"] = {
            "calls": len(requests), "ai_generated": saved["ai_generated"],
            "allowed_included": "visible-example" in prompt,
            "excluded_absent": all(label + "-example" not in prompt for label in ("denied", "social", "private")),
            "manual_preserved": (await call("GET", "llm/daily-summary"))["summary"] == "manual",
        }
        report = await call("POST", "timeline/reports/generate", json=report_body)
        report_input = requests[-1]["messages"][1]["content"]
        result["monthly_scope"] = {
            "eligible": len(report["facts"]["entries"]),
            "count_sent": next((line for line in report_input.splitlines() if line.startswith("记录数")), None),
            "excluded_absent": all(label + "-example" not in report_input for label in ("denied", "social", "private")),
        }
        await call("PUT", "llm/config", json={"thinking": "off"})
        count = len(requests)
        off = await call("POST", "llm/daily-summary", json={"force_refresh": True})
        result["thinking_off"] = {"ai_generated": off["ai_generated"], "new_calls": len(requests) - count}

    before = await growth_state()
    name = (await call("POST", "stats/export"))["file"]
    package = (await client.get("/api/stats/backups/" + name)).raise_for_status().content
    restored = await register("restored")
    await call("POST", "stats/import?conflict=restore", files={"file": (name, package, "application/octet-stream")})
    result["growth_restore"] = {"before": before, "after": await growth_state()}
    verified = await backup_auto.run_nightly(KNOWLEDGE_DIR, force=True)
    result["local_backup"] = {"files": len(verified["files"]), "verified": sum([
        (await backup_auto.verify_checkpoint(uid))["ok"] for uid in (owner, restored)
    ])}
    uid = await register("benchmark")
    async with SessionLocal() as db:
        db.add_all(User(username=f"fixture{i}", password_hash="disabled") for i in range(12))
        await db.commit()
    backup = await backup_auto.run_nightly(KNOWLEDGE_DIR, force=True)
    result["nightly"] = {"accounts": 15, "reported": len(backup["files"]), "errors": backup["errors"],
                         "present": sum((backup_auto.backups_dir() / f).exists() for f in backup["files"])}
    result["median_ms"] = await measure(client, uid)
    summary = await call("GET", "stats/execution?days=90")
    result["dated_effort"] = {"by_work_day": summary["effort_minutes"], "by_completion": summary["totals"]["minutes"],
                              "today": (await call("GET", "today"))["summary"]["actual_minutes"]}
    start = time.perf_counter()
    recovery = await call("POST", "stats/recovery-check")
    result["large_restore"] = {"ok": recovery["ok"], "counts": recovery.get("counts", {}),
                               "seconds": round(time.perf_counter() - start, 2)}
    return result


async def run(root):
    from app.config import DATA_DIR, CONFIG_DIR
    from app.db import init_db, engine
    from app.main import app

    if DATA_DIR.resolve() != root / "data" or CONFIG_DIR.resolve() != root / "config":
        raise RuntimeError("Expected a disposable project")
    try:
        await init_db()
        # No lifespan scheduler. Trigger exact times explicitly so runs are repeatable.
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            return await exercise(client)
    finally:
        await engine.dispose()


def browser_checks(root):
    from browser_e2e import isolated_server
    from playwright.sync_api import expect, sync_playwright

    with isolated_server(root) as base, sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome")
        try:
            context = browser.new_context()
            context.set_default_timeout(10000)
            page = context.new_page()
            page.goto(base)
            page.get_by_role("button", name="注册新用户").click()
            page.locator("[autocomplete=username]").fill("audit-browser")
            page.locator("[type=password]").fill("Audit-test123")
            page.get_by_role("button", name="注册并登录").click()
            page.get_by_label("待办名称").wait_for()
            page.get_by_role("link", name="记录", exact=True).click()
            form = page.get_by_placeholder("记录内容…")
            form.wait_for()
            second = context.new_page()
            second.goto(base + "/records")
            second_form = second.get_by_placeholder("记录内容…")
            second_form.wait_for()
            form.fill("draft-A")
            second_form.fill("draft-B")
            second.close()
            page.reload()
            form.wait_for()
            restored = form.input_value()

            form.fill("upload-retry")
            page.locator("input[type=file]").set_input_files({
                "name": "fixture.txt", "mimeType": "text/plain", "buffer": b"attachment",
            })
            page.route("**/api/entries/*/attachments",
                       lambda route: route.fulfill(status=503, json={"detail": "simulated failure"}), times=1)
            writes = []
            page.on("request", lambda req: writes.append(req.url) if req.method == "POST" and
                    req.url.startswith(base + "/api/entries") else None)
            page.get_by_role("button", name="保存", exact=True).click()
            page.get_by_text("simulated failure", exact=False).wait_for()
            expect(form).to_be_disabled()
            page.get_by_role("button", name="重试上传附件", exact=True).click()
            expect(form).to_have_value("")
            headers = {"Authorization": "Bearer " + page.evaluate("localStorage.getItem('lifeos_token')")}
            response = page.request.get(base + "/api/entries", headers=headers)
            assert response.ok
            matches = [row for row in response.json() if row["content"] == "upload-retry"]
            return {"first_window_restored": restored, "entries_after_retry": len(matches),
                    "body_writes": writes.count(base + "/api/entries"),
                    "upload_attempts": sum(url.endswith("/attachments") for url in writes),
                    "attachments_per_entry": [len(row["attachments"] or []) for row in matches]}
        finally:
            browser.close()


def check_results(data):
    """Named acceptance targets. Performance figures are observational only."""
    if "first_window_restored" in data:
        return {
            "window_draft": data["first_window_restored"] == "draft-A",
            "attachment_retry": (data["body_writes"] == 1 and data["upload_attempts"] == 2
                                 and data["entries_after_retry"] == 1 and data["attachments_per_entry"] == [1]),
        }
    review = data["scheduled_review"]
    scope = data["monthly_scope"]
    backup = data["nightly"]
    growth = data["growth_restore"]
    return {
        "progress": data["progress"]["goals"] == data["progress"]["board"] == 1,
        "month_strip": data["month_strip"]["failed"] == 0,
        "offline_report": data["offline_report"] == {"degraded": True, "stored_as_ai": False},
        "scheduled_review": review["calls"] == 1 and all(review.values()),
        "monthly_scope": scope["excluded_absent"] and scope["eligible"] == 1 and scope["count_sent"] == "记录数:1",
        "thinking_off": data["thinking_off"] == {"ai_generated": True, "new_calls": 1},
        "growth_restore": growth["before"] == growth["after"],
        "local_backup": data["local_backup"] == {"files": 2, "verified": 2},
        # Last 90 days contain 7 actions per day. Their first 10-minute segments
        # for the oldest completion date are just outside the measurement window.
        "dated_effort": data["dated_effort"] == {"by_work_day": (90 * 15 + 89 * 10) * 7,
                                                 "by_completion": 90 * 25 * 7, "today": 15 * 7},
        "large_restore": data["large_restore"]["ok"] and all(
            data["large_restore"]["counts"].get(table) == count
            for table, count in (("entries", 10000), ("actions", 10000), ("work_sessions", 20000))),
        "nightly": not backup["errors"] and backup["present"] == backup["reported"] == backup["accounts"],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", action="store_true", help="Run Chrome fault scenarios instead of API probes")
    parser.add_argument("--strict", action="store_true", help="Exit with status 1 if any acceptance target is missed")
    args = parser.parse_args()
    if any(key.upper().startswith("LIFEOS_") for key in os.environ) or "app" in sys.modules:
        raise RuntimeError("Run standalone without LIFEOS_* overrides")
    os.environ["no_proxy"] = os.environ["NO_PROXY"] = "127.0.0.1,localhost"
    scratch = ROOT / ".tmp-run"
    scratch.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=scratch) as temp:
        root = Path(temp).resolve()
        if args.browser:
            results = browser_checks(root)
        else:
            server = root / "apps/server"
            shutil.copytree(ROOT / "apps/server/app", server / "app", ignore=shutil.ignore_patterns("__pycache__"))
            sys.path.insert(0, str(server))
            results = asyncio.run(run(root))
    checks = check_results(results)
    print(json.dumps({"checks": checks, "observations": results}, indent=2, ensure_ascii=False))
    if args.strict and not all(checks.values()):
        sys.exit(1)
