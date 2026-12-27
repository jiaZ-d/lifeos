"""Regression cases from the v2.4 product review, always against isolated accounts."""
import asyncio
import datetime as dt

from .acceptance import acceptance_client, get, post, register


async def update(client, auth, path, **changes):
    r = await client.put(path, headers=auth, json=changes)
    assert r.is_success, r.text
    return r.json()


async def test_session_completion_does_not_finish_the_project(acceptance_client):
    c = acceptance_client
    h = await register(c, "one-session")
    gid = (await post(c, h, "/api/goals", json={"title": "发布阅读报告"}))["id"]
    parent = None
    for level in ("year", "month", "week"):
        parent = (await post(c, h, "/api/tasks", json={
            "goal_id": gid, "granularity": level, "title": level, "parent_task_id": parent, "estimate_hours": 4
        }))["id"]
    created = (await post(c, h, "/api/today/auto-plan"))["created"][0]
    assert created["minutes"] == 30
    aid = created["id"]
    await post(c, h, f"/api/actions/{aid}/complete")
    tasks = await get(c, h, "/api/tasks")
    assert all(t["status"] == "doing" and t["progress"] < 1 for t in tasks)
    assert (await get(c, h, "/api/goals"))[0]["column"] == "doing"
    assert (await get(c, h, "/api/board"))["columns"]["doing"][0]["id"] == parent
    assert (await get(c, h, "/api/today/plan-preview"))["has_tasks"]
    await update(c, h, f"/api/tasks/{parent}", status="done")
    assert (await get(c, h, "/api/goals"))[0]["progress"] == 1
    await update(c, h, f"/api/tasks/{parent}", status="backlog")
    assert not (await get(c, h, "/api/board"))["columns"]["done"]
    assert (await get(c, h, "/api/actions"))[0]["status"] == "done"


async def test_manual_steps_and_explicit_reopen(acceptance_client):
    c = acceptance_client
    h = await register(c, "manual-step")
    t = await post(c, h, "/api/tasks", json={"title": "交稿", "granularity": "week"})
    a = await post(c, h, "/api/actions", json={"task_id": t["id"], "title": "发送定稿"})
    await post(c, h, f"/api/actions/{a['id']}/complete")
    assert (await get(c, h, "/api/board"))["columns"]["done"]
    await update(c, h, f"/api/tasks/{t['id']}", status="backlog")
    assert not (await get(c, h, "/api/board"))["columns"]["done"]
    assert (await get(c, h, "/api/actions"))[0]["status"] == "done"


async def test_retries_are_scoped_to_the_intent_not_title(acceptance_client):
    c = acceptance_client
    h, second = await register(c, "retry-one"), await register(c, "retry-two")
    data = {"request_id": "1" * 32, "title": "校对会议纪要", "minutes": 30}
    first, retry = await asyncio.gather(*(post(c, h, "/api/actions", json=data) for _ in range(2)))
    assert first["id"] == retry["id"]
    assert len(await get(c, h, "/api/actions")) == 1
    conflict = await c.post("/api/actions", headers=h, json={**data, "title": "另一条"})
    assert conflict.status_code == 409
    assert (await post(c, second, "/api/actions", json=data))["id"] != first["id"]
    assert (await post(c, h, "/api/actions", json={**data, "request_id": "2"*32}))["id"] != first["id"]
    await c.delete(f"/api/actions/{first['id']}", headers=h)
    assert (await c.post("/api/actions", headers=h, json=data)).status_code == 409
    assert len(await get(c, h, "/api/actions")) == 1


async def test_same_title_recurring_series_do_not_swallow_each_other(acceptance_client):
    c = acceptance_client
    h = await register(c, "series")
    ids = []
    for name in ("阅读", "跑步"):
        gid = (await post(c, h, "/api/goals", json={"title": name}))["id"]
        ids.append(gid)
        a = await post(c, h, "/api/actions", json={"title": "每天复盘", "goal_id": gid, "recurrence": "daily"})
        await post(c, h, f"/api/actions/{a['id']}/complete")
    tomorrow = dt.date.today() + dt.timedelta(days=1)
    rows = await get(c, h, "/api/actions?date=" + str(tomorrow))
    assert sorted(row["goal_id"] for row in rows) == ids
    await update(c, h, f"/api/actions/{rows[1]['id']}", title="换了名字", date=str(tomorrow + dt.timedelta(days=2)))
    await post(c, h, f"/api/actions/{a['id']}/reopen")
    await post(c, h, f"/api/actions/{a['id']}/complete")
    assert len(await get(c, h, "/api/actions")) == 4


async def test_browse_is_read_only_and_edit_is_versioned(acceptance_client):
    c = acceptance_client
    h, other = await register(c, "browser"), await register(c, "separate")
    tomorrow = str(dt.date.today() + dt.timedelta(days=1))
    await post(c, h, "/api/tasks", json={"title": "不应触发排程", "granularity": "week"})
    a = await post(c, h, "/api/actions", json={"title": "查验%清单", "minutes": 60, "date": tomorrow})
    await post(c, h, "/api/actions", json={"title": "查验A清单"})
    assert (await get(c, other, "/api/actions/browse"))["total"] == 0
    assert (await get(c, h, "/api/actions/browse?q=%25"))["total"] == 1
    result = await get(c, h, "/api/actions/browse?scope=upcoming")
    assert result["total"] == 1 and result["items"][0]["id"] == a["id"]
    assert len(await get(c, h, "/api/actions")) == 2
    path = f"/api/actions/{a['id']}"
    changed = await update(c, h, path, version=a["version"], title="查验清单", date=str(dt.date.today()), minutes=15)
    assert changed["original_date"] == tomorrow and changed["original_minutes"] == 60
    assert changed["version"] != a["version"]
    assert (await c.put(path, headers=h, json={"version": a["version"], "minutes": 45})).status_code == 409
    assert (await c.put(path, headers=other, json={"title": "越权"})).status_code == 404
    assert (await c.put(path, headers=h, json={"title": "   "})).status_code == 422
