"""Acceptance checks for the local account workflow."""
import datetime as dt
import asyncio
import sqlite3

import pytest
from asgi_lifespan import LifespanManager
from sqlalchemy import update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import db as database
from app.api import knowledge, stats
from app.config import settings
from app.main import app, run_daily_jobs
from app.models import Action, Entry, Goal, GoalAutoPlan, GoalSnapshot
from app.services import llm

from .acceptance import acceptance_client, get, post, register


async def test_projection_respects_consent_and_isolates_cache(acceptance_client, monkeypatch):
    client = acceptance_client
    alice = await register(client, "acceptance-alice")
    bob = await register(client, "acceptance-bob")
    await post(client, alice, "/api/goals", json={"title": "ALICE-LONG-TERM-GOAL"})
    await post(client, alice, "/api/entries", json={"categories": ["exercise"], "title": "Allowed", "ai_allowed": True})
    await post(client, alice, "/api/entries", json={"categories": ["exercise", "social"], "title": "Category blocked"})
    await post(client, alice, "/api/entries", json={"categories": ["exercise"], "title": "Entry blocked", "ai_allowed": False})
    old = await post(client, alice, "/api/entries", json={"categories": ["exercise"], "title": "Outside window"})
    async with database.SessionLocal() as db:
        await db.execute(update(Entry).where(Entry.id == old["id"]).values(created_at=dt.datetime.now() - dt.timedelta(days=100)))
        await db.commit()

    prompts = []
    async def fake_model(messages, force_json):
        prompts.append(messages[-1]["content"])
        return '{"confidence":"high","maintained":"scenario","improved":"scenario"}'
    monkeypatch.setattr(llm, "_call_glm", fake_model)
    monkeypatch.setattr(llm, "_API_KEY", "test-double-only")

    off = await post(client, alice, "/api/projections", json={"use_personal_data": False})
    assert off["health_baseline"] is None
    assert "ALICE-LONG-TERM-GOAL" not in prompts[-1] and "健康基线" not in prompts[-1]
    assert off["report"]["confidence"] == "low"
    await post(client, alice, "/api/projections", json={"use_personal_data": False})
    assert len(prompts) == 1
    await post(client, bob, "/api/projections", json={"use_personal_data": False})
    assert len(prompts) == 2
    await post(client, bob, "/api/projections", json={"use_personal_data": False, "role": "Engineer"})
    assert len(prompts) == 3
    permitted = await post(client, alice, "/api/projections", json={"use_personal_data": True})
    assert permitted["health_baseline"]["sample_size"] == 1
    assert permitted["cold_start"]
    assert "ALICE-LONG-TERM-GOAL" in prompts[-1]


async def test_backup_restores_linked_records_images_and_pin(acceptance_client):
    client = acceptance_client
    other = await register(client, "acceptance-other")
    await post(client, other, "/api/entries", json={"categories": ["study"], "title": "Other account"})
    owner = await register(client, "acceptance-owner")
    target = await register(client, "acceptance-restore")
    await post(client, owner, "/api/auth/pin/setup", json={"pin": "572684"})
    entry = await post(client, owner, "/api/entries", json={
        "categories": ["study"], "title": "Private backup", "content": "Self-owned secret",
        "is_private": True, "pin": "572684",
    })
    await post(client, owner, f"/api/entries/{entry['id']}/attachments",
               data={"pin": "572684"}, files={"file": ("sample.txt", b"private attachment")})
    await post(client, owner, "/api/entries", json={"categories": ["study"], "title": "Portable searchable text"})
    goal = await post(client, owner, "/api/goals", json={"title": "One concrete goal"})
    step = await post(client, owner, "/api/actions", json={"goal_id": goal["id"], "title": "First step", "minutes": 15})
    await post(client, owner, f"/api/actions/{step['id']}/complete")
    assert (await client.put(f"/api/actions/{step['id']}/actual", headers=owner, json={"minutes": 24})).is_success
    assert (await client.put("/api/growth", headers=owner, json={"template": "xianxia"})).is_success
    assert (await client.put("/api/growth", headers=target, json={"template": "default"})).is_success
    plan = await post(client, owner, "/api/goals", json={"title": "Goal with a task tree"})
    year = await post(client, owner, "/api/tasks", json={
        "goal_id": plan["id"], "granularity": "year", "title": "Root milestone",
    })
    month = await post(client, owner, "/api/tasks", json={
        "parent_task_id": year["id"], "granularity": "month", "title": "Child milestone",
    })
    await post(client, owner, "/api/actions", json={"task_id": month["id"], "title": "Linked to a task"})
    domain = await post(client, owner, "/api/knowledge/domains", json={"name": "Study materials"})
    folder = await post(client, owner, f"/api/knowledge/domains/{domain['id']}/folders", json={"name": "Notes"})
    image = await post(client, owner, "/api/knowledge/upload-image", files={"file": ("sample chart (2).png", b"image contents")})
    await post(client, owner, "/api/knowledge/notes",
               json={"folder_id": folder["id"], "title": "Portable note", "content_md": f"![chart]({image['url']})"})

    exported = await post(client, owner, "/api/stats/export")
    download = await client.get(f"/api/stats/backups/{exported['file']}", headers=owner)
    assert download.status_code == 200
    package = {"file": (exported["file"], download.content, "application/octet-stream")}
    preview = await post(client, target, "/api/stats/import/preview", files=package)
    assert preview["counts"]["entries"] == 2 and preview["counts"]["knowledge_notes"] == 1
    # A drill must not write restored IDs/files into any real account directory.
    from app.services import drill
    original = {p: p.read_bytes() for p in settings.files_dir.rglob("*") if p.is_file()}
    await asyncio.to_thread(drill.verify, stats.BACKUP_DIR / exported["file"], 2)
    assert original == {p: p.read_bytes() for p in settings.files_dir.rglob("*") if p.is_file()}

    restored = await post(client, target, "/api/stats/import?conflict=restore", files=package)
    assert restored["files"] == 2
    totals = (await get(client, target, "/api/stats/execution"))["totals"]
    assert totals["measured"] == 24 and totals["estimated"] == 15
    entries = await get(client, target, "/api/entries")
    assert len(entries) == 2
    found = (await client.post("/api/entries/search", headers=target, json={"q": "Portable"})).json()
    assert [entry["title"] for entry in found["results"]] == ["Portable searchable text"]
    private = next(item for item in entries if item["is_private"])
    assert private["id"] != entry["id"]
    unlocked = (await client.post(f"/api/entries/unlock/{private['id']}", headers=target,
                                  json={"pin": "572684"})).json()
    assert unlocked["content"] == "Self-owned secret"
    attachment = await client.post(f"/api/entries/{private['id']}/attachments/0",
                                   headers=target, json={"pin": "572684"})
    assert attachment.content == b"private attachment"
    notes = await get(client, target, "/api/knowledge/recent")
    note = await get(client, target, f"/api/knowledge/notes/{notes[0]['id']}")
    image_path = note["content_md"].split("(", 1)[1][:-1]
    assert image_path != image["url"]
    assert len(image_path.rsplit("/", 1)[1]) == 32 + len(".png")
    assert image_path.endswith(".png")
    assert (await client.get(image_path, headers=target)).content == b"image contents"
    goals = await get(client, target, "/api/goals")
    restored_goal = next(goal for goal in goals if goal["title"] == "One concrete goal")
    assert restored_goal["id"] != goal["id"] and restored_goal["progress"] == 1
    growth = await get(client, target, "/api/growth")
    assert growth["title"] == "炼气" and growth["points"] == 10
    tasks = {task["title"]: task for task in await get(client, target, "/api/tasks")}
    assert tasks["Child milestone"]["parent_task_id"] == tasks["Root milestone"]["id"]
    assert tasks["Child milestone"]["id"] != month["id"]
    repeated = await client.post("/api/stats/import?conflict=restore", headers=target, files=package)
    assert repeated.status_code == 400


async def _authorized_goal(client, owner):
    """Seed permission already in effect so today's job can run without sleeping overnight."""
    goal = await post(client, owner, "/api/goals", json={"title": "Standing permission"})
    async with database.SessionLocal() as db:
        row = await db.get(Goal, goal["id"])
        db.add(GoalAutoPlan(user_id=row.user_id, goal_id=row.id, starts_on=dt.date.today()))
        await db.commit()
    return goal["id"]


