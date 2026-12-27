import asyncio
import datetime as dt

from app.services import timers
from .acceptance import acceptance_client, get, post, register


async def test_single_clock_pause_reopen_finish_and_discard(acceptance_client, monkeypatch):
    client = acceptance_client
    owner = await register(client, "timer-owner")
    other = await register(client, "timer-other")
    timer = "/api/today/timer"
    now = [1766690000000]
    monkeypatch.setattr(timers, "now_ms", lambda: now[0])
    actions = [await post(client, owner, "/api/actions", json={"title": t, "recurrence": "daily"})
               for t in ("练习", "整理")]
    bodies = [{"action_id": a["id"]} for a in actions]
    assert (await client.post(timer + "/start", headers=other, json=bodies[0])).status_code == 404
    results = await asyncio.gather(*(client.post(timer + "/start", headers=owner, json=body) for body in bodies))
    assert sorted(r.status_code for r in results) == [200, 409]
    first = await get(client, owner, timer)
    url = "/api/actions/" + str(first["action_id"])
    assert first["running"] and first["elapsed_ms"] == 0
    assert await get(client, other, timer) is None
    assert (await client.post(url + "/complete", headers=owner)).status_code == 409
    assert (await client.delete(url, headers=owner)).status_code == 409
    now[0] += 83000
    paused = await post(client, owner, timer + "/pause", json={"version": first["version"]})
    now[0] += 20000
    assert not paused["running"] and (await get(client, owner, timer))["elapsed_ms"] == 83000
    assert (await client.post(timer + "/discard", headers=owner, json={"version": first["version"]})).status_code == 409
    resumed = await post(client, owner, timer + "/resume", json={"version": paused["version"]})
    now[0] += 30000
    assert (await get(client, owner, "/api/today"))["timer"]["elapsed_ms"] == 113000
    final = await post(client, owner, timer + "/pause", json={"version": resumed["version"]})
    payload = {"minutes": 4, "version": final["version"]}
    done = await post(client, owner, url + "/finish-timer", json=payload)
    assert done["status"] == "done" and done["actual_minutes"] == 4
    assert (await client.post(url + "/finish-timer", headers=owner, json=payload)).status_code == 409
    assert await get(client, owner, timer) is None
    assert len(await get(client, owner, "/api/actions")) == 3
    assert (await get(client, owner, "/api/growth"))["points"] == 10
    remaining = next(body for body in bodies if body["action_id"] != done["id"])
    again = await post(client, owner, timer + "/start", json=remaining)
    await post(client, owner, timer + "/discard", json={"version": again["version"]})
    assert not (await get(client, owner, timer))


async def test_timer_backup_frozen_and_remapped(acceptance_client):
    client = acceptance_client
    owner = await register(client, "timer-bak")
    other = await register(client, "timer-copy")
    root = "/api/today/timer"
    action = await post(client, owner, "/api/actions", json={"title": "写草稿", "minutes": 30})
    started = await post(client, owner, root + "/start", json={"action_id": action["id"]})
    plan = await post(client, owner, "/api/today/adjust/preview", json={
        "date": str(dt.date.today()), "remaining": 0, "tomorrow_limit": 60})
    assert not plan["can_confirm"] and "计时" in plan["items"][0]["fixed"]
    backup = await post(client, owner, "/api/stats/recovery-check")
    assert backup["ok"]
    package = (await client.get("/api/stats/backups/" + backup["file"], headers=owner)).content
    await post(client, other, "/api/stats/import?conflict=restore", files={"file": ("copy.db", package)})
    recovered = await get(client, other, root)
    assert recovered["version"] != started["version"] and recovered["action_id"] != started["action_id"]
    assert not recovered["running"] and recovered["elapsed_ms"] >= 0
    assert (await get(client, owner, root))["running"]
