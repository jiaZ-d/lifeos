import asyncio
import datetime as dt
import json

import pytest

from app import db as database
from app.models import Action, GoalSnapshot, WeekFocus
from app.services import llm, reviews
from .acceptance import acceptance_client, get, post, register


async def test_scope_review_facts_and_references(acceptance_client, monkeypatch):
    client = acceptance_client
    auth = await register(client, "review-sources")
    other = await register(client, "review-foreign")
    goal = await post(client, auth, "/api/goals", json={"title": "提交报告"})
    path = f"/api/goals/{goal['id']}/review"
    saved = []
    for content, categories, allow in [
            ("甲：已核对书目", ["study"], True), ("乙：未勾选", ["study"], True),
            ("丙：拒绝授权", ["study"], False), ("丁：分类未授权", ["study", "social"], True)]:
        saved.append(await post(client, auth, "/api/entries", json={
            "goal_id": goal["id"], "content": content, "categories": categories, "ai_allowed": allow}))
    await post(client, auth, "/api/entries", json={"content": "戊：未关联", "categories": ["work"]})
    await post(client, auth, "/api/auth/pin/setup", json={"pin": "315926"})
    private = await post(client, auth, "/api/entries", json={"content": "己：私密", "categories": ["study"],
                                                              "is_private": True, "pin": "315926"})
    foreign = await post(client, other, "/api/entries", json={"content": "庚：他人", "categories": ["work"]})
    task = await post(client, auth, "/api/tasks", json={"goal_id": goal["id"], "title": "核查", "granularity": "week"})
    for relation in ({"task_id": task["id"]}, {"goal_id": goal["id"]}, {}):
        action = await post(client, auth, "/api/actions", json={**relation, "title": "不发送的明细", "minutes": 55})
        url = f"/api/actions/{action['id']}"
        await post(client, auth, url + "/complete")
        if not relation.get("goal_id"):
            assert (await client.put(url + "/actual", headers=auth, json={"minutes": 28})).is_success

    # Keep the plan active so the user can request a suggestion.
    await post(client, auth, "/api/tasks", json={"goal_id": goal["id"], "title": "提交", "granularity": "week"})
    local = await post(client, auth, path)
    proof = local["evidence"]
    assert proof["facts"]["completed"] == 2 and proof["facts"]["timed"] == 1
    assert proof["facts"]["actual_minutes"] == 28 and proof["facts"]["progress_change"] is None
    assert len(proof["examples"]) == 2 and {e["id"] for e in proof["entries"]} == {e["id"] for e in saved[:2]}
    entry = next(e for e in proof["entries"] if e["id"] == saved[0]["id"])
    selected = {"id": entry["id"], "version": entry["version"]}
    calls = []

    async def model(messages, force_json):
        calls.append(messages[1]["content"])
        return '{"action":"核对书目并列出差异","references":["R1"]}'

    monkeypatch.setattr(llm, "_call_glm", model)
    for forbidden in (private, foreign, *saved[2:]):
        bad = {"entries": [{**selected, "id": forbidden["id"]}]}
        assert (await client.post(path + "?ai=true", headers=auth, json=bad)).status_code == 409
    assert calls == []
    result = await post(client, auth, path + "?ai=true", json={"entries": [selected]})
    assert result["cited_ids"] == result["selected_ids"] == [entry["id"]]
    assert len(calls) == 1 and "已核对书目" in calls[0]
    assert json.loads(calls[0])["records"][0]["ref"] == "R1"
    assert "plan_version" not in json.loads(calls[0])
    assert all(word not in calls[0] for word in ("乙：", "丙：", "丁：", "戊：", "己：", "庚：", "不发送的明细"))
    await client.put("/api/entries/" + str(entry["id"]), headers=auth, json={"ai_allowed": False})
    stale = await client.post(path + "?ai=true", headers=auth, json={"entries": [selected]})
    assert stale.status_code == 409 and len(calls) == 1
    result = await post(client, auth, path + "?ai=true")
    assert result["cited_ids"] == [] and "已核对书目" not in calls[-1]


async def test_untrusted_reference_falls_back_to_same_local_numbers(acceptance_client, monkeypatch):
    client = acceptance_client
    auth = await register(client, "reference-missing")
    goal = await post(client, auth, "/api/goals", json={"title": "提交报告"})
    await post(client, auth, "/api/entries", json={"goal_id": goal["id"], "content": "甲", "categories": ["study"]})
    path = f"/api/goals/{goal['id']}/review"
    local = await post(client, auth, path)
    entry = local["evidence"]["entries"][0]

    async def hallucination(messages, force_json):
        return '{"action":"不应采用","references":["R99"]}'

    monkeypatch.setattr(llm, "_call_glm", hallucination)
    result = await post(client, auth, path + "?ai=true", json={"entries": [
        {"id": entry["id"], "version": entry["version"]}]})
    assert result["source"] == "local" and not result["cited_ids"]
    assert result["evidence"]["facts"] == local["evidence"]["facts"]
    assert result["evidence"]["facts"]["actual_minutes"] is None


