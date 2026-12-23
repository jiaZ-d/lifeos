"""v2.0 quick records, workspace, linked resources and retained weekly evidence."""
import datetime as dt

from sqlalchemy import select

from app import db as database
from app.models import Action, GoalSnapshot
from app.services import weekly
from .acceptance import acceptance_client, get, post, register


async def add_notebook(client, auth):
    domain = await post(client, auth, "/api/knowledge/domains", json={"name": "Library"})
    return await post(client, auth, f"/api/knowledge/domains/{domain['id']}/folders", json={"name": "Books"})


async def test_link_private_and_other_account_guards(acceptance_client):
    client = acceptance_client
    auth = await register(client, "link-owner")
    other = await register(client, "link-other")
    goal = await post(client, auth, "/api/goals", json={"title": "Read"})
    gid = goal["id"]
    assert (await get(client, auth, "/api/goals/options"))[0]["id"] == gid
    assert await get(client, other, "/api/goals/options") == []
    url = f"/api/goals/{gid}/materials"
    assert (await client.get(url, headers=other)).status_code == 404
    form = {"categories": ["study"], "content": "Journal", "goal_id": gid, "ai_allowed": False}
    assert (await client.post("/api/entries", headers=other, json=form)).status_code == 404
    private = {**form, "is_private": True, "pin": "812590"}
    assert (await client.post("/api/entries", headers=auth, json=private)).status_code == 422
    await post(client, auth, "/api/auth/pin/setup", json={"pin": private["pin"]})
    hidden = await post(client, auth, "/api/entries", json={**private, "goal_id": None})
    denied = await client.put(f"/api/entries/{hidden['id']}", headers=auth, json={"goal_id": gid, "pin": private["pin"]})
    assert denied.status_code == 422
    folder = await add_notebook(client, other)
    note_data = {"folder_id": folder["id"], "title": "Mine"}
    denied = await client.post("/api/knowledge/notes", headers=other, json={**note_data, "goal_id": gid})
    assert denied.status_code == 404
    note = await post(client, other, "/api/knowledge/notes", json=note_data)
    denied = await client.put(f"/api/knowledge/notes/{note['id']}", headers=other, json={"goal_id": gid})
    assert denied.status_code == 404
    assert not (await get(client, auth, url))["items"]
    form["request_id"] = "b" * 32
    entry = await post(client, auth, "/api/entries", json=form)
    assert entry["goal_id"] == gid and not entry["ai_allowed"]
    assert await get(client, other, f"/api/entries?entry_id={entry['id']}") == []
    conflict = await client.post("/api/entries", headers=auth, json={**form, "goal_id": None})
    assert conflict.status_code == 409
    assert [m["title"] for m in (await get(client, auth, url))["items"]] == ["Journal"]
    assert (await client.put(f"/api/entries/{entry['id']}", headers=auth, json={"goal_id": None})).is_success
    assert not (await get(client, auth, url))["items"]


async def test_materials_backup_remap_delete_and_pagination(acceptance_client):
    client = acceptance_client
    auth = await register(client, "archive-owner")
    recipient = await register(client, "archive-recipient")
    goal = await post(client, auth, "/api/goals", json={"title": "Lessons"})
    gid = goal["id"]
    folder = await add_notebook(client, auth)
    note = await post(client, auth, "/api/knowledge/notes", json={
        "title": "Note", "folder_id": folder["id"], "goal_id": gid, "content_md": "Markdown"})
    path = f"/api/knowledge/notes/{note['id']}"
    for i in range(10):
        await post(client, auth, "/api/entries", json={"categories": ["study"], "title": str(i),
                                                       "tags": ["restore-tag", "notes"], "goal_id": gid})
    url = f"/api/goals/{gid}/materials"
    assert (await get(client, auth, url))["more"]
    assert len((await get(client, auth, url + "?page=2"))["items"]) == 1
    assert (await client.put(path, headers=auth, json={"goal_id": None})).is_success
    assert not (await get(client, auth, url))["more"]
    assert (await client.put(path, headers=auth, json={"goal_id": gid})).is_success
    package = await post(client, auth, "/api/stats/recovery-check")
    assert package["ok"]
    file = package["file"]
    archive = (await client.get("/api/stats/backups/" + file, headers=auth)).content
    await post(client, recipient, "/api/stats/import?conflict=restore", files={"file": (file, archive)})
    copy = (await get(client, recipient, "/api/goals"))[0]
    assert copy["id"] != gid
    assert all(e["goal_id"] == copy["id"] for e in await get(client, recipient, "/api/entries"))
    found = await post(client, recipient, "/api/entries/search", json={"q": "restore-tag"})
    assert len(found["results"]) == 10
    target = f"/api/goals/{copy['id']}/materials"
    linked = (await get(client, recipient, target))["items"] + (await get(client, recipient, target + "?page=2"))["items"]
    assert len(linked) == 11 and sum(i["kind"] == "note" for i in linked) == 1
    assert (await client.delete(f"/api/goals/{gid}", headers=auth)).is_success
    assert (await get(client, auth, path))["goal_id"] is None
    originals = await get(client, auth, "/api/entries")
    assert len(originals) == 10 and all(e["goal_id"] is None for e in originals)
    assert (await get(client, recipient, target))["more"]


