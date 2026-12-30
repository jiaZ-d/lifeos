"""A goal recommendation is never implicit permission to schedule work."""
import asyncio
import datetime as dt
import sqlite3
from contextlib import closing

import pytest
from sqlalchemy import select, update

from app import db as database
from app.models import Action, ActionStatus, AutoPlanLog, GoalAutoPlan, User
from app.services import planning, scheduler

from .acceptance import acceptance_client, get, post, register
from .test_reliability_restore import archive, restore


async def goal(client, owner, title):
    created = await post(client, owner, "/api/goals", json={"title": title})
    return next(g for g in await get(client, owner, "/api/goals") if g["id"] == created["id"])


async def task(client, owner, gid, granularity="week", **extras):
    return await post(client, owner, "/api/tasks", json={
        "title": f"task-{gid}-{granularity}", "goal_id": gid, "granularity": granularity, **extras})


async def permit(client, owner, g, enabled=True, status=200):
    response = await client.put(f"/api/goals/{g['id']}/auto-plan", headers=owner,
                                json={"enabled": enabled, "version": g["version"]})
    assert response.status_code == status, response.text
    if status == 200:
        assert response.json()["enabled"] is enabled
        return response.json()


def tick(days=1):
    return dt.datetime.combine(dt.date.today() + dt.timedelta(days=days), dt.time(2))


async def test_no_implicit_grant_on_read_rollover_or_manual_planning(acceptance_client):
    c = acceptance_client
    h = await register(c, "no-grant")
    g = await goal(c, h, "Read only")
    await task(c, h, g["id"])
    await task(c, h, None)
    old = await post(c, h, "/api/actions", json={"title": "Mine", "date": tick(-1).date().isoformat()})
    assert not await scheduler.run_daily_jobs(tick(0))
    view = await get(c, h, "/api/today")
    assert [a["id"] for a in view["actions"]] == [old["id"]]
    assert view["actions"][0]["rollover_count"] == 1
    assert not view["undoable_plan_ids"]
    preview = await get(c, h, "/api/today/plan-preview")
    assert (await post(c, h, "/api/today/plan-preview/confirm", json={
        "ticket": preview["ticket"], "items": [{"position": 0, "title": "My selection", "minutes": 15}]
    }))["created"] == 1
    assert (await post(c, h, "/api/today/auto-plan"))["created"]
    async with database.SessionLocal() as db:
        assert not await db.scalar(select(GoalAutoPlan.goal_id))
        assert not await db.scalar(select(AutoPlanLog.id))


async def test_grant_requires_owner_current_version_and_explicit_boolean(acceptance_client):
    c = acceptance_client
    h, other = await register(c, "authority"), await register(c, "other")
    g = await goal(c, h, "Weekly practice")
    await task(c, h, g["id"])
    await permit(c, other, g, status=404)
    for invalid in (1, "yes", "false", None):
        await permit(c, h, g, enabled=invalid, status=422)
    url = f"/api/goals/{g['id']}/auto-plan"
    assert (await c.put(url, headers=h, json={"enabled": True})).status_code == 422
    grant = await permit(c, h, g)
    assert grant["starts_on"] == tick().date().isoformat() and grant["version"] != g["version"]
    await permit(c, h, g, False, 409)
    workspace = "/api/goals/workspace?priorities=true"
    state = await get(c, h, workspace)
    current = state["goals"][0]
    assert state["auto_plan_goal_ids"] == [g["id"]]
    assert not (await get(c, other, workspace))["auto_plan_goal_ids"]
    assert await permit(c, h, current) == grant
    assert not await scheduler.run_daily_jobs(tick(0))
    assert not (await get(c, h, "/api/today"))["actions"]
    revoked = await permit(c, h, current, False)
    assert revoked["version"] != grant["version"] and revoked["starts_on"] is None
    await permit(c, h, current, True, 409)
    assert not await scheduler.run_daily_jobs(tick())
    assert not (await get(c, h, workspace))["auto_plan_goal_ids"]
    async with database.SessionLocal() as db:
        assert not await db.scalar(select(AutoPlanLog.id))


