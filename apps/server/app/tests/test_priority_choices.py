"""Personal choices are independent from task generation and from long-term grants."""
import datetime as dt

from app.services import llm
from .acceptance import acceptance_client, get, post, register


WORKSPACE = "/api/goals/workspace?priorities=true"
MONTH = "/api/goals/priorities/month"
WEEK = "/api/today/focus"


async def test_adopting_projection_does_not_generate_work(acceptance_client, monkeypatch):
    c = acceptance_client
    h = await register(c, "goal-adopter")

    async def no_provider(*args, **kwargs):
        raise AssertionError("Adopting a goal should not generate tasks")

    monkeypatch.setattr(llm, "generate_tasks", no_provider)
    endpoint = "/api/projections/apply-suggestion"
    payload = {"title": "学习写作", "use_personal_data": True}
    for invalid in [1, "true", None]:
        r = await c.post(endpoint, headers=h, json={**payload, "with_tasks": invalid})
        assert r.status_code == 422
    receipt = await post(c, h, endpoint, json=payload)
    assert receipt["tasks_created"] == 0 and not receipt["degraded"]
    data = await get(c, h, WORKSPACE)
    assert [g["id"] for g in data["goals"]] == [receipt["goal"]["id"]]
    assert not data["tasks"] and not data["auto_plan_goal_ids"]
    assert not (await get(c, h, "/api/today"))["actions"]


async def test_month_and_week_choices_do_not_assign_work(acceptance_client):
    c = acceptance_client
    h = await register(c, "my-goals")
    other = await register(c, "their-goals")
    for title in ["跑步", "读书", "绘画", "写作"]:
        await post(c, h, "/api/goals", json={"title": title})
    data = await get(c, h, WORKSPACE)
    month = data["priorities"]["month"]
    recommended = {item["goal_id"] for item in month["items"]}
    first = next(g for g in data["goals"] if g["id"] not in recommended)
    second = next(g for g in data["goals"] if g["id"] in recommended)
    choice = {"goal_id": first["id"], "version": first["version"],
              "month": month["start"], "previous_goal_id": None}
    assert (await c.put(MONTH, headers=other, json=choice)).status_code == 404
    for patch, error in [({"month": "2000-01-01"}, 409), ({"goal_id": True}, 422),
                         ({"version": "expired"}, 409), ({"auto_plan": True}, 422)]:
        assert (await c.put(MONTH, headers=h, json={**choice, **patch})).status_code == error
    assert (await c.put(MONTH, headers=h, json=choice)).is_success
    change = {**choice, "goal_id": second["id"], "version": second["version"]}
    assert (await c.put(MONTH, headers=h, json=change)).status_code == 409
    data = await get(c, h, WORKSPACE)
    assert data["priorities"]["month"]["items"][0]["goal_id"] == first["id"]
    assert data["priorities"]["week"]["items"][0]["goal_id"] == first["id"]
    assert not (await get(c, other, WORKSPACE))["goals"]
    aim = {"date": data["date"], "goal_id": second["id"], "outcome": "交付一份摘要"}
    assert (await c.put(WEEK, headers=h, json=aim)).status_code == 422
    aim["outcome_only"] = True
    for patch in [{"title": "新动作"}, {"minutes": 5}, {"action_id": 3}, {"outcome_only": "true"}]:
        assert (await c.put(WEEK, headers=h, json={**aim, **patch})).status_code == 422
    assert (await c.put(WEEK, headers=other, json=aim)).status_code == 404
    result = await c.put(WEEK, headers=h, json=aim)
    assert result.is_success and result.json()["steps"] == [] and result.json()["action_id"] is None
    assert (await c.put(WEEK, headers=h, json=aim)).status_code == 409
    data = await get(c, h, WORKSPACE)
    assert data["priorities"]["week"]["items"][0]["goal_id"] == second["id"]
    assert data["priorities"]["month"]["items"][0]["goal_id"] == first["id"]
    assert (await c.put(MONTH, headers=h, json={**change, "previous_goal_id": first["id"]})).is_success
    selected = [g for g in (await get(c, h, WORKSPACE))["goals"] if g["priority_month"]]
    assert len(selected) == 1 and selected[0]["id"] == second["id"]
    reset = {**choice, "goal_id": None, "version": selected[0]["version"], "previous_goal_id": second["id"]}
    assert (await c.put(MONTH, headers=h, json=reset)).is_success
    data = await get(c, h, WORKSPACE)
    assert all(g["priority_month"] is None for g in data["goals"])
    assert not data["auto_plan_goal_ids"] and not data["tasks"]
    assert not (await get(c, h, "/api/today"))["actions"]
    finish = {"date": data["date"], "version": result.json()["version"], "result": "已交付到资料库"}
    assert (await c.put(WEEK + "/result", headers=h, json=finish)).is_success
    review = await get(c, h, "/api/goals/weekly-results?weeks_ago=0")
    assert review["intention"]["result"] == finish["result"] and not review["intention"]["steps"]
    assert not (await get(c, h, "/api/actions/browse"))["items"]