async def test_focus_current_owner_active_risk_order_and_no_writes(acceptance_client):
    client = acceptance_client
    auth = await register(client, "focus")
    other = await register(client, "independent")
    today = dt.date.today()
    ids = {}
    for name, offset in [("soon", 5), ("overdue", -1), ("paused", -3), ("later", 30), ("parked", 60)]:
        goal = await post(client, auth, "/api/goals", json={"title": name, "deadline": str(today + dt.timedelta(days=offset))})
        ids[name] = goal["id"]
    await client.put(f"/api/goals/{ids['paused']}", headers=auth, json={"status": "paused"})
    await post(client, auth, "/api/actions", json={"goal_id": ids["overdue"], "title": "Today's work"})
    async with database.SessionLocal() as db:
        db.add(Action(user_id=1, goal_id=ids["parked"], date=today, status="debt", title="Delayed", postpone_count=3))
        await db.commit()
    data = await get(client, auth, "/api/today/focus")
    assert data["risk_count"] == 3 and len(data["active"]) == 4
    assert data["focus"][0]["id"] == ids["overdue"] and data["focus"][0]["scheduled"]
    assert {i["title"] for i in data["focus"]} == {"overdue", "soon", "parked"}
    assert (await get(client, other, "/api/today/focus"))["active"] == []
    async with database.SessionLocal() as db:
        assert not (await db.scalars(select(GoalSnapshot))).all()


async def test_weekly_observation_keeps_original_week_and_paired_errors(acceptance_client):
    client = acceptance_client
    auth = await register(client, "weekly")
    other = await register(client, "weekly-other")
    today = dt.date.today()
    goal = await post(client, auth, "/api/goals", json={"title": "Study", "tracking": "numeric", "target": 100})
    async with database.SessionLocal() as db:
        for n in [1, 2, 3]:
            day = today - dt.timedelta(days=n)
            db.add(Action(user_id=1, goal_id=goal["id"], date=day, title="Study", status="done", minutes=15,
                          actual_minutes=28, done_at=dt.datetime.combine(day, dt.time(10))))
        await db.commit()
    plan = await get(client, auth, "/api/goals/next-week")
    item = plan["suggestions"][0]
    assert item["minutes"] == 28
    body = {"start": plan["start"], "items": [{**item, "minutes": 22, "suggested_minutes": 17}]}
    assert (await client.post("/api/goals/next-week", headers=auth, json=body)).status_code == 409
    body["items"][0]["suggested_minutes"] = 28
    result = await post(client, auth, "/api/goals/next-week", json=body)
    start = dt.date.fromisoformat(plan["start"])
    async with database.SessionLocal() as db:
        action = await db.get(Action, result["created"][0])
        assert action.week_start == start and action.original_minutes == 22
        action.minutes = 14
        action.date = start + dt.timedelta(days=8)
        action.done_at = dt.datetime.combine(action.date, dt.time(10))
        action.status = "done"
        action.actual_minutes = 30
        for i in range(2):
            db.add(Action(user_id=1, title="No timing", date=start, week_start=start, minutes=20,
                          week_base_minutes=20, week_suggested_minutes=20, status="done" if i else "open",
                          done_at=dt.datetime.combine(start, dt.time(12)) if i else None))
        await db.commit()
        data = await weekly.retrospective(db, 1, start + dt.timedelta(days=8), 1)
        assert (data["total"], data["completed"], data["moved"], data["samples"]) == (3, 1, 1, 1)
        assert data["mae"] == {"base": 15, "suggested": 2, "confirmed": 8}
        assert any(i["result"] == "late" for i in data["items"])
        assert (await weekly.retrospective(db, 2, start, 0))["total"] == 0
    url = "/api/goals/weekly-results"
    assert (await get(client, auth, url))["mae"]["confirmed"] is None
    assert (await client.get(url + "?weeks_ago=-1", headers=other)).status_code == 422
    package = await post(client, auth, "/api/stats/recovery-check")
    assert package["ok"]
    name = package["file"]
    archive = (await client.get("/api/stats/backups/" + name, headers=auth)).content
    await post(client, other, "/api/stats/import?conflict=restore", files={"file": (name, archive)})
    async with database.SessionLocal() as db:
        restored = await weekly.retrospective(db, 2, start + dt.timedelta(days=8), 1)
        assert restored["mae"] == data["mae"] and restored["total"] == data["total"]