async def test_stopping_or_deleting_a_goal_forgets_permission(acceptance_client):
    c = acceptance_client
    h = await register(c, "stop-planning")
    g = await goal(c, h, "Temporary")
    await task(c, h, g["id"])
    url = f"/api/goals/{g['id']}"
    for state in ("paused", "done", "abandoned"):
        await permit(c, h, g)
        assert (await c.put(url, headers=h, json={"status": state})).is_success
        await permit(c, h, (await get(c, h, "/api/goals"))[0], status=409)
        assert (await c.put(url, headers=h, json={"status": "active"})).is_success
        assert not await scheduler.run_daily_jobs(tick())
        g = (await get(c, h, "/api/goals"))[0]
    await permit(c, h, g)
    assert (await c.delete(url, headers=h)).is_success
    async with database.SessionLocal() as db:
        assert not await db.scalar(select(GoalAutoPlan.goal_id))


@pytest.mark.parametrize("cancel", ["revoke", "pause", "delete"])
async def test_cancel_between_selection_and_write_prevents_background_creation(acceptance_client, monkeypatch, cancel):
    c = acceptance_client
    h = await register(c, "revoke-before-write")
    g = await goal(c, h, "Reading")
    await task(c, h, g["id"])
    g.update(await permit(c, h, g))
    day = tick().date()
    async with database.SessionLocal() as db:
        uid = await db.scalar(planning.plan_candidates(day))
        assert uid is not None
        user = await db.get(User, uid)
        execute = db.execute

        async def intercept(statement, *args, **kwargs):
            if statement.is_update:
                monkeypatch.setattr(db, "execute", execute)
                url = f"/api/goals/{g['id']}"
                if cancel == "revoke":
                    await permit(c, h, g, False)
                elif cancel == "pause":
                    assert (await c.put(url, headers=h, json={"status": "paused", "version": g["version"]})).is_success
                else:
                    assert (await c.delete(url, headers=h)).is_success
            return await execute(statement, *args, **kwargs)

        monkeypatch.setattr(db, "execute", intercept)
        result = await planning.run_auto_plan(db, user, day=day)
        assert not result["created"]
        assert not await planning.authorized_goal_ids(db, uid)
        assert not await db.scalar(select(AutoPlanLog.id))
        assert not await db.scalar(select(Action.id))


async def test_confirmed_manual_selection_preempts_a_pending_grant_even_after_undo(acceptance_client):
    c = acceptance_client
    h = await register(c, "manual-first")
    g = await goal(c, h, "Existing Wednesday routine")
    await task(c, h, g["id"])
    await permit(c, h, g)
    async with database.engine.begin() as conn:
        await conn.execute(update(GoalAutoPlan).where(GoalAutoPlan.goal_id == g["id"]).values(starts_on=dt.date.today()))
    draft = await get(c, h, "/api/today/plan-preview")
    batch = await post(c, h, "/api/today/plan-preview/confirm", json={
        "ticket": draft["ticket"], "items": [{"position": 0, "title": "Manually chosen", "minutes": 15}]})
    await post(c, h, f"/api/plans/{batch['batch_key']}/undo")
    assert not await scheduler.run_daily_jobs(tick(0))
    assert not (await get(c, h, "/api/today"))["actions"]
    assert (await scheduler.run_daily_jobs(tick()))["auto_plan"]


async def test_backup_and_account_removal_do_not_transfer_permission(acceptance_client, tmp_path):
    c = acceptance_client
    admin = await register(c, "restore-admin")
    source = await register(c, "previous-owner")
    g = await goal(c, source, "Reusable study plan")
    await task(c, source, g["id"])
    await permit(c, source, g)
    path = tmp_path / "portable.db"
    path.write_bytes(await archive(c, source))
    with closing(sqlite3.connect(path)) as snapshot:
        assert not snapshot.execute("SELECT 1 FROM sqlite_master WHERE name='goal_auto_plans'").fetchone()
        # Even a non-standard archive carrying extra tables cannot authorize scheduling.
        snapshot.execute("CREATE TABLE goal_auto_plans AS SELECT user_id, id goal_id, '2000-01-01' starts_on FROM goals")
        snapshot.commit()
    async with database.SessionLocal() as db:
        uid = await db.scalar(select(GoalAutoPlan.user_id))
    assert (await c.delete(f"/api/auth/users/{uid}", headers=admin)).is_success
    async with database.SessionLocal() as db:
        assert not await db.scalar(select(GoalAutoPlan.goal_id))
    restored = await register(c, "restored-owner")
    await restore(c, restored, path.read_bytes())
    assert (await get(c, restored, "/api/tasks"))[0]["granularity"] == "week"
    assert not await scheduler.run_daily_jobs(tick())
    async with database.SessionLocal() as db:
        assert not await db.scalar(select(GoalAutoPlan.goal_id))