async def test_weekly_focus_atomic_new_account_existing_step_and_restore(acceptance_client):
    client = acceptance_client
    auth = await register(client, "focus-week")
    other = await register(client, "focus-replay")
    path = "/api/today/focus"
    today = str(dt.date.today())
    new = {"date": today, "outcome": "借阅报告交付", "title": "核对书目", "minutes": 25}
    both = await asyncio.gather(*(client.put(path, headers=auth, json=new) for _ in range(2)))
    assert sorted(r.status_code for r in both) == [200, 409]
    focus = (await get(client, auth, path))["intention"]
    actions = await get(client, auth, "/api/actions")
    assert len(actions) == 1 and focus["action_id"] == actions[0]["id"]
    assert not await get(client, auth, "/api/goals")
    assert not (await get(client, other, path))["intention"]
    goal = await post(client, auth, "/api/goals", json={"title": "图书统计"})
    action = await post(client, auth, "/api/actions", json={"goal_id": goal["id"], "title": "提交报告"})
    existing = {"date": today, "outcome": "统计报告", "action_id": action["id"], "version": focus["version"]}
    assert (await client.put(path, headers=auth, json=existing)).status_code == 409
    existing["goal_id"] = goal["id"]
    assert (await client.put(path, headers=other, json={**existing, "version": None})).status_code == 404
    response = await client.put(path, headers=auth, json=existing)
    assert response.is_success
    focus = response.json()
    assert focus["action_id"] == action["id"]
    assert len(await get(client, auth, "/api/actions")) == 2
    await post(client, auth, f"/api/actions/{action['id']}/complete")
    assert not (await get(client, auth, path))["intention"]["result"]
    finish = {"date": today, "version": focus["version"], "result": "统计表已存档"}
    assert (await client.put(path + "/result", headers=auth, json=finish)).is_success
    week = await get(client, auth, "/api/goals/weekly-results?weeks_ago=0")
    assert week["intention"]["result"] == finish["result"]
    work = week["intention"]["work"]
    assert work["step"] == action["title"] and work["completed"] == 1 and work["actual_minutes"] is None
    assert not work["timed"] and work["progress"]["comparison_gap"] == "缺少上周同日快照"
    assert (await get(client, auth, "/api/goals/weekly-results?weeks_ago=1"))["intention"] is None
    backup = await post(client, auth, "/api/stats/recovery-check")
    assert backup["ok"]
    package = (await client.get("/api/stats/backups/" + backup["file"], headers=auth)).content
    await post(client, other, "/api/stats/import?conflict=restore", files={"file": ("copy.db", package)})
    copied = (await get(client, other, path))["intention"]
    assert copied["goal_id"] != goal["id"] and copied["action_id"] != action["id"]
    assert copied["goal_id"] == (await get(client, other, "/api/goals"))[0]["id"]
    assert copied["result"] == finish["result"]


@pytest.mark.parametrize("response", ["success", "invalid", "offline"])
async def test_revoked_mid_request_stops_retries_and_hides_sources(acceptance_client, monkeypatch, response):
    client = acceptance_client
    auth = await register(client, "revoke-in-flight")
    goal = await post(client, auth, "/api/goals", json={"title": "整理笔记"})
    path = f"/api/goals/{goal['id']}/review"
    entry = await post(client, auth, "/api/entries", json={
        "content": "仅本次可用摘录", "goal_id": goal["id"], "categories": ["study"], "ai_allowed": True})
    local = await post(client, auth, path)
    source = local["evidence"]["entries"][0]
    calls = []

    async def revoke(messages, force_json):
        calls.append(messages[1]["content"])
        changed = await client.put(f"/api/entries/{entry['id']}", headers=auth, json={"ai_allowed": False})
        assert changed.is_success
        if response == "offline":
            raise llm.LLMUnavailable("offline")
        if response == "invalid":
            return "{"
        return '{"action":"旧建议","references":["R1"]}'

    monkeypatch.setattr(llm, "_call_glm", revoke)
    monkeypatch.setattr(llm, "_API_KEY", "test-only")
    stale = await client.post(path + "?ai=true", headers=auth, json={"entries": [
        {"id": source["id"], "version": source["version"]}]})
    assert len(calls) == 1 and "仅本次可用摘录" in calls[0]
    assert stale.status_code == 409 and "仅本次可用摘录" not in stale.text and "旧建议" not in stale.text
    assert (await post(client, auth, path))["evidence"]["entries"] == []


