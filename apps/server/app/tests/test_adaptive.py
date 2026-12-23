"""LifeOS v1.9 planning, review and local recovery."""
import datetime as dt

from sqlalchemy import delete, update

from app import db as database
from app.api import stats
from app.config import settings
from app.models import Action, GoalSnapshot
from app.services import llm, reviews
from .acceptance import acceptance_client, get, post, register


def completed(day, actual, gid=None, minutes=30, **kwargs):
    return Action(user_id=1, title="practice", status="done", date=day, goal_id=gid,
                  minutes=minutes, actual_minutes=actual, done_at=dt.datetime.combine(day, dt.time(9)), **kwargs)


async def test_duration_calibration_preserves_budget_and_skips_model(acceptance_client, monkeypatch):
    client = acceptance_client
    owner = await register(client, "calibration")
    other = await register(client, "unrelated")
    today = dt.date.today()
    goal = await post(client, owner, "/api/goals", json={"title": "Book", "tracking": "numeric", "target": 5})
    gid = goal["id"]
    await post(client, owner, "/api/tasks", json={"goal_id": gid, "title": "Edit", "granularity": "week"})
    url = "/api/today/plan-preview"
    async with database.SessionLocal() as db:
        for n, actual in [(0, 1), (1, 41), (2, 1440), (57, 50)]:
            db.add(completed(today - dt.timedelta(days=n), actual, gid))
        db.add(completed(today - dt.timedelta(days=5), 8, gid, minutes=3))
        await db.commit()
    assert (await get(client, owner, url))["candidates"][0]["calibration"] is None
    async with database.SessionLocal() as db:
        db.add(completed(today - dt.timedelta(days=56), 36, gid))
        await db.commit()
    task = (await get(client, owner, url))["candidates"][0]
    assert task["calibration"] == {"base": 30, "days": 3, "typical": 41} and task["minutes"] == 41
    assert not (await get(client, other, url))["candidates"]
    await client.put("/api/today/budget", headers=owner, json={"minutes": 70})
    assert (await get(client, owner, url))["skipped_budget"] == 1
    await client.put("/api/today/budget", headers=owner, json={"minutes": 71})

    async def fail(*args):
        raise AssertionError("calibrated session must be local")
    monkeypatch.setattr(llm, "generate_actions", fail)
    result = await post(client, owner, "/api/today/auto-plan")
    assert result["created"][0]["minutes"] == 41


async def test_weekday_capacity_calibration_and_override(acceptance_client):
    client = acceptance_client
    owner = await register(client, "by-weekday")
    today = dt.date.today()
    monday = today - dt.timedelta(days=today.weekday())
    goal = await post(client, owner, "/api/goals", json={"title": "Practice", "tracking": "numeric", "target": 100})
    other = await register(client, "independent")
    url = "/api/goals/next-week"
    async with database.SessionLocal() as db:
        for n in (1, 2, 3):
            day = monday - dt.timedelta(weeks=n)
            db.add(completed(day, 10))
            db.add(completed(day + dt.timedelta(days=1), 45, goal["id"], minutes=15))
            db.add(completed(day + dt.timedelta(days=1), 10 if n != 1 else None))
        await db.commit()
    week = await get(client, owner, url)
    assert week["days"][0]["capacity"] == {"count": 1, "minutes": 10, "days": 3, "recorded": 3}
    assert week["days"][1]["capacity"] == {"count": 2, "minutes": None, "days": 3, "recorded": 2}
    assert (await get(client, other, url))["days"][0]["capacity"]["days"] == 0
    item = week["suggestions"][0]
    assert item["minutes"] == 30 and item["date"] == week["days"][1]["date"]
    await client.put("/api/today/budget", headers=owner, json={"minutes": 20})
    assert not (await get(client, owner, url))["suggestions"]
    basic = await get(client, owner, url + "?adaptive=false")
    assert basic["suggestions"][0]["minutes"] == 15
    body = {"items": basic["suggestions"], "start": week["start"]}
    assert (await client.post(url, headers=owner, json=body)).status_code == 409
    await post(client, owner, url, json={**body, "adaptive": False})
    assert len((await get(client, owner, url))["existing"]) == 1


async def test_effort_needs_comparable_weekly_snapshots(acceptance_client):
    client = acceptance_client
    owner = await register(client, "effort")
    other = await register(client, "effort-other")
    today = dt.date.today()
    goal = await post(client, owner, "/api/goals", json={"title": "Pages", "tracking": "numeric", "target": 100})
    task = await post(client, owner, "/api/tasks", json={"title": "Part", "goal_id": goal["id"], "granularity": "week"})
    plan = reviews.plan_fields((await get(client, owner, "/api/goals"))[0])
    async with database.SessionLocal() as db:
        for n in (1, 2, 3, 4):
            day = today - dt.timedelta(weeks=n)
            db.add(GoalSnapshot(user_id=1, goal_id=goal["id"], day=day, actual=0, plan=plan))
            if n != 2:
                db.add(completed(day, 40, task_id=task["id"]))
        await db.commit()
    url = "/api/stats/review-impact"
    assert (await get(client, owner, url))["focus"][0]["minutes"] == 120
    assert (await get(client, owner, "/api/goals/next-week"))["risks"][0]["effort"]["weeks"] == 3
    assert not (await get(client, other, url))["focus"]
    async with database.SessionLocal() as db:
        where = GoalSnapshot.day == today - dt.timedelta(weeks=2)
        for values in ({"actual": 3}, {"actual": 0, "plan": {**plan, "target": 200}}):
            await db.execute(update(GoalSnapshot).where(where).values(**values))
            await db.commit()
            assert not (await get(client, owner, url))["focus"]
        await db.execute(delete(GoalSnapshot).where(where))
        await db.commit()
    assert not (await get(client, owner, url))["focus"]