async def test_daily_catch_up_and_direct_action(acceptance_client, monkeypatch):
    client = acceptance_client
    owner = await register(client, "acceptance-daily")
    today = dt.date.today()
    goal = await post(client, owner, "/api/goals", json={"title": "Start exercising"})
    action = await post(client, owner, "/api/actions", json={"goal_id": goal["id"], "title": "Take a short walk"})
    assert action["date"] == today.isoformat()
    gid = await _authorized_goal(client, owner)
    await post(client, owner, "/api/tasks", json={"goal_id": gid, "granularity": "week", "title": "Weekly source task"})

    async def forbid_model(*args, **kwargs):
        pytest.fail("automatic planning and summaries must stay local")
    monkeypatch.setattr(llm, "_call_glm", forbid_model)
    now = dt.datetime.combine(today, dt.time(23, 0))
    ran = await run_daily_jobs(now, catch_up=True)
    assert ran["today_summary"] and ran["auto_plan"]
    assert not await run_daily_jobs(now, catch_up=True)
    data = await get(client, owner, "/api/today")
    assert data["summary"]["total"] == 2
    assert next(item for item in data["actions"] if item["id"] == action["id"])["goal_title"] == goal["title"]
    saved = await get(client, owner, "/api/llm/daily-summary")
    assert saved["exists"] and not saved["ai_generated"]


async def test_opt_in_review(acceptance_client, monkeypatch):
    client = acceptance_client
    owner = await register(client, "review-owner")
    today = dt.date.today()
    await post(client, owner, "/api/goals", json={"title": "Study", "deadline": today.isoformat()})
    response = await client.put("/api/llm/auto-review", headers=owner, json={"enabled": True})
    assert response.is_success
    calls = []

    async def generate(db, text, meta):
        calls.append(text)
        return "明天读一章", True

    monkeypatch.setattr(llm, "generate_daily_summary", generate)
    for _ in range(2):
        await run_daily_jobs(dt.datetime.combine(today, dt.time(23)), catch_up=True)
    saved = await get(client, owner, "/api/llm/daily-summary")
    assert saved["auto_ai_review"] and saved["ai_generated"]
    assert len(calls) == 1 and "落后 100 个百分点" in calls[0]
    assert "Study" in saved["summary"] and "明天读一章" in saved["summary"]


async def test_concurrent_manual_plan_deduplicates(acceptance_client):
    client = acceptance_client
    owner = await register(client, "acceptance-concurrent")
    await post(client, owner, "/api/tasks", json={"granularity": "week", "title": "One source task"})
    results = await asyncio.gather(
        post(client, owner, "/api/today/auto-plan"),
        post(client, owner, "/api/today/auto-plan"),
    )
    assert sum(len(result["created"]) for result in results) == 1


async def test_startup_migrates_legacy_actions(tmp_path, monkeypatch):
    path = tmp_path / "legacy.db"
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT NOT NULL)")
        connection.execute("INSERT INTO users VALUES (1, 'existing')")
        connection.execute("CREATE TABLE actions (id INTEGER PRIMARY KEY, title TEXT NOT NULL)")
        connection.execute("INSERT INTO actions VALUES (1, 'legacy data')")
    connection.close()
    engine = create_async_engine(f"sqlite+aiosqlite:///{path}")
    monkeypatch.setattr(database, "engine", engine)
    try:
        await database.init_db()
        await database.init_db()
        with sqlite3.connect(path) as connection:
            assert connection.execute("SELECT username, auto_ai_review FROM users").fetchone() == ("existing", 0)
            assert connection.execute("SELECT title, goal_id, growth_earned_on FROM actions").fetchone() == (
                "legacy data", None, None,
            )
        connection.close()
    finally:
        await engine.dispose()


async def test_growth_templates_preserve_rank_and_allow_blank_titles(acceptance_client):
    client = acceptance_client
    owner = await register(client, "growth-owner")
    other = await register(client, "growth-other")
    starting = await get(client, owner, "/api/growth")
    assert not starting["configured"] and starting["title"] == "等级 1"
    assert [preset["id"] for preset in starting["presets"]] == ["default", "xianxia", "fantasy", "wealth", "career"]

    action_ids = []
    for number in range(10):
        action = await post(client, owner, "/api/actions", json={"title": f"Growth step {number}"})
        await post(client, owner, f"/api/actions/{action['id']}/complete")
        action_ids.append(action["id"])
    async with database.SessionLocal() as db:
        for offset, action_id in enumerate(action_ids):
            await db.execute(update(Action).where(Action.id == action_id)
                             .values(growth_earned_on=dt.date.today() - dt.timedelta(days=offset)))
        await db.commit()

    async def choose(template, **fields):
        response = await client.put("/api/growth", headers=owner, json={"template": template, **fields})
        assert response.is_success, response.text
        result = response.json()
        assert result["configured"] and result["level"] == 2 and result["points"] == 100
        return result

    assert (await choose("xianxia"))["title"] == "筑基"
    assert (await choose("fantasy"))["title"] == "初级魔法师"
    assert (await choose("custom", custom_name="阅读旅程", custom_titles=["入门", " 阅读者 "]))["title"] == "阅读者"
    assert (await choose("default"))["custom_titles"] == ["入门", "阅读者"]
    assert (await choose("custom", custom_titles=["首级", "  "]))["title"] == "等级 2"
    assert (await get(client, other, "/api/growth"))["points"] == 0


async def test_growth_daily_cap_reopen_retry_and_delete(acceptance_client):
    client = acceptance_client
    owner = await register(client, "growth-cap")
    ids = []
    for number in range(4):
        action = await post(client, owner, "/api/actions", json={"title": f"Daily step {number}"})
        result = await post(client, owner, f"/api/actions/{action['id']}/complete")
        repeated = await post(client, owner, f"/api/actions/{action['id']}/complete")
        assert result["done_at"] == repeated["done_at"]
        ids.append(action["id"])
    assert (await get(client, owner, "/api/growth"))["today_points"] == 30
    for action_id in ids[:2]:
        await post(client, owner, f"/api/actions/{action_id}/reopen")
    assert (await get(client, owner, "/api/growth"))["points"] == 20
    await post(client, owner, f"/api/actions/{ids[0]}/complete")
    assert (await get(client, owner, "/api/growth"))["points"] == 30
    assert (await client.delete(f"/api/actions/{ids[0]}", headers=owner)).is_success
    assert (await get(client, owner, "/api/growth"))["points"] == 20


