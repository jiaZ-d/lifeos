"""Cross-link the same week, then book one explicit next step without copying its history."""
import datetime as dt

from .acceptance import acceptance_client, get, post, register

RESULTS = "/api/goals/weekly-results"
ACTIONS = "/api/actions"


async def test_exact_week_total_and_carry_over_changes_only_the_pending_step(acceptance_client):
    c = acceptance_client
    h = await register(c, "review-carry")
    today = dt.date.today()
    monday = today - dt.timedelta(days=today.weekday())
    endpoint = f"{RESULTS}?week_start={monday}"
    focus = await c.put("/api/today/focus", headers=h, json={
        "date": str(today), "title": "尚待核对", "minutes": 30, "outcome": "交付文档"})
    assert focus.is_success
    other = await post(c, h, ACTIONS, json={"title": "其他投入", "minutes": 15})
    other_id = other["id"]
    await post(c, h, f"{ACTIONS}/{other_id}/complete")
    assert (await c.put(f"{ACTIONS}/{other_id}/actual", headers=h, json={"minutes": 21})).is_success
    summary = await get(c, h, endpoint)
    assert summary["start"] == str(monday) and summary["effort_minutes"] == 21
    assert not summary["intention"]["work"]["effort_minutes"]
    assert summary["weeks_ago"] == 0 and summary["total"] == 0
    future = summary["next_week"]
    step = summary["intention"]["steps"][0]
    assert step["id"] == focus.json()["action_id"] and step["minutes"] == 30
    assert future["start"] == str(monday + dt.timedelta(days=7)) and len(future["days"]) == 7
    assert (await c.get(RESULTS + "?week_start=" + future["start"], headers=h)).status_code == 422
    day = await get(c, h, f"/api/timeline?view=week&date={today}")
    assert day["range"][0] == summary["start"] and day["can_review_week"]
    path = f"{ACTIONS}/{step['id']}"
    fields = {"date": future["start"], "next_week": future["start"], "version": step["version"], "minutes": 20}
    assert (await c.put(path, headers=h, json={**fields, "date": str(today)})).status_code == 409
    saved = await c.put(path, headers=h, json=fields)
    assert saved.is_success and saved.json()["id"] == step["id"]
    assert (await c.put(path, headers=h, json=fields)).status_code == 409
    check = await get(c, h, endpoint)
    assert check["next_week"]["days"][0]["used"] == 20
    assert check["intention"]["steps"][0]["date"] == future["start"]
    assert len((await get(c, h, ACTIONS + "/browse"))["items"]) == 2


async def test_manual_next_step_respects_budget_ownership_and_retry(acceptance_client):
    c = acceptance_client
    h = await register(c, "review-new")
    other = await register(c, "unrelated")
    assert (await c.put("/api/today/budget", headers=h, json={"minutes": 45})).is_success
    goal = await post(c, h, "/api/goals", json={"title": "写作计划"})
    window = (await get(c, h, RESULTS + "?weeks_ago=0"))["next_week"]
    start = window["start"]
    body = {"title": "继续校稿", "request_id": "a" * 32, "date": start, "next_week": start,
            "goal_id": goal["id"], "minutes": 30}
    assert (await c.post(ACTIONS, headers=other, json=body)).status_code == 404
    await post(c, h, ACTIONS, json={"title": "新增安排", "minutes": 20, "date": start})
    assert (await c.post(ACTIONS, headers=h, json=body)).status_code == 409
    body["minutes"] = 25
    new = await post(c, h, ACTIONS, json=body)
    assert (await post(c, h, ACTIONS, json=body))["id"] == new["id"]
    assert new["date"] == start and new["goal_id"] == goal["id"]
    assert (await get(c, h, RESULTS + "?weeks_ago=0"))["next_week"]["days"][0]["used"] == 45
    assert len((await get(c, h, ACTIONS + "/browse"))["items"]) == 2
    assert (await get(c, other, ACTIONS + "/browse"))["total"] == 0