async def test_mcp_cannot_grant_or_partially_execute_a_batch(acceptance_client):
    c = acceptance_client
    h = await register(c, "mcp-view")
    g = await goal(c, h, "Visible but not delegated")
    key = await post(c, h, "/api/tokens", json={"name": "Test integration"})
    integration = {"Authorization": "Bearer " + key["token"]}
    await permit(c, integration, g, status=401)
    request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call"}
    read = {**request, "params": {"name": "list_goals"}}
    assert not (await post(c, integration, "/mcp", json=read))["result"]["isError"]
    grant = {**request, "params": {"name": "set_goal_auto_plan", "arguments": {
        "goal_id": g["id"], "version": g["version"], "enabled": True}}}
    assert (await post(c, integration, "/mcp", json=grant))["result"]["isError"]
    add = {**request, "id": 2, "params": {"name": "add_todo", "arguments": {"title": "Batch item"}}}
    for envelope in ([add, grant], [], "invalid"):
        response = await c.post("/mcp", headers=integration, json=envelope)
        assert response.status_code == 400 and response.json()["error"]["code"] == -32600
    assert not await get(c, h, "/api/actions")
    async with database.SessionLocal() as db:
        assert not await db.scalar(select(GoalAutoPlan.goal_id))


async def test_only_one_weekly_leaf_across_grants_even_on_concurrent_ticks(acceptance_client, monkeypatch):
    c = acceptance_client
    h = await register(c, "weekly-only")
    await task(c, h, None, priority=1)
    await task(c, h, (await goal(c, h, "Manual"))["id"], priority=1)
    first = await goal(c, h, "First")
    second = await goal(c, h, "Second")
    for g in (first, second):
        await permit(c, h, g)
        await task(c, h, g["id"], "year")
        await task(c, h, g["id"], "month")
    assert not await scheduler.run_daily_jobs(tick())
    await task(c, h, first["id"], priority=3)
    winner = await task(c, h, second["id"], priority=2)
    original = await get(c, h, "/api/tasks")

    async def never_call_model(*args):
        pytest.fail("standing permission is local only")

    monkeypatch.setattr(planning, "suggestions_for", never_call_model)
    runs = await asyncio.gather(*(scheduler.run_daily_jobs(tick()) for _ in range(2)))
    assert sum(len(run.get("auto_plan", [])) for run in runs) == 1
    rows = await get(c, h, "/api/actions")
    assert [a["task_id"] for a in rows] == [winner["id"]]
    assert rows[0]["session_only"] and rows[0]["date"] == tick().date().isoformat()
    assert await get(c, h, "/api/tasks") == original
    match = next(g for g in await get(c, h, "/api/goals") if g["id"] == second["id"])
    await permit(c, h, match, False)
    assert await get(c, h, "/api/actions") == rows