async def test_outcome_can_reuse_or_unlink_a_step_without_changing_the_action(acceptance_client):
    c = acceptance_client
    h = await register(c, "choose-later")
    action = await post(c, h, "/api/actions", json={"title": "既有待办", "minutes": 20})
    base = {"date": str(dt.date.today()), "outcome": "核对结果"}
    week = (await c.put(WEEK, headers=h, json={**base, "outcome_only": True})).json()
    step = (await c.put(WEEK, headers=h, json={
        **base, "version": week["version"], "action_id": action["id"]})).json()
    before = await get(c, h, "/api/actions/browse")
    saved = (await c.put(WEEK, headers=h, json={
        **base, "outcome_only": True, "version": step["version"]})).json()
    assert saved["action_id"] == action["id"] and len(saved["steps"]) == 1
    removed = (await c.put(WEEK, headers=h, json={
        **base, "outcome_only": True, "keep_step_ids": [], "version": saved["version"]})).json()
    assert not removed["steps"] and removed["action_id"] is None
    assert before == await get(c, h, "/api/actions/browse")


async def test_month_preference_clears_on_pause_and_already_met_goal_is_not_selected(acceptance_client):
    c = acceptance_client
    h = await register(c, "monthly-pause")
    await post(c, h, "/api/goals", json={"title": "跑步", "tracking": "numeric", "target": 50, "unit": "公里"})
    data = await get(c, h, WORKSPACE)
    goal = data["goals"][0]
    path = "/api/goals/" + str(goal["id"])
    payload = {"goal_id": goal["id"], "month": data["priorities"]["month"]["start"],
               "previous_goal_id": None, "version": goal["version"]}
    assert (await c.put(MONTH, headers=h, json=payload)).is_success
    for patch in [{"status": "paused"}, {"status": "active"}, {"current_value": 50}]:
        assert (await c.put(path, headers=h, json=patch)).is_success
        goal = (await get(c, h, WORKSPACE))["goals"][0]
        assert goal["priority_month"] is None
    assert (await c.put(MONTH, headers=h, json={**payload, "version": goal["version"]})).status_code == 409


async def test_next_week_preselects_two_fresh_goals_at_most_and_preserves_the_rest(acceptance_client):
    c = acceptance_client
    h = await register(c, "weekly-preview")
    goals = [await post(c, h, "/api/goals", json={"title": f"学习第 {i} 章"}) for i in range(5)]
    item = await post(c, h, "/api/actions", json={"title": "继续已有步骤", "goal_id": goals[0]["id"]})
    preview = await get(c, h, "/api/goals/next-week")
    options = preview["suggestions"]
    assert len(options) == 5
    assert sum(s["preselected"] for s in options) == 2
    assert not next(s for s in options if s["goal_id"] == goals[0]["id"])["preselected"]
    assert [a["id"] for a in (await get(c, h, "/api/actions/browse"))["items"]] == [item["id"]]
    # The additional options are still under the user's control.
    chosen = next(s for s in options if not s["preselected"] and s["goal_id"] != goals[0]["id"])
    selected = {k: chosen[k] for k in ["goal_id", "title", "minutes", "date", "task_id"]}
    receipt = await post(c, h, "/api/goals/next-week", json={"start": preview["start"], "items": [selected]})
    assert len(receipt["created"]) == 1
    assert len((await get(c, h, "/api/actions/browse"))["items"]) == 2