async def test_weekly_work_and_exact_comparison_do_not_rewrite_the_past(acceptance_client):
    client = acceptance_client
    auth = await register(client, "delivery-proof")
    other = await register(client, "delivery-elsewhere")
    uid = (await get(client, auth, "/api/auth/me"))["user_id"]
    goal = await post(client, auth, "/api/goals", json={"title": "读书", "tracking": "numeric",
                                                       "target": 200, "unit": "页", "current_value": 180})
    today = dt.date.today()
    end = today - dt.timedelta(days=today.weekday() + 1)
    start, prior = end - dt.timedelta(days=6), end - dt.timedelta(days=7)
    path = "/api/goals/weekly-results?weeks_ago=1"
    fields = {"user_id": uid, "goal_id": goal["id"]}
    plan = {"tracking": "numeric", "target": 100, "unit": "页", "deadline": str(today)}
    async with database.SessionLocal() as db:
        def done(title, day, minutes, **values):
            return Action(**fields, date=day, status="done", title=title, minutes=minutes,
                          done_at=dt.datetime.combine(day, dt.time(12)), **values)
        step = done("读第二章", end, 30, actual_minutes=26, postpone_count=2)
        db.add_all([step, done("读第一章", start, 10), done("跨周完成", end + dt.timedelta(days=1),
                                                        20, actual_minutes=20)])
        await db.flush()
        db.add(WeekFocus(**fields, week_start=start, outcome="阅读两章", action_id=step.id, focus_date=end))
        db.add(GoalSnapshot(**fields, day=prior, actual=10, expected=30, plan=plan))
        await db.commit()
        week = await get(client, auth, path)
        assert week["total"] == 0 and not week["intention"]["result"]
        work = week["intention"]["work"]
        assert work["completed"] == 2 and work["timed"] == work["postponed"] == work["paired"] == 1
        assert work["planned"] == 30 and work["actual_minutes"] == work["measured"] == 26
        assert work["progress"]["comparison_gap"] == "缺少周末快照"
        final = GoalSnapshot(**fields, day=end, actual=40, expected=50, plan=plan)
        db.add(final)
        await db.commit()
        comparison = (await get(client, auth, path))["intention"]["work"]["progress"]
        assert comparison == {"comparison_gap": None, "progress_change": 30.0, "gap_change": 10.0}
        assert not (await get(client, other, path))["intention"]
        final.plan = {**plan, "target": 180}
        await db.commit()
        changed = (await get(client, auth, path))["intention"]["work"]["progress"]
        assert changed["comparison_gap"] and changed["progress_change"] is changed["gap_change"] is None


async def test_work_version_survives_restore_but_rejects_same_count_replacement(acceptance_client):
    client = acceptance_client
    auth = await register(client, "version-check")
    other = await register(client, "version-copy")
    uid = (await get(client, auth, "/api/auth/me"))["user_id"]
    gid = (await post(client, auth, "/api/goals", json={"title": "报告"}))["id"]
    task = await post(client, auth, "/api/tasks", json={"goal_id": gid, "title": "核对", "granularity": "week"})
    action = await post(client, auth, "/api/actions", json={"task_id": task["id"], "title": "核对 20 行"})
    path = f"/api/goals/{gid}/review"
    initial = (await post(client, auth, path))["goal"]
    first = initial["plan_version"]
    assert first
    async with database.SessionLocal() as db:
        db.add(GoalSnapshot(user_id=uid, goal_id=gid, day=dt.date.today() - dt.timedelta(days=7),
                            actual=0, plan=reviews.plan_fields(initial)))
        await db.commit()
    url = f"/api/actions/{action['id']}"
    assert (await client.put(url, headers=auth, json={"minutes": 20})).is_success
    await post(client, auth, url + "/complete")
    assert (await client.put(url + "/actual", headers=auth, json={"minutes": 18})).is_success
    result = await post(client, auth, path)
    assert result["goal"]["plan_version"] == first and result["evidence"]["facts"]["progress_change"] == 100
    recovery = await post(client, auth, "/api/stats/export")
    package = (await client.get("/api/stats/backups/" + recovery["file"], headers=auth)).content
    await post(client, other, "/api/stats/import?conflict=restore", files={"file": ("copy.db", package)})
    copied = (await get(client, other, "/api/goals"))[0]
    assert copied["id"] != gid and copied["plan_version"] == first
    assert (await client.put(url, headers=auth, json={"title": "核对全部"})).is_success
    changed = await post(client, auth, path)
    assert changed["evidence"]["facts"]["progress_change"] is None
    assert "已替换" in changed["evidence"]["facts"]["comparison_gap"]
    assert (await client.put(url, headers=auth, json={"title": "核对 20 行"})).is_success
    assert (await client.put(f"/api/tasks/{task['id']}", headers=auth, json={"title": "校验另一张表"})).is_success
    summary = (await get(client, auth, "/api/goals/review-week"))[str(gid)]
    assert "已替换" in summary["comparison_gap"] and summary["observations_changed"]