async def test_reusable_steps_and_a_full_day_prevent_additions(acceptance_client):
    c = acceptance_client
    h = await register(c, "do-not-stack")
    g = await goal(c, h, "Cooking")
    gid = g["id"]
    await permit(c, h, g)
    await task(c, h, gid)
    sibling = await task(c, h, gid, "month")
    for link, state, day in (({"goal_id": gid}, ActionStatus.done, 1),
                             ({"goal_id": gid}, ActionStatus.open, 3),
                             ({"task_id": sibling["id"]}, ActionStatus.open, 1),
                             ({"task_id": sibling["id"]}, ActionStatus.waiting, 0),
                             ({"task_id": sibling["id"]}, ActionStatus.debt, 0)):
        a = await post(c, h, "/api/actions", json={"title": "Existing", "date": tick(day).date().isoformat(), **link})
        async with database.engine.begin() as conn:
            await conn.execute(update(Action).where(Action.id == a["id"]).values(status=state))
        assert not await scheduler.run_daily_jobs(tick())
        assert (await c.delete(f"/api/actions/{a['id']}", headers=h)).is_success

    for i in range(3):
        a = await post(c, h, "/api/actions", json={"title": f"Handpicked {i}", "date": tick().date().isoformat()})
    assert not await scheduler.run_daily_jobs(tick())
    assert (await c.delete(f"/api/actions/{a['id']}", headers=h)).is_success
    assert (await scheduler.run_daily_jobs(tick()))["auto_plan"]


@pytest.mark.parametrize(("mode", "winner"), [("both", 2), ("month", 1), ("budget", 1), ("expired", 0)])
async def test_auto_order_follows_personal_focus_without_reranking_manual_choices(acceptance_client, mode, winner):
    c = acceptance_client
    h = await register(c, "personal-order")
    today = dt.date.today()
    choices = []
    for priority, name in enumerate(("Default", "Month", "Week"), start=1):
        g = await goal(c, h, name)
        t = await task(c, h, g["id"], priority=priority, estimate_hours=0.25 if name == "Month" else 1)
        choices.append(t["id"])
        granted = await permit(c, h, g)
        if name == "Month":
            response = await c.put("/api/goals/priorities/month", headers=h, json={
                "month": today.replace(day=1).isoformat(), "goal_id": g["id"],
                "previous_goal_id": None, "version": granted["version"]})
            response.raise_for_status()
        if name == "Week" and mode != "month":
            response = await c.put("/api/today/focus", headers=h, json={
                "date": today.isoformat(), "goal_id": g["id"], "outcome_only": True, "outcome": "Submit article"})
            response.raise_for_status()
    async with database.engine.begin() as conn:
        await conn.execute(update(GoalAutoPlan).values(starts_on=today))
    manual = await get(c, h, "/api/today/plan-preview")
    assert [row["task_id"] for row in manual["candidates"]] == choices
    if mode == "budget":
        assert (await c.put("/api/today/budget", headers=h, json={"minutes": 15})).is_success
    assert (await scheduler.run_daily_jobs(tick(40 if mode == "expired" else 0)))["auto_plan"]
    assert [a["task_id"] for a in await get(c, h, "/api/actions")] == [choices[winner]]


@pytest.mark.parametrize("reopen", [True, False])
async def test_confirmed_week_rests_until_reopened_or_next_week(acceptance_client, reopen):
    c = acceptance_client
    h = await register(c, "delivered")
    today = dt.date.today()
    g = await goal(c, h, "Article")
    t = await task(c, h, g["id"])
    await permit(c, h, g)
    async with database.engine.begin() as conn:
        await conn.execute(update(GoalAutoPlan).values(starts_on=today))
    focus = await c.put("/api/today/focus", headers=h, json={
        "date": today.isoformat(), "goal_id": g["id"], "outcome_only": True, "outcome": "Submit article"})
    focus.raise_for_status()
    result = await c.put("/api/today/focus/result", headers=h, json={
        "date": today.isoformat(), "version": focus.json()["version"], "result": "Submitted"})
    result.raise_for_status()
    assert not await scheduler.run_daily_jobs(tick(0))
    assert not await scheduler.run_daily_jobs(tick(6 - today.weekday()))
    assert not await get(c, h, "/api/actions")
    assert (await get(c, h, "/api/today/plan-preview"))["candidates"][0]["task_id"] == t["id"]
    if reopen:
        opened = await c.put("/api/today/focus/result", headers=h, json={
            "date": today.isoformat(), "version": result.json()["version"], "result": None})
        opened.raise_for_status()
    run = tick(0 if reopen else 7 - today.weekday())
    assert (await scheduler.run_daily_jobs(run))["auto_plan"]
    assert [a["task_id"] for a in await get(c, h, "/api/actions")] == [t["id"]]
