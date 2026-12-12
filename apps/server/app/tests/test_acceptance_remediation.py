"""Acceptance checks for the local account workflow."""
import datetime as dt
import asyncio
import sqlite3
import types

import pytest
from asgi_lifespan import LifespanManager
from httpx import ASGITransport, AsyncClient
from sqlalchemy import update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import db as database
from app.api import knowledge, stats
from app.api import tasks as tasks_module
from app.config import settings
from app.main import app, run_daily_jobs
from app.models import Action, Entry
from app.services import llm


@pytest.fixture
async def acceptance_client(tmp_path, monkeypatch):
    path = tmp_path / "acceptance.sqlite3"
    files = tmp_path / "files"
    backups = tmp_path / "backups"
    backups.mkdir()
    url = f"sqlite+aiosqlite:///{path}"
    engine = create_async_engine(url)
    monkeypatch.setattr(database, "engine", engine)
    monkeypatch.setattr(database, "SessionLocal", async_sessionmaker(engine, expire_on_commit=False))
    monkeypatch.setattr(settings, "database_url", url)
    monkeypatch.setattr(settings, "files_dir", files)
    monkeypatch.setattr(knowledge, "KNOWLEDGE_DIR", files / "knowledge")
    monkeypatch.setattr(stats, "BACKUP_DIR", backups)
    async with LifespanManager(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            yield client
    await engine.dispose()


async def register(client, name):
    response = await client.post("/api/auth/register", json={"username": name, "password": "Acceptance-pass-123"})
    response.raise_for_status()
    return {"Authorization": f"Bearer {response.json()['token']}"}


async def post(client, headers, path, **kwargs):
    response = await client.post(path, headers=headers, **kwargs)
    assert response.is_success, response.text
    return response.json()


async def get(client, headers, path):
    response = await client.get(path, headers=headers)
    assert response.is_success, response.text
    return response.json()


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
    image = await post(client, owner, "/api/knowledge/upload-image", files={"file": ("sample.png", b"image contents")})
    await post(client, owner, "/api/knowledge/notes",
               json={"folder_id": folder["id"], "title": "Portable note", "content_md": f"![chart]({image['url']})"})

    exported = await post(client, owner, "/api/stats/export")
    download = await client.get(f"/api/stats/backups/{exported['file']}", headers=owner)
    assert download.status_code == 200
    package = {"file": (exported["file"], download.content, "application/octet-stream")}
    preview = await post(client, target, "/api/stats/import/preview", files=package)
    assert preview["counts"]["entries"] == 2 and preview["counts"]["knowledge_notes"] == 1

    restored = await post(client, target, "/api/stats/import?conflict=restore", files=package)
    assert restored["files"] == 2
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


async def test_daily_catch_up_and_direct_action(acceptance_client, monkeypatch):
    client = acceptance_client
    owner = await register(client, "acceptance-daily")
    today = dt.date.today()
    goal = await post(client, owner, "/api/goals", json={"title": "Start exercising"})
    action = await post(client, owner, "/api/actions", json={"goal_id": goal["id"], "title": "Take a short walk"})
    assert action["date"] == today.isoformat()
    await post(client, owner, "/api/tasks", json={"granularity": "week", "title": "Weekly source task"})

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
        connection.execute("CREATE TABLE actions (id INTEGER PRIMARY KEY, title TEXT NOT NULL)")
        connection.execute("INSERT INTO actions VALUES (1, 'legacy data')")
    connection.close()
    engine = create_async_engine(f"sqlite+aiosqlite:///{path}")
    monkeypatch.setattr(database, "engine", engine)
    try:
        await database.init_db()
        await database.init_db()
        with sqlite3.connect(path) as connection:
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
    await post(client, owner, "/api/tasks", json={"granularity": "week", "title": "Weekly source"})
    await post(client, owner, "/api/tasks", json={"granularity": "month", "title": "Monthly source"})
    own = await post(client, owner, "/api/actions", json={"title": "Chosen by the user"})

    async def forbid_model(*args, **kwargs):
        pytest.fail("automatic planning must stay local")
    monkeypatch.setattr(llm, "_call_glm", forbid_model)
    # the lazy catch-up only runs from 02:00 on: pin the clock to noon so the test holds at any hour
    noon = type("Noon", (dt.datetime,), {"now": classmethod(
        lambda cls, tz=None: dt.datetime.combine(dt.date.today(), dt.time(12)))})
    monkeypatch.setattr(tasks_module, "dt", types.SimpleNamespace(datetime=noon, date=dt.date, timedelta=dt.timedelta))

    first = await get(client, owner, "/api/today")
    added = [item["id"] for item in first["actions"] if item["id"] != own["id"]]
    assert first["auto_plan"]["created"] == added and len(added) == 2
    # the plan runs once: a reload neither re-adds nor re-reports it
    second = await get(client, owner, "/api/today")
    assert second["auto_plan"] is None and len(second["actions"]) == 3

    undone = await post(client, owner, "/api/today/auto-plan/undo", json={"action_ids": added})
    assert undone["removed"] == 2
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

    iso = today.isocalendar()
    report = await post(client, owner, "/api/timeline/reports/generate",
                        json={"period_type": "week", "period_key": f"{iso[0]}-W{iso[1]:02d}"})
    assert report["degraded"] is True
    assert "工作：1 条" in report["content_md"] and "完成 1 项待办" in report["content_md"]
    assert "[" not in report["content_md"]
