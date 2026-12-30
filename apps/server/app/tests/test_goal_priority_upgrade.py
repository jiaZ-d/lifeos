"""Upgrade and restore commitments, without turning historical work into permission."""
import datetime as dt
import sqlite3
from contextlib import asynccontextmanager, closing

from asgi_lifespan import LifespanManager
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import db as database
from app.api import knowledge, stats
from app.config import settings
from app.main import app
from app.services import backup_auto, scheduler

from .acceptance import get, post, register
from .test_reliability_restore import archive, restore


@asynccontextmanager
async def boot(path, monkeypatch):
    """Each startup uses a fresh pool, isolated configuration and the production lifespan."""
    path.parent.mkdir(exist_ok=True)
    files = path.parent / "files"
    backups = path.parent / "backups"
    backups.mkdir(exist_ok=True)
    url = f"sqlite+aiosqlite:///{path.as_posix()}"
    engine = create_async_engine(url)
    event.listen(engine.sync_engine, "connect", database._set_sqlite_pragma)
    with monkeypatch.context() as patch:
        patch.setattr(database, "engine", engine)
        patch.setattr(database, "SessionLocal", async_sessionmaker(engine, expire_on_commit=False))
        patch.setattr(settings, "database_url", url)
        patch.setattr(settings, "files_dir", files)
        patch.setattr(knowledge, "KNOWLEDGE_DIR", files / "knowledge")
        patch.setattr(stats, "BACKUP_DIR", backups)
        patch.setattr(backup_auto, "SETTINGS_PATH", path.parent / "backup.json")
        backup_auto.save_settings(False)
        try:
            async with LifespanManager(app):
                async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                    yield client
        finally:
            await engine.dispose()
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert not db.execute("PRAGMA foreign_key_check").fetchall()


async def seed_legacy(path, monkeypatch, yesterday):
    async with boot(path, monkeypatch) as c:
        h = await register(c, "upgrade-owner")
        goal = await post(c, h, "/api/goals", json={"title": "First chapter"})
        await post(c, h, "/api/tasks", json={"goal_id": goal["id"], "title": "Draft", "granularity": "week"})
        await post(c, h, "/api/actions", json={"title": "Outstanding", "minutes": 15})
        done = await post(c, h, "/api/actions", json={"title": "Delivered", "minutes": 20})
        await post(c, h, f"/api/actions/{done['id']}/complete")
    # Reproduce the previous schema on the closed disposable database only.
    with closing(sqlite3.connect(path)) as db:
        db.execute("DROP TABLE goal_auto_plans")
        db.execute("ALTER TABLE goals DROP COLUMN priority_month")
        db.execute("INSERT INTO auto_plan_logs(user_id,plan_date,created_count,created_at) "
                   "SELECT id,?,1,? FROM users", (str(yesterday), f"{yesterday} 02:00:00"))
        db.execute("UPDATE actions SET session_only=1, auto_planned_on=? WHERE id=?", (str(yesterday), done["id"]))
        db.commit()
        assert "priority_month" not in {r[1] for r in db.execute("PRAGMA table_info(goals)")}
        assert not db.execute("PRAGMA table_info(goal_auto_plans)").fetchall()
    return h


async def check_state(c, h, month=None, granted=False, scheduled=False):
    data = await get(c, h, "/api/goals/workspace?priorities=true")
    [g], [task] = data["goals"], data["tasks"]
    assert (g["title"], task["goal_id"], task["title"]) == ("First chapter", g["id"], "Draft")
    assert g["priority_month"] == month
    assert data["auto_plan_goal_ids"] == ([g["id"]] if granted else [])
    actions = await get(c, h, "/api/actions")
    assert len(actions) == (3 if scheduled else 2)
    old = {(a["title"], a["status"], a["minutes"]) for a in actions if not a["task_id"]}
    assert old == {("Outstanding", "open", 15), ("Delivered", "done", 20)}
    if scheduled:
        [added] = [a for a in actions if a["task_id"]]
        assert added["task_id"] == task["id"] and added["session_only"] and added["status"] == "open"
    return g


async def test_priority_upgrade_restarts_and_portable_restore(tmp_path, monkeypatch):
    source, target = (tmp_path / name / "lifeos.db" for name in ("original", "restored"))
    today = dt.date.today()
    yesterday, tomorrow = today - dt.timedelta(days=1), today + dt.timedelta(days=1)
    month = today.replace(day=1).isoformat()
    now = dt.datetime.combine(today, dt.time(2))
    later = dt.datetime.combine(tomorrow, dt.time(2))
    owner = await seed_legacy(source, monkeypatch, yesterday)

    async with boot(source, monkeypatch) as c:
        await check_state(c, owner)
        assert not await scheduler.run_daily_jobs(now)
        assert not (await get(c, owner, "/api/today"))["undoable_plan_ids"]
    with closing(sqlite3.connect(source)) as db:
        assert db.execute("SELECT plan_date,created_count FROM auto_plan_logs").fetchall() == [(str(yesterday), 1)]
        assert not db.execute("SELECT * FROM goal_auto_plans").fetchall()

    async with boot(source, monkeypatch) as c:
        g = await check_state(c, owner)
        choice = await c.put("/api/goals/priorities/month", headers=owner, json={
            "month": month, "goal_id": g["id"], "previous_goal_id": None, "version": g["version"]})
        choice.raise_for_status()
        g = await check_state(c, owner, month)
        grant = await c.put(f"/api/goals/{g['id']}/auto-plan", headers=owner,
                            json={"enabled": True, "version": g["version"]})
        grant.raise_for_status()
        assert grant.json()["starts_on"] == str(tomorrow)
        assert not await scheduler.run_daily_jobs(now)

    async with boot(source, monkeypatch) as c:
        await check_state(c, owner, month, granted=True)
        before = await archive(c, owner)
        assert (await scheduler.run_daily_jobs(later))["auto_plan"]
        await check_state(c, owner, month, granted=True, scheduled=True)
        after = await archive(c, owner)
    async with boot(source, monkeypatch) as c:
        assert not await scheduler.run_daily_jobs(later)
        await check_state(c, owner, month, granted=True, scheduled=True)
    with closing(sqlite3.connect(source)) as db:
        assert db.execute("SELECT plan_date,created_count FROM auto_plan_logs ORDER BY plan_date").fetchall() == [
            (str(yesterday), 1), (str(tomorrow), 1)]

    # The earlier archive has no tomorrow log or linked action that could hide a leaked grant.
    async with boot(target, monkeypatch) as c:
        fresh = await register(c, "before-schedule")
        copied = await register(c, "after-schedule")
        await restore(c, fresh, before)
        await restore(c, copied, after)
        await check_state(c, fresh, month)
        await check_state(c, copied, month, scheduled=True)
    async with boot(target, monkeypatch) as c:
        assert not await scheduler.run_daily_jobs(later)
        await check_state(c, fresh, month)
        await check_state(c, copied, month, scheduled=True)
    with closing(sqlite3.connect(target)) as db:
        assert not db.execute("SELECT * FROM goal_auto_plans").fetchall()
        assert db.execute("SELECT COUNT(*) FROM auto_plan_logs").fetchone() == (3,)