async def test_impact_groups_and_does_not_mix_goals(acceptance_client):
    client = acceptance_client
    owner = await register(client, "review-impact")
    today = dt.date.today()
    async with database.SessionLocal() as db:
        for ago, result in [(89, "improved"), (90, "outside"), (7, "changed"), (8, "missing"),
                            (8, "declined"), (6, "pending"), (8, "late"), (8, "deleted")]:
            day = today - dt.timedelta(days=ago)
            goal = await post(client, owner, "/api/goals", json={"title": result})
            plan = {"tracking": "plan"}
            context = {"source": "ai", "actual": 20, "plan": plan, "expected": 30}
            action = completed(day + dt.timedelta(days=7 if result == "late" else 0), 15, goal["id"])
            db.add(action)
            await db.flush()
            db.add(GoalSnapshot(user_id=1, goal_id=goal["id"], day=day, plan=plan, actual=80,
                                decision="accepted", decision_context=context,
                                action_id=None if result == "deleted" else action.id))
            if result not in ("missing", "pending"):
                db.add(GoalSnapshot(user_id=1, goal_id=goal["id"], day=day + dt.timedelta(days=7),
                                    plan={} if result == "changed" else plan, actual=5 if result == "declined" else 40,
                                    expected=45))
            await db.commit()
    other = await register(client, "impact-other")
    isolated = await get(client, other, "/api/stats/review-impact")
    assert isolated["total"]["mature"] == isolated["pending"] == 0
    data = await get(client, owner, "/api/stats/review-impact")
    assert data["pending"] == 1 and data["source"]["ai"] == data["tracking"]["plan"] == data["total"]
    assert data["total"] == dict(mature=6, completed=4, comparable=2, improved=1, unchanged=0,
                                 declined=1, missing=1, changed=1, legacy=0, gap_samples=2, gap_improved=1)


async def test_recovery_check_personal_copy_and_failures(acceptance_client):
    client = acceptance_client
    admin = await register(client, "health-admin")
    other = await register(client, "health-member")
    await post(client, admin, "/api/entries", json={"title": "Other", "categories": ["study"]})
    url = "/api/stats/recovery-check"
    assert (await client.post(url)).status_code == 401
    fresh = await post(client, other, url)
    assert fresh["ok"] and fresh["automatic"]["state"] == "none" and fresh["counts"]["entries"] == 0
    assert (await client.get("/api/stats/backups/" + fresh["file"], headers=admin)).status_code == 404
    entry = await post(client, other, "/api/entries", json={"title": "Mine", "categories": ["study"]})
    await post(client, other, f"/api/entries/{entry['id']}/attachments", files={"file": ("test.txt", b"attached")})
    await post(client, admin, "/api/stats/backup-now")
    current = await post(client, other, url)
    assert current["ok"] and current["files"] == 1 and current["automatic"]["state"] == "verified"
    path = next(stats.BACKUP_DIR.glob("auto-user2-*.db"))
    path.write_bytes(path.read_bytes().replace(b"attached", b"modified"))
    damaged = await post(client, other, url)
    assert damaged["ok"] and damaged["automatic"]["state"] == "changed"
    before = set(stats.BACKUP_DIR.iterdir())
    next((settings.files_dir / "2" / str(entry["id"])).iterdir()).unlink()
    failed = await post(client, other, url)
    assert not failed["ok"] and not failed["file"] and "缺少" in failed["error"]
    assert set(stats.BACKUP_DIR.iterdir()) == before


async def test_calibration_distinct_days_and_bounds(acceptance_client):
    from app.services.adaptive import History

    owner = await register(acceptance_client, "distinct-days")
    goal = await post(acceptance_client, owner, "/api/goals", json={"title": "Check-in"})
    today = dt.date.today()
    async with database.SessionLocal() as db:
        for _ in range(8):
            db.add(completed(today - dt.timedelta(days=2), 1, goal["id"]))
        await db.commit()
        history = await History.load(db, 1, today)
        assert history.duration(goal["id"], 30) == (30, None)
        for n in (1, 4):
            db.add(completed(today - dt.timedelta(days=n), 10, goal["id"]))
        await db.commit()
        history = await History.load(db, 1, today)
        assert history.duration(goal["id"], 30) == (15, {"days": 3, "typical": 10, "base": 30})
        assert history.duration(None, 30) == (30, None)
