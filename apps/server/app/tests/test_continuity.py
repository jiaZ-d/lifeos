"""Real HTTP and SQLite checks for interruptions, waiting and weekly attribution."""
import asyncio
import datetime as dt

from sqlalchemy import text

from .. import db as database
from .acceptance import acceptance_client, get, post, register
from .test_reliability_restore import archive, restore

FOCUS = "/api/today/focus"
WEEK = "/api/goals/weekly-results?weeks_ago=0"
CLOCK = "/api/today/timer"


async def put(c, h, path, **body):
    response = await c.put(path, headers=h, json=body)
    assert response.is_success, response.text
    return response.json()


async def pause(c, h, aid):
    timer = await post(c, h, CLOCK + "/start", json={"action_id": aid})
    return await post(c, h, CLOCK + "/pause", json={"version": timer["version"]})


async def test_partial_resume_same_step_across_days_and_reopen(acceptance_client):
    c = acceptance_client
    h, other = await register(c, "interrupted"), await register(c, "interrupted-copy")
    today = dt.date.today()
    first = await put(c, h, FOCUS, outcome="可交付的阅读报告", title="核对表格", minutes=60, date=str(today))
    aid = first["action_id"]
    path = f"/api/actions/{aid}"
    timer = await pause(c, h, aid)
    body = {"timer_version": timer["version"], "minutes": 20, "remaining": 15, "note": "从第三页继续",
            "resume_on": str(today)}
    assert (await c.post(path + "/sessions", headers=other, json=body)).status_code == 404
    saved, again = await asyncio.gather(*(post(c, h, path + "/sessions", json=body) for _ in range(2)))
    assert saved["replayed"] != again["replayed"]
    for changed in ({"remaining": 2}, {"resume_on": str(today + dt.timedelta(days=1))},
                    {"day": str(today - dt.timedelta(days=1))}, {"note": "另一条提示"}):
        retry = await c.post(path + "/sessions", headers=h, json={**body, **changed})
        assert retry.status_code == 409
    view = await get(c, h, "/api/today")
    assert view["summary"]["done"] == 0 and view["summary"]["actual_minutes"] == 20
    assert not view["timer"] and len(view["actions"]) == 1
    row = view["actions"][0]
    assert row["recorded_minutes"] == 20 and row["resume_note"] == "从第三页继续"
    assert row["actual_minutes"] is None and row["minutes"] == 15 and row["original_minutes"] == 60
    assert (await get(c, h, WEEK))["intention"]["work"]["effort_minutes"] == 20
    second = await post(c, h, "/api/actions", json={"title": "临时插入"})
    interrupt = await pause(c, h, second["id"])
    await post(c, h, CLOCK + "/discard", json={"version": interrupt["version"]})
    # Cross midnight without changing either the machine clock or the configured time zone.
    async with database.engine.begin() as conn:
        await conn.execute(text("UPDATE work_sessions SET day=:yesterday WHERE action_id=:aid"),
                           {"yesterday": str(today - dt.timedelta(days=1)), "aid": aid})
    timer = await pause(c, h, aid)
    done = await post(c, h, path + "/finish-timer", json={"version": timer["version"], "minutes": 15})
    assert done["actual_minutes"] == 35 and done["status"] == "done"
    view = await get(c, h, "/api/today")
    assert view["summary"]["done"] == 1 and view["summary"]["actual_minutes"] == 15
    work = (await get(c, h, WEEK))["intention"]["work"]
    assert work["completed"] == 1 and work["actual_minutes"] == 35
    assert work["effort_minutes"] == (15 if today.weekday() == 0 else 35)
    history = await get(c, h, path + "/sessions")
    assert [s["minutes"] for s in history["items"]] == [20, 15]
    assert (await c.get(path + "/sessions", headers=other)).status_code == 404
    reopened = await post(c, h, path + "/reopen")
    assert reopened["actual_minutes"] is None and reopened["recorded_minutes"] == 35
    assert (await post(c, h, path + "/complete"))["actual_minutes"] == 35
    await restore(c, other, await archive(c, h))
    copy = (await get(c, other, FOCUS))["intention"]["action_id"]
    assert copy != aid
    copied = await get(c, other, f"/api/actions/{copy}/sessions")
    assert [x["minutes"] for x in copied["items"]] == [20, 15]
    change = f"/api/actions/{copy}/sessions/{copied['items'][0]['id']}"
    await put(c, other, change, minutes=18, version=copied["version"])
    assert (await c.put(change, headers=other, json={"minutes": 10, "version": copied["version"]})).status_code == 409
    assert (await get(c, other, WEEK))["intention"]["work"]["actual_minutes"] == 33
    assert (await get(c, h, WEEK))["intention"]["work"]["actual_minutes"] == 35
    assert (await post(c, other, "/api/stats/recovery-check"))["ok"]