async def test_shutdown_leaves_no_scheduler_task_behind(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/shutdown.sqlite3")
    monkeypatch.setattr(database, "engine", engine)
    monkeypatch.setattr(database, "SessionLocal", async_sessionmaker(engine, expire_on_commit=False))
    async with LifespanManager(app):
        await asyncio.sleep(0)  # let the scheduler start its first tick
    # the scheduler has let go of its session: nothing is left to fight the pool shutdown
    assert [task for task in asyncio.all_tasks() if not task.done() and task is not asyncio.current_task()] == []
    await engine.dispose()


async def test_pin_only_travels_in_request_bodies(acceptance_client):
    client = acceptance_client
    owner = await register(client, "pin-body")
    await post(client, owner, "/api/auth/pin/setup", json={"pin": "246810"})
    entry = await post(client, owner, "/api/entries", json={
        "categories": ["social"], "title": "Private by body", "content": "secret-by-body",
        "is_private": True, "pin": "246810",
    })
    await post(client, owner, f"/api/entries/{entry['id']}/attachments",
               data={"pin": "246810"}, files={"file": ("notes.txt", b"attachment-by-body")})
    # no route takes the PIN from a query string any more (access logs record those):
    # there is no API route on this path — unknown /api GETs answer 404 JSON
    locked = f"/api/entries/{entry['id']}"
    assert (await client.get(f"{locked}/unlock?pin=246810", headers=owner)).status_code == 404
    assert (await client.get("/api/entries/search?q=x&pin=246810", headers=owner)).status_code in (404, 405)
    # a private attachment is refused without the PIN and served with it
    assert (await client.get(f"{locked}/attachments/0", headers=owner)).status_code == 403
    attachment = await client.post(f"{locked}/attachments/0", headers=owner, json={"pin": "246810"})
    assert attachment.status_code == 200 and attachment.content == b"attachment-by-body"
    assert "notes.txt" in attachment.headers["content-disposition"]  # original name, no uuid prefix
    assert (await client.post(f"{locked}/attachments/0", headers=owner, json={"pin": "000000"})).status_code == 401
    unlocked = await client.post(f"/api/entries/unlock/{entry['id']}", headers=owner, json={"pin": "246810"})
    assert unlocked.json()["content"] == "secret-by-body"
    with_pin = await client.post("/api/entries/search", headers=owner, json={"q": "secret-by-body", "pin": "246810"})
    assert len(with_pin.json()["private_hits"]) == 1
    without_pin = await client.post("/api/entries/search", headers=owner, json={"q": "secret-by-body"})
    assert without_pin.json()["private_hits"] == []


async def test_today_explains_and_undoes_automatic_planning(acceptance_client, monkeypatch):
    client = acceptance_client
    owner = await register(client, "plan-undo")
    gid = await _authorized_goal(client, owner)
    await post(client, owner, "/api/tasks", json={"goal_id": gid, "granularity": "week", "title": "Weekly source"})
    await post(client, owner, "/api/tasks", json={"goal_id": gid, "granularity": "month", "title": "Monthly source"})
    own = await post(client, owner, "/api/actions", json={"title": "Chosen by the user"})

    async def forbid_model(*args, **kwargs):
        pytest.fail("automatic planning must stay local")
    monkeypatch.setattr(llm, "_call_glm", forbid_model)
    assert (await get(client, owner, "/api/today"))["summary"]["total"] == 1
    tick = dt.datetime.combine(dt.date.today(), dt.time(2))
    await run_daily_jobs(tick)
    first = await get(client, owner, "/api/today")
    added = [item["id"] for item in first["actions"] if item["id"] != own["id"]]
    assert first["undoable_plan_ids"] == added and len(added) == 1
    second = await get(client, owner, "/api/today")
    assert second["auto_plan"] is None and len(second["actions"]) == 2

    undone = await post(client, owner, "/api/today/auto-plan/undo", json={"action_ids": added})
    assert undone["removed"] == 1
    assert not await run_daily_jobs(tick)
    after = await get(client, owner, "/api/today")
    assert [item["id"] for item in after["actions"]] == [own["id"]]  # the user's own action stays
    assert after["auto_plan"] is None  # undoing does not make the planner run again


async def test_goal_deadline_is_a_date_and_finished_goals_stay_on_the_board(acceptance_client):
    client = acceptance_client
    owner = await register(client, "goal-dates")
    goal = await post(client, owner, "/api/goals", json={"title": "Readable deadline", "deadline": "2027-06-30"})
    first = await post(client, owner, "/api/actions", json={"goal_id": goal["id"], "title": "Step one"})
    second = await post(client, owner, "/api/actions", json={"goal_id": goal["id"], "title": "Step two"})
    await post(client, owner, f"/api/actions/{first['id']}/complete")
    listed = (await get(client, owner, "/api/goals"))[0]
    assert listed["deadline"] == "2027-06-30"  # never "2027-06-30T00:00:00"
    assert (listed["direct_done"], listed["direct_total"]) == (1, 2)
    board = (await client.get("/api/board?dimension=goal", headers=owner)).json()
    assert board["columns"]["doing"][0]["due_date"] == "2027-06-30"

    response = await client.put(f"/api/goals/{goal['id']}", headers=owner, json={"status": "done"})
    assert response.is_success
    assert (await get(client, owner, "/api/goals"))[0]["status"] == "done"
    board = (await client.get("/api/board?dimension=goal", headers=owner)).json()
    assert [card["id"] for card in board["columns"]["done"]] == [goal["id"]]
    assert board["columns"]["doing"] == []
    await client.put(f"/api/goals/{goal['id']}", headers=owner, json={"status": "active"})
    board = (await client.get("/api/board?dimension=goal", headers=owner)).json()
    assert [card["id"] for card in board["columns"]["doing"]] == [goal["id"]]


async def test_growth_streak_counts_consecutive_days(acceptance_client):
    client = acceptance_client
    owner = await register(client, "streak-owner")
    today = dt.date.today()
    ids = []
    for number in range(5):
        action = await post(client, owner, "/api/actions", json={"title": f"Streak step {number}"})
        await post(client, owner, f"/api/actions/{action['id']}/complete")
        ids.append(action["id"])
    earned_days_ago = [0, 1, 2, 4, 6]  # today, yesterday, 2 days ago, then a gap at 3 days ago

    async def backdate(action_id, days_ago):
        async with database.SessionLocal() as db:
            await db.execute(update(Action).where(Action.id == action_id)
                             .values(growth_earned_on=today - dt.timedelta(days=days_ago)))
            await db.commit()

    for action_id, offset in zip(ids, earned_days_ago):
        await backdate(action_id, offset)
    assert (await get(client, owner, "/api/growth"))["streak_days"] == 3
    await backdate(ids[0], 10)  # nothing today yet: yesterday still keeps the streak alive
    assert (await get(client, owner, "/api/growth"))["streak_days"] == 2
    await client.post(f"/api/actions/{ids[1]}/reopen", headers=owner)
    assert (await get(client, owner, "/api/growth"))["streak_days"] == 0


async def test_timeline_labels_are_readable(acceptance_client):
    client = acceptance_client
    owner = await register(client, "readable-timeline")
    saturday = dt.date(2026, 12, 12)
    day = await get(client, owner, f"/api/timeline?view=day&date={saturday.isoformat()}")
    assert day["period_label"] == "12 月 12 日 周六"
    assert next(p for p in day["periods"] if p["current"])["label"] == "12/12 周六"
    assert all(len(p["label"]) <= 12 for p in day["periods"])  # no English weekday names
    week = await get(client, owner, f"/api/timeline?view=week&date={saturday.isoformat()}")
    assert week["period_label"] == "12/7 – 12/13"
    assert next(p for p in week["periods"] if p["current"])["label"] == "12/7 当周"
    month = await get(client, owner, f"/api/timeline?view=month&date={saturday.isoformat()}")
    assert month["period_label"] == "2026 年 12 月"
    year = await get(client, owner, f"/api/timeline?view=year&date={saturday.isoformat()}")
    assert year["period_label"] == "2026 年"


async def test_local_summary_and_report_read_like_markdown(acceptance_client, monkeypatch):
    client = acceptance_client
    owner = await register(client, "local-digest")
    today = dt.date.today()
    await post(client, owner, "/api/entries", json={"categories": ["work"], "title": "季度复盘"})
    await post(client, owner, "/api/entries", json={"categories": ["diet"], "content": "午餐吃了沙拉"})
    done = await post(client, owner, "/api/actions", json={"title": "整理笔记", "date": today.isoformat()})
    await post(client, owner, "/api/actions", json={"title": "还没做的一步", "date": today.isoformat()})
    await post(client, owner, f"/api/actions/{done['id']}/complete")

    async def no_model(*args, **kwargs):
        raise llm.LLMUnavailable("no model configured")
    monkeypatch.setattr(llm, "_call_glm", no_model)  # manual generation tries the model first

    summary = await post(client, owner, "/api/llm/daily-summary", json={"force_refresh": True})
    assert summary["ai_generated"] is False
    assert "完成 1 项待办，留下 2 条记录" in summary["summary"]
    assert "- 整理笔记" in summary["summary"] and "还有 1 项待办未完成" in summary["summary"]
    assert "工作：季度复盘" in summary["summary"] and "饮食：午餐吃了沙拉" in summary["summary"]
    assert "[" not in summary["summary"]  # no prompt markup or raw category codes

    await client.put(f"/api/actions/{done['id']}/actual", headers=owner, json={"minutes": 42})
    iso = today.isocalendar()
    report = await post(client, owner, "/api/timeline/reports/generate",
                        json={"period_type": "week", "period_key": f"{iso[0]}-W{iso[1]:02d}"})
    assert report["degraded"] is True
    assert "工作：1 条" in report["content_md"] and "完成 1 项待办" in report["content_md"]
    assert "1 项已记录实际用时，合计 42 分钟" in report["content_md"]
    assert "[" not in report["content_md"]


async def test_review_decisions_history_and_migration(acceptance_client, monkeypatch):
    client = acceptance_client
    owner = await register(client, "v15-review")
    other = await register(client, "v15-target")
    day = dt.date.today().isoformat()
    goal = await post(client, owner, "/api/goals", json={
        "title": "Walk", "tracking": "numeric", "target": 100, "unit": "km", "deadline": day,
    })
    url = f"/api/goals/{goal['id']}"
    assert (await client.put(url, headers=owner, json={"current_value": 40})).is_success
    review = await post(client, owner, url + "/review")
    assert review["goal"]["gap"] == -60 and review["history"][0]["actual"] == 40
    assert (await client.post(url + "/review", headers=other)).status_code == 404

    async def model(func, system, payload, options, db):
        assert func == "goal_next_step" and "Walk" in payload
        return {"action": "Walk 1 km"}

    monkeypatch.setattr(llm, "generate_json", model)
    ai = await post(client, owner, url + "/review?ai=true")
    assert ai["source"] == "ai" and ai["suggestion"] == "Walk 1 km"
    request = {"day": day, "decision": "accepted", "title": "Walk 2 km"}
    results = await asyncio.gather(*(client.post(url + "/review/decision", headers=owner, json=request)
                                     for _ in range(2)))
    assert sorted(response.status_code for response in results) == [200, 409]
    actions = await get(client, owner, "/api/actions")
    assert len(actions) == 1 and actions[0]["title"] == "Walk 2 km"
    await post(client, owner, f"/api/actions/{actions[0]['id']}/complete")
    reviewed = await post(client, owner, url + "/review")
    assert reviewed["history"][0]["action_status"] == "done"
    assert reviewed["action_id"] == actions[0]["id"]
    assert reviewed["goal"]["progress"] == 0.4
    backup = await post(client, owner, "/api/stats/export")
    package = (await client.get("/api/stats/backups/" + backup["file"], headers=owner)).content
    restored = await post(client, other, "/api/stats/import?conflict=restore",
                          files={"file": ("v15.db", package, "application/octet-stream")})
    assert restored["counts"]["goal_snapshots"] == 1
    copy = (await get(client, other, "/api/goals"))[0]
    migrated = await post(client, other, f"/api/goals/{copy['id']}/review")
    assert migrated["history"] == reviewed["history"]
    assert migrated["action_id"] == (await get(client, other, "/api/actions"))[0]["id"]
    assert migrated["action_id"] != reviewed["action_id"]
    assert (await client.delete(f"/api/actions/{migrated['action_id']}", headers=other)).is_success
    assert (await post(client, other, f"/api/goals/{copy['id']}/review"))["action_id"] is None


async def test_habit_counts_days_and_reopen(acceptance_client):
    client = acceptance_client
    owner = await register(client, "v15-habit")
    invalid = await client.post("/api/goals", headers=owner, json={"title": "Bad", "tracking": "habit", "target": 8})
    assert invalid.status_code == 422
    goal = await post(client, owner, "/api/goals", json={"title": "Read", "tracking": "habit", "target": 4})
    for title in ["Morning", "Evening"]:
        action = await post(client, owner, "/api/actions", json={"goal_id": goal["id"], "title": title})
        await post(client, owner, f"/api/actions/{action['id']}/complete")
    item = (await get(client, owner, "/api/goals"))[0]
    assert item["current_value"] == 1 and item["progress"] == 0.25
    for action in await get(client, owner, "/api/actions"):
        await post(client, owner, f"/api/actions/{action['id']}/reopen")
    assert (await get(client, owner, "/api/goals"))[0]["progress"] == 0
    url = f"/api/goals/{goal['id']}/review"
    result = await post(client, owner, url)
    await post(client, owner, url + "/decision", json={"day": result["day"], "decision": "ignored"})
    assert (await post(client, owner, url))["decision"] == "ignored"
    assert len(await get(client, owner, "/api/actions")) == 2


async def test_entry_and_upload_retries(acceptance_client):
    client = acceptance_client
    owner = await register(client, "v15-retry")
    body = {"title": "retry", "categories": ["study"], "request_id": "f" * 32}
    original = await post(client, owner, "/api/entries", json=body)
    assert (await post(client, owner, "/api/entries", json=body))["id"] == original["id"]
    for _ in range(2):
        await post(client, owner, f"/api/entries/{original['id']}/attachments",
                   files={"file": ("retry.txt", b"only once")}, data={"upload_id": "b" * 32})
    rows = await get(client, owner, "/api/entries")
    assert len(rows) == 1 and len(rows[0]["attachments"]) == 1


@pytest.mark.parametrize("private", [False, True])
async def test_attachment_retry_needs_same_name_and_bytes(acceptance_client, private, monkeypatch):
    from app.services import storage

    client = acceptance_client
    owner = await register(client, "file-compare")
    fields = {"upload_id": "e" * 32}
    if private:
        fields["pin"] = "538124"
        await post(client, owner, "/api/auth/pin/setup", json={"pin": fields["pin"]})
    entry = await post(client, owner, "/api/entries", json={
        "categories": ["work"], "title": "receipt", "is_private": private,
        "pin": fields.get("pin"), "ai_allowed": False,
    })
    url = f"/api/entries/{entry['id']}/attachments"
    fields["expected_updated_at"] = entry["updated_at"]
    data = b"a" * (512 * 1024) + b"x"
    original = await post(client, owner, url, data=fields, files={"file": ("memo.txt", data)})

    def block_second_staging(*args, **kwargs):
        pytest.fail("a known upload must not create a second temporary file")

    monkeypatch.setattr(storage, "staged_upload", block_second_staging)
    for filename, replacement in [("memo.txt", data[:-1] + b"y"), ("other.txt", data), ("memo.txt", data[:-1])]:
        failed = await client.post(url, headers=owner, data=fields, files={"file": (filename, replacement)})
        assert failed.status_code == 409 and "附件" in failed.json()["detail"]
    retry = await post(client, owner, url, data=fields, files={"file": ("memo.txt", data)})
    assert retry["path"] == original["path"]
    assert (await get(client, owner, "/api/entries"))[0]["attachments"] == [original["path"]]
    if private:
        assert (await client.post(url, headers=owner, data={**fields, "pin": "123456"},
                                  files={"file": ("memo.txt", data)})).status_code == 401
        response = await client.post(url + "/0", headers=owner, json={"pin": fields["pin"]})
    else:
        response = await client.get(url + "/0", headers=owner)
    assert response.status_code == 200 and response.content == data
    assert not list(settings.files_dir.rglob(".upload-*.partial"))


async def test_attachment_concurrent_writes_keep_one_original(acceptance_client):
    client = acceptance_client
    owner = await register(client, "file-race")
    entry = await post(client, owner, "/api/entries", json={"categories": ["work"]})
    url = f"/api/entries/{entry['id']}/attachments"
    contents = [b"version one", b"version two"]
    responses = await asyncio.gather(*(client.post(url, headers=owner, data={"upload_id": "a" * 32},
                                                  files={"file": ("memo.txt", data)}) for data in contents))
    assert sorted(r.status_code for r in responses) == [200, 409]
    winner = next(body for body, r in zip(contents, responses) if r.is_success)
    assert (await client.get(url + "/0", headers=owner)).content == winner
    assert len((await get(client, owner, "/api/entries"))[0]["attachments"]) == 1
    assert not list(settings.files_dir.rglob(".upload-*.partial"))


async def test_rotation_retains_each_account(tmp_path, monkeypatch):
    from app.services import backup_auto

    monkeypatch.setattr(backup_auto, "backups_dir", lambda: tmp_path)
    for uid in range(1, 16):
        for day in range(1, 16):
            (tmp_path / f"auto-user{uid}-202604{day:02d}.db").touch()
    assert len(backup_auto.rotate()) == 15
    for uid in range(1, 16):
        assert len(list(tmp_path.glob(f"auto-user{uid}-*.db"))) == 14
        assert (tmp_path / f"auto-user{uid}-20260415.db").exists()


async def test_weekly_compare_and_preserve_edited_summary(acceptance_client):
    from app.models import Goal, GoalSnapshot
    from sqlalchemy import select

    client = acceptance_client
    owner = await register(client, "v15-history")
    day = dt.date.today()
    goal = await post(client, owner, "/api/goals", json={
        "title": "History", "tracking": "numeric", "target": 100, "deadline": day.isoformat(),
    })
    url = f"/api/goals/{goal['id']}"
    await post(client, owner, url + "/review")
    async with database.SessionLocal() as db:
        row = await db.scalar(select(GoalSnapshot).where(GoalSnapshot.goal_id == goal["id"]))
        start = day - dt.timedelta(days=14)
        await db.execute(update(Goal).where(Goal.id == goal["id"]).values(created_at=dt.datetime.combine(start, dt.time())))
        for n in range(1, 8):
            db.add(GoalSnapshot(user_id=row.user_id, goal_id=goal["id"], day=day-dt.timedelta(days=n),
                                plan={**row.plan, "start_date": start.isoformat()}, actual=0, expected=50))
        await db.commit()
    before = await post(client, owner, url + "/review")
    assert before["stagnant"] and len(before["history"]) == 8
    assert (await client.put(f"/api/llm/daily-summary/{day}", headers=owner, json={"content_md": "keep me"})).is_success
    later = (day + dt.timedelta(days=14)).isoformat()
    assert (await client.put(url, headers=owner, json={"current_value": 70, "deadline": later})).is_success
    await run_daily_jobs(dt.datetime.combine(day, dt.time(23)), catch_up=True)
    assert (await get(client, owner, "/api/llm/daily-summary"))["summary"] == "keep me"
    weekly = (await get(client, owner, "/api/goals/review-week"))[str(goal["id"])]
    assert weekly["baseline"] == 0 and weekly["observations"] == [0] * 7
    async with database.SessionLocal() as db:
        row = await db.scalar(select(GoalSnapshot).where(GoalSnapshot.day == day))
        assert row.scheduled and row.actual == 70 and row.expected == 50
    after = await post(client, owner, url + "/review")
    assert not after["stagnant"] and after["history"][:-1] == before["history"][:-1]
    assert after["history"][-1]["deadline"] == later
    previous = await post(client, owner, "/api/llm/daily-summary", json={
        "date": (day - dt.timedelta(days=1)).isoformat(), "force_refresh": True,
    })
    assert "落后 50 个百分点" in previous["summary"]


async def test_v1_archive_missing_data_warning(acceptance_client, tmp_path):
    client = acceptance_client
    owner = await register(client, "archive-original")
    other = await register(client, "archive-target")
    await post(client, owner, "/api/goals", json={"title": "Before v1.5"})
    name = (await post(client, owner, "/api/stats/export"))["file"]
    archive = tmp_path / "old.db"
    archive.write_bytes((await client.get("/api/stats/backups/" + name, headers=owner)).content)
    conn = sqlite3.connect(archive)
    try:
        conn.executescript("""
            UPDATE backup_version SET version=1;
            DROP TABLE goal_snapshots;
            DROP TABLE reward_redemptions;
            DROP TABLE rewards;
            DROP TABLE custom_achievements;
            ALTER TABLE goals DROP COLUMN tracking;
            ALTER TABLE goals DROP COLUMN target;
            ALTER TABLE goals DROP COLUMN current_value;
            ALTER TABLE goals DROP COLUMN unit;
        """)
    finally:
        conn.close()
    files = {"file": ("old.db", archive.read_bytes(), "application/octet-stream")}
    preview = await post(client, other, "/api/stats/import/preview", files=files)
    assert preview["version"] == 1 and len(preview["missing"]) == 4
    await post(client, other, "/api/stats/import?conflict=restore", files=files)
    restored = (await get(client, other, "/api/goals"))[0]
    assert restored["tracking"] == "plan" and restored["title"] == "Before v1.5"


async def test_planner_only_selects_actionable_leaves(acceptance_client):
    client = acceptance_client
    owner = await register(client, "plan-eligibility")
    today = dt.date.today()
    for status in ("active", "paused", "done", "abandoned"):
        goal = await post(client, owner, "/api/goals", json={"title": status})
        root = await post(client, owner, "/api/tasks", json={
            "title": "root", "goal_id": goal["id"], "granularity": "year"})
        leaf = await post(client, owner, "/api/tasks", json={
            "title": status, "parent_task_id": root["id"], "granularity": "week"})
        if status != "active":
            assert (await client.put(f"/api/goals/{goal['id']}", headers=owner, json={"status": status})).is_success
        else:
            expected = leaf["id"]
            completed = await post(client, owner, "/api/tasks", json={
                "title": "Already finished", "parent_task_id": root["id"], "granularity": "week"})
            action = await post(client, owner, "/api/actions", json={
                "title": "Finished", "task_id": completed["id"], "date": (today - dt.timedelta(days=1)).isoformat()})
            await post(client, owner, f"/api/actions/{action['id']}/complete")
    result = await post(client, owner, "/api/today/auto-plan")
    assert [a["task_id"] for a in result["created"]] == [expected]
    view = await get(client, owner, "/api/today")
    generated = next(a for a in view["actions"] if a["task_id"] == expected)
    assert generated["goal_title"] == "active" and generated["id"] not in view["undoable_plan_ids"]


async def test_planner_undo_preserves_user_work(acceptance_client):
    client = acceptance_client
    owner = await register(client, "plan-origins")
    chosen = await post(client, owner, "/api/actions", json={"title": "My choice"})
    # Both actions from a legacy multi-item batch remain undoable on upgrade.
    for title in ("First", "Second"):
        action = await post(client, owner, "/api/actions", json={"title": title})
        async with database.engine.begin() as conn:
            await conn.execute(update(Action).where(Action.id == action["id"])
                               .values(auto_planned_on=dt.date.today(), session_only=True))
    planned = [a for a in (await get(client, owner, "/api/today"))["actions"] if a["id"] != chosen["id"]]
    assert len(planned) == 2
    assert set((await get(client, owner, "/api/today"))["undoable_plan_ids"]) == {a["id"] for a in planned}
    edited = planned[0]["id"]
    assert (await client.put(f"/api/actions/{edited}", headers=owner, json={"title": "Personal version"})).is_success
    assert (await get(client, owner, "/api/today"))["undoable_plan_ids"] == [planned[1]["id"]]
    result = await post(client, owner, "/api/today/auto-plan/undo", json={
        "action_ids": [chosen["id"], edited, planned[1]["id"]]})
    assert result["removed"] == 1
    assert {a["id"] for a in await get(client, owner, "/api/actions")} == {edited, chosen["id"]}


async def test_backup_retries_only_incomplete_accounts(acceptance_client, monkeypatch):
    from app.services import backup_auto

    await register(acceptance_client, "backup-one")
    await register(acceptance_client, "backup-two")
    original = backup_auto.backup_user
    attempts = []

    async def intermittent(user_id, username, knowledge_dir):
        attempts.append(username)
        if username == "backup-two" and attempts.count(username) == 1:
            raise OSError("temporary test failure")
        return await original(user_id, username, knowledge_dir)

    monkeypatch.setattr(backup_auto, "backup_user", intermittent)
    first = await backup_auto.run_nightly(knowledge.KNOWLEDGE_DIR, force=True)
    assert len(first["errors"]) == 1
    second = await backup_auto.run_nightly(knowledge.KNOWLEDGE_DIR)
    assert len(second.get("files", [])) == 1
    assert attempts.count("backup-two") == 2 and attempts.count("backup-one") == 1
    assert (await backup_auto.run_nightly(knowledge.KNOWLEDGE_DIR))["skipped"]
    # Missing local files are repaired even if the database checkpoint exists.
    (backup_auto.backups_dir() / first["files"][0]).unlink()
    results = await asyncio.gather(*(backup_auto.run_nightly(knowledge.KNOWLEDGE_DIR) for _ in range(2)))
    assert sum(len(r.get("files", [])) for r in results) == 1
    assert attempts.count("backup-one") == 2


def test_services_do_not_depend_on_http_routers():
    import ast
    from pathlib import Path

    for path in (Path(__file__).parents[1] / "services").rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                imports = [node.module] if node.module else [item.name for item in node.names]
            elif isinstance(node, ast.Import):
                imports = [item.name for item in node.names]
            else:
                continue
            for name in imports:
                assert name.removeprefix("app.").split(".")[0] not in {"api", "main"}, (path, name)


async def test_idle_catch_up_queries_do_not_scale_per_account(acceptance_client):
    from sqlalchemy import event

    client = acceptance_client
    owner = await register(client, "has-activity")
    gid = await _authorized_goal(client, owner)
    await post(client, owner, "/api/tasks", json={"goal_id": gid, "title": "A task", "granularity": "week"})
    for n in range(4):
        await register(client, f"idle-{n}")
    now = dt.datetime.combine(dt.date.today(), dt.time(23, 5))
    first = await run_daily_jobs(now, catch_up=True)
    assert len(first["auto_plan"]) == len(first["today_summary"]) == 1
    statements = []
    def observe(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    engine = database.engine.sync_engine
    event.listen(engine, "before_cursor_execute", observe)
    try:
        assert await run_daily_jobs(now, catch_up=True) == {}
    finally:
        event.remove(engine, "before_cursor_execute", observe)
    # One account selection per job, no per-user transactions or full task trees.
    assert len(statements) == 4


async def test_backup_drill_detects_damage_and_keeps_last_success(acceptance_client, monkeypatch):
    from app.services import backup_auto, backup, drill

    client = acceptance_client
    admin = await register(client, "drill-admin")
    other = await register(client, "drill-other")
    item = await post(client, admin, "/api/entries", json={"categories": ["study"], "title": "Keep"})
    await post(client, admin, f"/api/entries/{item['id']}/attachments",
               files={"file": ("sample.txt", b"content")})
    result = await post(client, admin, "/api/stats/backup-now")
    assert len(result["files"]) == 2 and not result["errors"]
    path = backup_auto.backups_dir() / result["files"][0]
    data = path.read_bytes()
    url = "/api/stats/backup-verify/1"
    assert (await client.post(url, headers=other)).status_code == 403
    assert (await post(client, admin, url))["ok"]
    assert (await get(client, admin, "/api/stats/backup-settings"))["accounts"][0]["verified_at"]
    path.write_bytes(data.replace(b"content", b"changed"))
    assert path.read_bytes() != data and path.stat().st_size == len(data)
    assert "校验值" in (await post(client, admin, url))["error"]
    assert (await get(client, admin, "/api/stats/backup-settings"))["accounts"][0]["verify_error"]
    path.write_bytes(data[:200])
    assert "大小" in (await post(client, admin, url))["error"]
    path.unlink()
    assert "缺失" in (await post(client, admin, url))["error"]
    assert (await backup_auto.run_nightly(knowledge.KNOWLEDGE_DIR))["files"] == [path.name]
    data = path.read_bytes()
    broken = path.with_name("broken.db")
    broken.write_bytes(data)
    conn = sqlite3.connect(broken)
    try:
        conn.execute("DELETE FROM backup_files")
        conn.commit()
    finally:
        conn.close()
    with pytest.raises(backup.BackupError, match="附件"):
        await asyncio.to_thread(drill.verify, broken, 1)
    def fail(*args):
        raise backup.BackupError("test failure")
    monkeypatch.setattr(drill, "verify", fail)
    failed = await post(client, admin, "/api/stats/backup-now")
    assert not failed["files"] and len(failed["errors"]) == 2
    assert path.read_bytes() == data
    assert not list(path.parent.glob(".drill-*")) and not list(path.parent.glob("*.candidate"))
    assert (await get(client, admin, "/api/entries"))[0]["title"] == "Keep"


async def test_budget_preview_fits_short_tasks_and_survives_restore(acceptance_client):
    client = acceptance_client
    owner = await register(client, "limited")
    other = await register(client, "fresh")
    for bad in (-1, 1441, 2.1, True):
        assert (await client.put("/api/today/budget", headers=owner, json={"minutes": bad})).status_code == 422
    assert (await client.put("/api/today/budget", headers=owner, json={"minutes": 45})).is_success
    step = await post(client, owner, "/api/actions", json={"title": "Finished", "minutes": 20})
    await post(client, owner, f"/api/actions/{step['id']}/complete")
    await post(client, owner, "/api/actions", json={"title": "Open", "minutes": 10})
    await post(client, owner, "/api/actions", json={"title": "Untimed", "minutes": 0})
    gid = await _authorized_goal(client, owner)
    await post(client, owner, "/api/tasks", json={"goal_id": gid, "title": "Large", "granularity": "week"})
    small = await post(client, owner, "/api/tasks", json={
        "goal_id": gid, "title": "Small", "estimate_hours": 0.25, "granularity": "week"})
    preview = await get(client, owner, "/api/today/plan-preview")
    assert preview["budget"] == {"limit": 45, "used": 30, "remaining": 15, "untimed": 1}
    assert preview["skipped_budget"] == 1
    assert [t["task_id"] for t in preview["candidates"]] == [small["id"]]
    assert len(await get(client, owner, "/api/actions")) == 3
    await run_daily_jobs(dt.datetime.combine(dt.date.today(), dt.time(2)))
    today = await get(client, owner, "/api/today")
    assert today["budget"]["remaining"] == 0 and len(today["undoable_plan_ids"]) == 1
    assert not (await post(client, owner, "/api/today/auto-plan"))["created"]
    assert (await get(client, other, "/api/today"))["budget"]["limit"] is None
    name = (await post(client, owner, "/api/stats/export"))["file"]
    archive = (await client.get("/api/stats/backups/" + name, headers=owner)).content
    await post(client, other, "/api/stats/import?conflict=restore", files={"file": (name, archive)})
    copy = await get(client, other, "/api/today")
    assert copy["budget"] == today["budget"] and not copy["undoable_plan_ids"]
    restored = (await get(client, other, "/api/goals"))[0]
    async with database.SessionLocal() as db:
        row = await db.get(Goal, restored["id"])
        assert await db.get(GoalAutoPlan, (row.user_id, row.id)) is None


async def test_budget_rechecked_after_waiting_for_model(acceptance_client, monkeypatch):
    client = acceptance_client
    owner = await register(client, "concurrent-budget")
    await post(client, owner, "/api/tasks", json={"title": "Large", "granularity": "week"})
    async def model(*args):
        assert (await client.put("/api/today/budget", headers=owner, json={"minutes": 0})).is_success
        return [{"title": "Over", "minutes": 60}]
    monkeypatch.setattr(llm, "generate_actions", model)
    result = await post(client, owner, "/api/today/auto-plan")
    assert not result["created"] and result["skipped_budget"] == 1
    assert not (await get(client, owner, "/api/today"))["actions"]
    assert (await client.put("/api/today/budget", headers=owner, json={"minutes": 30})).is_success
    async def too_long(*args):
        return [{"title": "Over", "minutes": 60}]
    monkeypatch.setattr(llm, "generate_actions", too_long)
    result = await post(client, owner, "/api/today/auto-plan")
    assert result["degraded"] and result["created"][0]["minutes"] == 30
    assert (await client.put("/api/today/budget", headers=owner, json={"minutes": None})).is_success
    assert (await get(client, owner, "/api/today"))["budget"]["remaining"] is None


async def test_follow_up_uses_decision_baseline_and_exact_day(acceptance_client):
    from sqlalchemy import select
    from app.models import GoalSnapshot, ActionStatus

    client = acceptance_client
    owner = await register(client, "seven-days")
    other = await register(client, "not-mine")
    day = dt.date.today()
    goal = await post(client, owner, "/api/goals", json={
        "title": "Pages", "tracking": "numeric", "target": 100, "deadline": day.isoformat()})
    url = f"/api/goals/{goal['id']}"
    assert (await client.put(url, headers=owner, json={"current_value": 15})).is_success
    await post(client, owner, url + "/review")
    await post(client, owner, url + "/review/decision", json={
        "day": day.isoformat(), "decision": "accepted", "source": "ai", "title": "Read"})
    assert (await client.put(url, headers=owner, json={"current_value": 40})).is_success
    data = await post(client, owner, url + "/review")
    assert data["follow_up"]["pending"] == 1 and data["follow_up"]["rate"] is None
    async with database.SessionLocal() as db:
        row = await db.scalar(select(GoalSnapshot).where(GoalSnapshot.goal_id == goal["id"]))
        assert row.actual == 40 and row.decision_context["actual"] == 15
        row.day = day - dt.timedelta(days=7)
        action = await db.get(Action, row.action_id)
        action.done_at = dt.datetime.combine(day - dt.timedelta(days=1), dt.time(23, 59))
        action.status = ActionStatus.done
        for n, status in [(8, "done"), (9, "open"), (10, None)]:
            linked = None
            if status:
                linked = Action(user_id=row.user_id, title="Previous", status=status,
                                done_at=dt.datetime.combine(day, dt.time()) if status == "done" else None,
                                date=day)
                db.add(linked)
                await db.flush()
            db.add(GoalSnapshot(user_id=row.user_id, goal_id=row.goal_id, day=day-dt.timedelta(days=n),
                                plan=row.plan, actual=10, decision="accepted",
                                action_id=linked.id if linked else None))
        await db.commit()
    report = (await post(client, owner, url + "/review"))["follow_up"]
    assert report["rate"] == 25 and report["pending"] == 0
    assert [i["result"] for i in report["items"]] == ["done", "late", "unfinished", "deleted"]
    first = report["items"][0]
    assert first["change"] == first["gap_change"] == 25 and first["source"] == "ai"
    assert report["items"][1]["reason"] == "missing" and report["items"][1]["change"] is None
    later = (day + dt.timedelta(days=10)).isoformat()
    assert (await client.put(url, headers=owner, json={"deadline": later})).is_success
    item = (await post(client, owner, url + "/review"))["follow_up"]["items"][0]
    assert item["reason"] == "changed" and item["gap_change"] is None
    assert (await client.post(url + "/review", headers=other)).status_code == 404


async def test_drill_requires_local_note_images(acceptance_client):
    from app.services import backup, drill
    client = acceptance_client
    auth = await register(client, "drill-no-image")
    domain = await post(client, auth, "/api/knowledge/domains", json={"name": "Test"})
    folder = await post(client, auth, f"/api/knowledge/domains/{domain['id']}/folders", json={"name": "Images"})
    await post(client, auth, "/api/knowledge/notes", json={
        "folder_id": folder["id"], "title": "No file",
        "content_md": "![chart](/api/knowledge/images/1/" + "a" * 32 + "_missing.png)"})
    archive = (await post(client, auth, "/api/stats/export"))["file"]
    with pytest.raises(backup.BackupError, match="图片缺失"):
        await asyncio.to_thread(drill.verify, stats.BACKUP_DIR / archive, 1)


async def test_load_recommendation_uses_only_previous_completion_days(acceptance_client):
    client = acceptance_client
    owner = await register(client, "typical-day")
    other = await register(client, "separate-day")
    today = dt.date.today()
    assert (await get(client, owner, "/api/today"))["recommendation"]["count"] is None
    async with database.SessionLocal() as db:
        for ago, minutes in [(0, [240]), (1, [10, 20]), (4, [20]), (14, [90, 70, 60]), (15, [1])]:
            for n in minutes:
                day = today - dt.timedelta(days=ago)
                db.add(Action(user_id=1, title="done", status="done", date=day,
                              done_at=dt.datetime.combine(day, dt.time(15)), minutes=n))
        await db.commit()
    rec = (await get(client, owner, "/api/today"))["recommendation"]
    assert rec == {"days": 3, "timed_days": 3, "minutes": 30, "count": 2, "basis": "estimate", "recorded_days": 0}
    async with database.SessionLocal() as db:
        await db.execute(update(Action).where(Action.minutes != 10).values(actual_minutes=24))
        await db.commit()
        partial = (await get(client, owner, "/api/today"))["recommendation"]
        assert partial["recorded_days"] == 2 and partial["basis"] == "estimate" and partial["minutes"] == 30
        await db.execute(update(Action).where(Action.minutes == 10).values(actual_minutes=16))
        await db.commit()
    measured = (await get(client, owner, "/api/today"))["recommendation"]
    assert measured["recorded_days"] == 3 and measured["basis"] == "actual" and measured["minutes"] == 40
    assert (await get(client, other, "/api/today"))["recommendation"]["days"] == 0
    assert (await get(client, owner, "/api/today"))["budget"]["limit"] is None


async def test_next_week_is_local_editable_atomic_and_deduplicated(acceptance_client, monkeypatch):
    client = acceptance_client
    owner = await register(client, "next-week")
    other = await register(client, "other-week")
    async def no_model(*args, **kwargs):
        pytest.fail("local preview and confirmation must not send anything to a model")
    monkeypatch.setattr(llm, "_call_glm", no_model)
    url = "/api/goals/next-week"
    today = dt.date.today()
    start = today + dt.timedelta(days=7 - today.weekday())
    await client.put("/api/today/budget", headers=owner, json={"minutes": 30})
    project = await post(client, owner, "/api/goals", json={"title": "Project"})
    parent = await post(client, owner, "/api/tasks", json={
        "goal_id": project["id"], "title": "Parent", "granularity": "year"})
    leaf = await post(client, owner, "/api/tasks", json={
        "parent_task_id": parent["id"], "title": "Leaf", "granularity": "week"})
    await post(client, owner, "/api/goals", json={"title": "Read", "tracking": "habit", "target": 4})
    paused = await post(client, owner, "/api/goals", json={"title": "Paused"})
    await client.put(f"/api/goals/{paused['id']}", headers=owner, json={"status": "paused"})
    await post(client, owner, "/api/actions", json={"title": "Existing", "minutes": 30, "date": str(start)})
    view = await get(client, owner, url)
    assert view["start"] == str(start) and len(view["days"]) == 7
    assert len(view["existing"]) == 1
    items = view["suggestions"]
    assert len(items) == 2 and {a["task_id"] for a in items} == {None, leaf["id"]}
    assert all(a["date"] > str(start) for a in items)
    assert not (await get(client, other, url))["suggestions"]
    body = {"start": view["start"], "items": items}
    assert (await client.post(url, headers=other, json=body)).status_code == 409
    for invalid in (str(start - dt.timedelta(days=1)), str(start + dt.timedelta(days=7)), str(start)):
        request = {**body, "items": [items[0], {**items[1], "date": invalid}]}
        assert (await client.post(url, headers=owner, json=request)).status_code == 409
    assert (await client.post(url, headers=owner, json={**body, "items": [items[0]] * 2})).status_code == 409
    assert (await client.post(url, headers=owner, json={**body, "start": str(today)})).status_code == 409
    assert len(await get(client, owner, "/api/actions")) == 1
    chosen = next(item for item in items if item["task_id"])
    body["items"] = [{**chosen, "date": str(start + dt.timedelta(days=6)), "minutes": 12, "title": "Edited"}]
    attempts = await asyncio.gather(*(client.post(url, headers=owner, json=body) for _ in range(2)))
    assert sorted(r.status_code for r in attempts) == [200, 409]
    after = await get(client, owner, url)
    assert len(after["existing"]) == 2 and len(after["suggestions"]) == 1
    assert after["existing"][-1]["title"] == "Edited" and after["existing"][-1]["minutes"] == 12
    assert not (await get(client, owner, "/api/today/plan-preview"))["candidates"]
    assert (await client.put("/api/today/budget", headers=owner, json={"minutes": 0})).is_success
    assert not (await get(client, owner, url))["suggestions"]


async def test_week_flags_stalls_and_repeated_rollovers(acceptance_client):
    from app.models import GoalSnapshot
    client = acceptance_client
    owner = await register(client, "stalled")
    today = dt.date.today()
    progress = await post(client, owner, "/api/goals", json={"title": "Study"})
    habit = await post(client, owner, "/api/goals", json={"title": "Move", "tracking": "habit", "target": 2})
    sparse = await post(client, owner, "/api/goals", json={"title": "Sparse"})
    task = await post(client, owner, "/api/tasks", json={
        "goal_id": progress["id"], "title": "Review", "granularity": "week"})
    async with database.SessionLocal() as db:
        for goal in (progress, habit, sparse):
            for n in range(1, 7 if goal == sparse else 8):
                db.add(GoalSnapshot(user_id=1, goal_id=goal["id"], day=today - dt.timedelta(days=n),
                                    plan={}, actual=0))
        for times, status in [(1, "open"), (2, "open"), (3, "debt"), (2, "done")]:
            db.add(Action(user_id=1, task_id=task["id"], title=f"Step {times}", status=status,
                          date=today, postpone_count=times))
        await db.commit()
    risks = (await get(client, owner, "/api/goals/next-week"))["risks"]
    assert len(risks) == 1 and risks[0]["goal_id"] == progress["id"]
    assert not risks[0]["stalled"]  # A completed action changed actual progress.
    assert [a["times"] for a in risks[0]["postponed"]] == [2, 3]
    async with database.SessionLocal() as db:
        await db.execute(update(Action).where(Action.status == "done").values(status="given_up"))
        await db.commit()
    risks = (await get(client, owner, "/api/goals/next-week"))["risks"]
    assert len(risks) == 1 and risks[0]["stalled"]


def test_next_week_calendar_boundary():
    from app.services.weekly import next_monday
    assert next_monday(dt.date(2026, 12, 28)) == dt.date(2027, 1, 4)
    assert next_monday(dt.date(2027, 1, 3)) == dt.date(2027, 1, 4)


async def test_postponing_twice_surfaces_small_step_without_losing_goal(acceptance_client):
    client = acceptance_client
    admin = await register(client, "small-step")
    goal = await post(client, admin, "/api/goals", json={"title": "My project"})
    item = await post(client, admin, "/api/actions", json={"goal_id": goal["id"], "title": "Long step"})
    url = f"/api/actions/{item['id']}"
    for days in (1, 1, 2, 0):
        day = dt.date.today() + dt.timedelta(days=days)
        assert (await client.put(url, headers=admin, json={"date": str(day)})).is_success
    changed = (await client.put(url, headers=admin, json={"title": "Small step", "minutes": 10})).json()
    assert changed["postpone_count"] == 2 and changed["goal_id"] == goal["id"]
    plan = await get(client, admin, "/api/goals/next-week")
    assert plan["risks"][0]["postponed"] == [{"title": "Small step", "times": 2}]
    await post(client, admin, url + "/complete")
    assert not (await get(client, admin, "/api/goals/next-week"))["risks"]


async def test_execution_time_edits_isolation_and_reopen(acceptance_client):
    client = acceptance_client
    owner = await register(client, "time-owner")
    other = await register(client, "time-other")
    action = await post(client, owner, "/api/actions", json={"title": "walk", "minutes": 20, "recurrence": "daily"})
    path = f"/api/actions/{action['id']}"
    actual = path + "/actual"
    review = "/api/stats/execution"
    assert (await client.put(actual, headers=owner, json={"minutes": 5})).status_code == 409
    assert (await client.get(review + "?days=8", headers=owner)).status_code == 422
    assert (await client.get(review + "?page=0", headers=owner)).status_code == 422
    await post(client, owner, path + "/complete")
    for invalid in (0, -1, True, 1.5, 1441, "20"):
        assert (await client.put(actual, headers=owner, json={"minutes": invalid})).status_code == 422
    assert (await client.put(actual, headers=other, json={"minutes": 10})).status_code == 404
    for value in (1440, None, 23):
        saved = await client.put(actual, headers=owner, json={"minutes": value})
        assert saved.json()["actual_minutes"] == value
        assert (await get(client, owner, review))["totals"]["minutes"] == value
    assert (await get(client, other, review))["items"] == []
    assert (await get(client, owner, "/api/today"))["summary"]["actual_minutes"] == 23
    again = await post(client, owner, path + "/complete")
    assert again["actual_minutes"] == 23
    reopened = await post(client, owner, path + "/reopen")
    assert reopened["actual_minutes"] is None
    assert (await get(client, owner, review))["totals"]["done"] == 0
    actions = await get(client, owner, "/api/actions")
    assert len(actions) == 2 and actions[1]["actual_minutes"] is None
    assert actions[1]["original_date"] == actions[1]["date"] != action["date"]


async def test_execution_distinguishes_first_plan_completion_and_snapshot(acceptance_client):
    client = acceptance_client
    auth = await register(client, "plan-owner")
    today = dt.date.today()
    yesterday = (today - dt.timedelta(days=1)).isoformat()
    goal = await post(client, auth, "/api/goals", json={"title": "read", "tracking": "numeric", "target": 10})
    await client.put(f"/api/goals/{goal['id']}", headers=auth, json={"current_value": 6})
    task = await post(client, auth, "/api/tasks", json={"goal_id": goal["id"], "title": "read", "granularity": "week"})
    action = await post(client, auth, "/api/actions", json={
        "task_id": task["id"], "title": "chapter", "minutes": 30, "date": yesterday})
    path = f"/api/actions/{action['id']}"
    edited = (await client.put(path, headers=auth, json={"minutes": 45, "date": today.isoformat()})).json()
    assert edited["original_date"] == yesterday and edited["original_minutes"] == 30
    await post(client, auth, path + "/complete")
    await client.put(path + "/actual", headers=auth, json={"minutes": 36})
    async with database.SessionLocal() as db:
        uid = (await db.get(Goal, goal["id"])).user_id
        for days in (7, 30):
            db.add(GoalSnapshot(user_id=uid, goal_id=goal["id"], day=today - dt.timedelta(days=days),
                                plan={"tracking": "numeric", "target": 10 if days == 7 else 20}, actual=25))
        for i in range(12):
            day = today - dt.timedelta(days=6 if i < 11 else 7)
            db.add(Action(user_id=uid, title="other", date=day, minutes=0, status="done",
                          done_at=dt.datetime.combine(day, dt.time()), actual_minutes=4 if i == 0 else None))
        db.add(Action(user_id=uid, title="moved", date=today, original_date=today - dt.timedelta(days=3)))
        await db.commit()
    review = "/api/stats/execution?days="
    result = await get(client, auth, review + "7")
    assert result["totals"] == dict(done=12, recorded=2, minutes=40, paired=1, estimated=30, measured=36, bias=20)
    assert result["schedule"] == dict(due=13, on_time=11, late=1, unfinished=1, given_up=0, unknown=0)
    assert result["goals"][0]["change"] == 35 and result["goals"][0]["minutes"] == 36
    assert result["goals"][1]["id"] is None
    assert len(result["items"]) == 10 and result["pages"] == 2
    assert len((await get(client, auth, review + "7&page=2"))["items"]) == 2
    assert (await get(client, auth, review + "30"))["goals"][0]["reason"] == "changed"
    assert (await get(client, auth, review + "90"))["goals"][0]["reason"] == "missing"


async def test_execution_habits_distinct_days_full_weeks(acceptance_client):
    client = acceptance_client
    auth = await register(client, "habit-owner")
    today = dt.date.today()
    monday = today - dt.timedelta(days=today.weekday())
    goal = await post(client, auth, "/api/goals", json={"title": "walk", "tracking": "habit", "target": 4})
    task = await post(client, auth, "/api/tasks", json={"goal_id": goal["id"], "title": "walk", "granularity": "week"})
    async with database.SessionLocal() as db:
        g = await db.get(Goal, goal["id"])
        g.created_at = dt.datetime.combine(monday - dt.timedelta(weeks=8), dt.time())
        for i, offset in enumerate([56, 7, 7, 1, 0]):
            day = monday - dt.timedelta(days=offset)
            db.add(Action(user_id=g.user_id, goal_id=g.id if i != 1 else None,
                          task_id=task["id"] if i == 1 else None, title="walk", date=day, status="done",
                          done_at=dt.datetime.combine(day, dt.time())))
        await db.commit()
    url = "/api/stats/execution"
    habit = (await get(client, auth, url))["habits"][0]
    assert habit["weeks"] == [1, 0, 0, 0, 0, 0, 0, 2] and habit["change"] == 0.25
    async with database.SessionLocal() as db:
        start = dt.datetime.combine(monday - dt.timedelta(days=6), dt.time())
        await db.execute(update(Goal).where(Goal.id == goal["id"]).values(created_at=start))
        await db.commit()
    habit = (await get(client, auth, url))["habits"][0]
    assert habit["weeks"] == [None] * 8 and habit["change"] is None
