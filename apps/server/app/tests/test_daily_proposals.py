"""Daily scheduling is a reversible user decision, even if the response is lost."""
import asyncio

from ..services import llm
from .acceptance import acceptance_client, get, post, register

URL = "/api/today/plan-preview"


def choice(draft, n=0, **edit):
    row = draft["items"][n]
    return {"position": n, "title": row["title"], "minutes": row["minutes"], **edit}


async def setup(c, name):
    h = await register(c, name)
    gid = (await post(c, h, "/api/goals", json={"title": "本月读书"}))["id"]
    for title in ("完成初稿", "核对引文"):
        await post(c, h, "/api/tasks", json={"granularity": "week", "goal_id": gid, "title": title})
    return h, f"/api/goals/{gid}"


async def test_local_preview_edited_commit_retry_and_selective_undo(acceptance_client, monkeypatch):
    c = acceptance_client
    h, _ = await setup(c, "local-plan")
    other = await register(c, "someone-else")

    async def forbidden(*args):
        raise AssertionError("No implicit AI call on preview or confirmation")
    monkeypatch.setattr(llm, "generate_actions", forbidden)
    draft = await get(c, h, URL)
    assert draft["items"][0]["title"] == "推进：完成初稿"
    request = {"ticket": draft["ticket"], "items": [
        choice(draft, title="写出第一段", minutes=15), choice(draft, 1)]}
    assert not (await get(c, h, "/api/actions/browse"))["items"]
    assert (await c.post(URL + "/confirm", headers=other, json=request)).status_code == 404
    assert (await c.post("/api/plans/confirm", headers=h, json=request)).status_code == 422
    first, second = await asyncio.gather(*(post(c, h, URL + "/confirm", json=request) for _ in range(2)))
    assert first["created"] == 2 and first["replayed"] != second["replayed"]
    assert first["batch_key"] == second["batch_key"] == draft["batch_key"]
    assert (await get(c, h, "/api/plans/history?adjustments=true"))["items"][0]["kind"] == "schedule"
    assert not (await get(c, h, "/api/plans/history"))["items"]
    rows = (await get(c, h, "/api/actions/browse"))["items"]
    assert len(rows) == 2 and all(a["session_only"] for a in rows)
    modified = next(a for a in rows if a["title"] == "写出第一段")
    assert modified["minutes"] == 15
    assert (await c.put(f"/api/actions/{modified['id']}", headers=h, json={"minutes": 18})).is_success
    undone = await post(c, h, f"/api/plans/{first['batch_key']}/undo")
    assert undone["undo"]["removed"] == [1] and undone["undo"]["kept"][0]["position"] == 0
    assert (await post(c, h, URL + "/confirm", json=request))["undone_at"]
    assert (await get(c, h, "/api/actions/browse"))["total"] == 1


async def test_stale_preview_never_changes_today_or_ignores_pause(acceptance_client):
    c = acceptance_client
    h, goal_url = await setup(c, "stale-plan")
    version = (await get(c, h, "/api/goals"))[0]["version"]
    draft = await get(c, h, URL)
    req = {"ticket": draft["ticket"], "items": [choice(draft)]}
    assert (await c.put(goal_url, headers=h, json={"version": version, "status": "paused"})).is_success
    assert (await c.put(goal_url, headers=h, json={"version": version, "title": "过期编辑"})).status_code == 409
    assert not (await get(c, h, URL))["candidates"]
    assert not (await post(c, h, "/api/today/auto-plan"))["created"]
    assert (await c.post(URL + "/confirm", headers=h, json=req)).status_code == 409
    paused = (await get(c, h, "/api/goals"))[0]
    assert paused["title"] == "本月读书" and paused["status"] == "paused"
    assert (await c.put(goal_url, headers=h, json={"version": paused["version"], "status": "active"})).is_success
    assert (await c.post(URL + "/confirm", headers=h, json=req)).status_code == 409
    draft = await get(c, h, URL)
    req = {"ticket": draft["ticket"], "items": [choice(draft)]}
    assert (await c.put("/api/today/budget", headers=h, json={"minutes": 40})).is_success
    assert (await c.post(URL + "/confirm", headers=h, json=req)).status_code == 409
    draft = await get(c, h, URL)
    for items in ([choice(draft, minutes=41)], [choice(draft)] * 2, [choice(draft, title="   ")],
                  [choice(draft, position=8)], [choice(draft, task_id=99)]):
        invalid = {"ticket": draft["ticket"], "items": items}
        assert (await c.post(URL + "/confirm", headers=h, json=invalid)).status_code == 422
    assert not (await get(c, h, "/api/actions/browse"))["items"]
    assert (await post(c, h, URL + "/confirm", json={
        "ticket": draft["ticket"], "items": [choice(draft)]}))["created"] == 1


async def test_explicit_suggestions_freeze_the_seen_result(acceptance_client, monkeypatch):
    c = acceptance_client
    h, _ = await setup(c, "suggest-plan")
    sent = []

    async def generate(db, title, context):
        sent.append(title)
        return [{"title": "写下两段" if len(sent) == 1 else "对照页码", "minutes": 15}]
    monkeypatch.setattr(llm, "generate_actions", generate)
    draft = await get(c, h, URL)
    assert not sent
    suggestion = await post(c, h, URL + "/suggest", json={"ticket": draft["ticket"]})
    assert sent == ["完成初稿", "核对引文"] and suggestion["origin"] == "ai"
    assert not (await get(c, h, "/api/actions/browse"))["items"]
    assert suggestion["items"][0]["title"] == "写下两段"
    batch = await post(c, h, URL + "/confirm", json={
        "ticket": suggestion["ticket"], "items": [choice(suggestion)]})
    assert len(sent) == 2 and batch["created"] == 1
    assert (await get(c, h, "/api/actions/browse"))["items"][0]["title"] == "写下两段"
    assert (await get(c, h, "/api/today"))["summary"]["total"] == 1
    await post(c, h, f"/api/plans/{batch['batch_key']}/undo")
    assert not (await get(c, h, "/api/today"))["actions"]
    assert len((await get(c, h, URL))["candidates"]) == 2