async def test_waiting_does_not_rollover_or_double_book(acceptance_client):
    c = acceptance_client
    h = await register(c, "waiting")
    today = dt.date.today()
    task = await post(c, h, "/api/tasks", json={"granularity": "week", "title": "准备清单"})
    a = await post(c, h, "/api/actions", json={"task_id": task["id"], "title": "等同事提供数据", "minutes": 45})
    path = f"/api/actions/{a['id']}"
    timer = await pause(c, h, a["id"])
    check = str(today + dt.timedelta(days=1))
    body = {"version": a["version"], "check_on": check, "reason": "等回信"}
    assert (await c.post(path + "/wait", headers=h, json=body)).status_code == 409
    await post(c, h, CLOCK + "/discard", json={"version": timer["version"]})
    body["version"] = (await get(c, h, "/api/actions"))[0]["version"]
    await post(c, h, path + "/wait", json=body)
    assert not (await get(c, h, "/api/today"))["waiting_due"]
    # Waiting is visible in its own list. It cannot depress the current schedule's completion rate.
    daily = await post(c, h, "/api/llm/daily-summary", json={})
    assert daily["todos"]["total"] == 0 and "等回信" not in daily["summary"]
    assert (await get(c, h, "/api/stats/trend?days=1"))["summary"]["planned"] == 0
    async with database.engine.begin() as conn:
        await conn.execute(text("UPDATE actions SET date=:past,check_on=:today WHERE id=:aid"),
                           {"past": str(today - dt.timedelta(days=8)), "today": str(today), "aid": a["id"]})
    view = await get(c, h, "/api/today")
    assert view["budget"]["used"] == 0 and not view["actions"]
    assert view["waiting_due"][0]["wait_reason"] == "等回信"
    assert not (await get(c, h, "/api/today/plan-preview"))["candidates"]
    row = (await get(c, h, "/api/actions/browse?scope=waiting"))["items"][0]
    assert row["postpone_count"] == 0 and row["status"] == "waiting"
    assert (await c.post(path + "/complete", headers=h)).status_code == 409
    assert (await c.post(path + "/resume", headers=h, json={"date": str(today), "version": a["version"]})).status_code == 409
    await post(c, h, path + "/resume", json={"date": str(today), "version": row["version"]})
    view = await get(c, h, "/api/today")
    assert not view["waiting_due"] and view["actions"][0]["id"] == a["id"]
    assert view["actions"][0]["postpone_count"] == 0 and view["budget"]["used"] == 45


async def test_outcome_collects_explicit_steps_without_unrelated_work(acceptance_client):
    c = acceptance_client
    h, other = await register(c, "several-steps"), await register(c, "steps-restored")
    today = str(dt.date.today())
    gid = (await post(c, h, "/api/goals", json={"title": "自我提升"}))["id"]
    version = None
    ids = []
    for title, minutes in (("读论文", 20), ("写摘要", 15), ("无关活动", 40)):
        a = await post(c, h, "/api/actions", json={"goal_id": gid, "title": title})
        aid = a["id"]
        if title != "无关活动":
            ids.append(aid)
            step = await put(c, h, FOCUS, date=today, outcome="读书报告", action_id=aid, goal_id=gid, version=version)
            version = step["version"]
        await post(c, h, f"/api/actions/{aid}/complete")
        await put(c, h, f"/api/actions/{aid}/actual", minutes=minutes)
    intention = (await get(c, h, WEEK))["intention"]
    assert [s["id"] for s in intention["steps"]] == ids
    assert intention["work"]["selected"]["completed"] == 2
    assert intention["work"]["effort_minutes"] == 35
    assert intention["work"]["actual_minutes"] == 75
    await restore(c, other, await archive(c, h))
    copied = (await get(c, other, WEEK))["intention"]
    assert [s["title"] for s in copied["steps"]] == ["读论文", "写摘要"]
    assert copied["work"]["effort_minutes"] == 35 and copied["work"]["selected"]["completed"] == 2
    req = {"date": today, "title": "新行动", "outcome": "调整后的成果", "version": version, "goal_id": gid}
    invalid = await c.put(FOCUS, headers=h, json={**req, "keep_step_ids": [aid]})
    assert invalid.status_code in (409, 422)
    await put(c, h, FOCUS, **req, keep_step_ids=[ids[1]])
    work = (await get(c, h, WEEK))["intention"]["work"]
    assert work["effort_minutes"] == 15 and work["selected"]["completed"] == 1
    assert (await get(c, other, WEEK))["intention"]["work"]["effort_minutes"] == 35
