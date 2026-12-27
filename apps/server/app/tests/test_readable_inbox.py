import asyncio
import csv
import datetime as dt
import io
import sqlite3
from contextlib import closing
import zipfile

from sqlalchemy import text, update

from app import db as database
from app.models import Entry
from app.services.backup import V3_TABLES
from .acceptance import acceptance_client, get, post, register
from .test_workspace import add_notebook


async def test_goal_portability_filters_sources_and_secrets(acceptance_client):
    client = acceptance_client
    owner = await register(client, "export-owner")
    other = await register(client, "export-other")
    goal = await post(client, owner, "/api/goals", json={"title": "读书计划", "description": "提交报告"})
    ref = {"goal_id": goal["id"]}
    task = await post(client, owner, "/api/tasks", json={**ref, "title": "=2+2", "granularity": "week"})
    action = await post(client, owner, "/api/actions", json={"task_id": task["id"], "title": "校对", "minutes": 15})
    await post(client, owner, f"/api/actions/{action['id']}/complete")
    await client.put(f"/api/actions/{action['id']}/actual", headers=owner, json={"minutes": 28})
    await post(client, owner, "/api/actions", json={"title": "无关待办"})
    await post(client, other, "/api/actions", json={"title": "他人待办"})
    entry = await post(client, owner, "/api/entries", json={
        **ref, "categories": ["study"], "content": '普通学习记录，用的是lfp_ChineseSample。{"api_key":"hidden-key"}', "ai_allowed": False})
    await post(client, owner, f"/api/entries/{entry['id']}/attachments",
               files={"file": ("book.txt", b"binary-contents", "text/plain")})
    await post(client, owner, "/api/entries", json={"categories": ["study"], "content": "其他资料"})
    await post(client, owner, "/api/auth/pin/setup", json={"pin": "123456"})
    private = await post(client, owner, "/api/entries", json={"categories": ["study"], "content": "不应出现",
                                                           "is_private": True, "pin": "123456"})
    async with database.SessionLocal() as db:
        await db.execute(update(Entry).where(Entry.id == private["id"]).values(
            goal_id=goal["id"], title="错误关联的私密记录"))
        await db.commit()
    folder = await add_notebook(client, owner)
    uid = (await get(client, owner, "/api/auth/me"))["user_id"]
    await post(client, owner, "/api/knowledge/notes", json={
        **ref, "title": "../阅读笔记", "folder_id": folder["id"],
        "content_md": f"中文笔记\n\n![封面](/api/knowledge/images/{uid}/cover.png?token=abc)\nlfp_FakeSecret99"})
    await post(client, owner, f"/api/goals/{goal['id']}/review")
    url = f"/api/goals/{goal['id']}/export"
    assert (await client.get(url, headers=other)).status_code == 404
    assert (await client.get(url)).status_code == 401
    response = await client.get(url, headers=owner)
    assert response.status_code == 200 and "no-store" in response.headers["cache-control"]
    with zipfile.ZipFile(io.BytesIO(response.content)) as z:
        assert not z.testzip()
        assert all(name.endswith((".md", ".csv")) and ".." not in name for name in z.namelist())
        docs = {name: z.read(name).decode("utf-8-sig") for name in z.namelist()}
    assert "读书计划" in docs["目标.md"] and "提交报告" in docs["目标.md"]
    assert "cover.png" in docs["附件索引.csv"] and "book.txt" in docs["附件索引.csv"]
    assert "'=2+2" in docs["任务.csv"]
    actions = list(csv.DictReader(io.StringIO(docs["待办.csv"])))
    assert len(actions) == 1 and actions[0]["实际分钟"] == "28" and actions[0]["首次预计分钟"] == "15"
    content = "\n".join(docs.values())
    for forbidden in ("无关待办", "他人待办", "其他资料", "错误关联的私密记录", "不应出现", "FakeSecret99",
                      "token=abc", "hidden-key", "ChineseSample", "binary-contents", "encrypted_blob", "password_hash"):
        assert forbidden not in content
    assert "普通学习记录" in content and "中文笔记" in content


async def test_partial_export_is_dated_but_excludes_reminders_and_other_goals(acceptance_client):
    c = acceptance_client
    h = await register(c, "dated-export")
    goal = await post(c, h, "/api/goals", json={"title": "整理文档"})
    day = str(dt.date.today())
    task = await post(c, h, "/api/tasks", json={"goal_id": goal["id"], "title": "整理", "granularity": "week"})
    ids = []
    for ref in ({"task_id": task["id"]}, {"goal_id": goal["id"]}, {}):
        row = await post(c, h, "/api/actions", json={**ref, "title": "补充索引", "minutes": 45})
        aid = row["id"]
        ids.append(aid)
        timer = await post(c, h, "/api/today/timer/start", json={"action_id": aid})
        stopped = await post(c, h, "/api/today/timer/pause", json={"version": timer["version"]})
        path = f"/api/actions/{aid}"
        await post(c, h, path + "/sessions", json={"minutes": 18, "timer_version": stopped["version"],
                                                   "remaining": 27, "note": "不导出的续做提示"})
        current = (await get(c, h, path + "/sessions"))["version"]
        await post(c, h, path + "/wait", json={"version": current, "reason": "不导出的等待原因"})
    export = await c.get(f"/api/goals/{goal['id']}/export", headers=h)
    export.raise_for_status()
    with zipfile.ZipFile(io.BytesIO(export.content)) as z:
        docs = {name: z.read(name).decode("utf-8-sig") for name in z.namelist()}
    assert "不导出的" not in "".join(docs.values())
    parts = list(csv.DictReader(io.StringIO(docs["分段用时.csv"])))
    assert parts == [{"待办编号": str(aid), "投入日期": day, "本段分钟": "18"} for aid in ids[:2]]
    rows = list(csv.DictReader(io.StringIO(docs["待办.csv"])))
    assert len(rows) == 2 and all(r["已记分段分钟"] == "18" and not r["实际分钟"] for r in rows)


async def test_inbox_race_account_change_and_replay(acceptance_client):
    client = acceptance_client
    owner = await register(client, "inbox-owner")
    other = await register(client, "inbox-other")
    account = await get(client, owner, "/api/auth/me")
    body = {"owner": account["user_id"], "account_created_at": account["created_at"],
            "request_id": "b" * 32, "kind": "entry", "text": "图书借阅待整理", "category": "study"}
    url = "/api/inbox/confirm"
    assert (await client.post(url, headers=other, json=body)).status_code == 409
    assert (await client.post(url, headers=owner, json={**body, "account_created_at": "old"})).status_code == 409
    assert (await client.post(url, headers=owner, json={**body, "ai_allowed": True})).status_code == 422
    foreign = await post(client, other, "/api/goals", json={"title": "别人的目标"})
    assert (await client.post(url, headers=owner, json={**body, "goal_id": foreign["id"]})).status_code == 404
    results = await asyncio.gather(*(post(client, owner, url, json=body) for _ in range(2)))
    assert sorted(r["replayed"] for r in results) == [False, True]
    items = await get(client, owner, "/api/entries")
    assert len(items) == 1 and not items[0]["ai_allowed"] and not items[0]["is_private"]
    assert len((await post(client, owner, "/api/entries/search", json={"q": "图书借阅"}))["results"]) == 1
    action = {**body, "date": str(dt.date.today()), "kind": "action"}
    assert (await post(client, owner, url, json=action))["kind"] == "entry"
    assert not await get(client, owner, "/api/actions")
    await post(client, owner, url, json={**action, "request_id": "c" * 32, "minutes": 35})
    assert (await get(client, owner, "/api/actions"))[0]["minutes"] == 35
    folder = await add_notebook(client, other)
    note = {**body, "kind": "note", "folder_id": folder["id"], "request_id": "d" * 32}
    assert (await client.post(url, headers=owner, json=note)).status_code == 404
    folder = await add_notebook(client, owner)
    receipt = await post(client, owner, url, json={**note, "folder_id": folder["id"]})
    assert (await get(client, owner, "/api/knowledge/notes/" + str(receipt["id"])))["content_md"] == body["text"]
    assert not await get(client, other, "/api/entries")
    assert (await post(client, owner, "/api/stats/recovery-check"))["ok"]


async def test_mixed_v4_restore_replay_undo_and_account_cleanup(acceptance_client, tmp_path):
    client = acceptance_client
    owner = await register(client, "decisions-backup")
    target = await register(client, "decisions-restore")
    account = await get(client, owner, "/api/auth/me")
    other = await get(client, target, "/api/auth/me")
    goal = await post(client, owner, "/api/goals", json={"title": "交付清单"})
    ref = {"goal_id": goal["id"]}
    today = str(dt.date.today())
    request = {"owner": account["user_id"], "account_created_at": account["created_at"],
               "request_id": "a" * 32, "kind": "action", "text": "核对清单", "date": today, **ref}
    action = await post(client, owner, "/api/inbox/confirm", json=request)
    focus = {"date": today, "outcome": "清单验收", "action_id": action["id"], **ref}
    assert (await client.put("/api/today/focus", headers=owner, json=focus)).is_success
    timer_url = "/api/today/timer"
    timer = await post(client, owner, timer_url + "/start", json={"action_id": action["id"]})
    await post(client, owner, "/api/actions", json={"title": "整理附件", "minutes": 30, **ref})
    limits = {"date": today, "remaining": 15, "tomorrow_limit": 30}
    plan = await post(client, owner, "/api/today/adjust/preview", json=limits)
    await post(client, owner, "/api/today/adjust/confirm", json={"ticket": plan["ticket"]})
    recovery = await post(client, owner, "/api/stats/recovery-check")
    assert recovery["ok"]
    package = (await client.get("/api/stats/backups/" + recovery["file"], headers=owner)).content
    params = {"file": ("copy.db", package)}
    url = "/api/stats/import"
    inspected = await post(client, target, url + "/preview", files=params)
    assert inspected["version"] == 4 and all(inspected["counts"][table] == 1 for table in V3_TABLES)
    assert inspected["counts"]["work_sessions"] == 0 and inspected["counts"]["week_steps"] == 1
    broken = tmp_path / "incomplete.db"
    broken.write_bytes(package)
    with closing(sqlite3.connect(broken)) as db:
        db.execute("DROP TABLE plan_members")
        db.commit()
    incomplete = await client.post(url + "?conflict=restore", headers=target,
                                   files={"file": (broken.name, broken.read_bytes())})
    assert incomplete.status_code in (400, 422) and not await get(client, target, "/api/actions")
    await post(client, target, url + "?conflict=restore", files=params)
    copied = await get(client, target, timer_url)
    assert not copied["running"] and copied["version"] != timer["version"]
    assert copied["action_id"] != action["id"]
    intention = (await get(client, target, "/api/today/focus"))["intention"]
    assert intention["action_id"] == copied["action_id"]
    replay = await post(client, target, "/api/inbox/confirm", json={
        **request, "owner": other["user_id"], "account_created_at": other["created_at"],
        "goal_id": intention["goal_id"]})
    assert replay["replayed"] and replay["id"] == copied["action_id"]
    undone = await post(client, target, "/api/plans/" + plan["batch_key"] + "/undo")
    assert undone["undo"] == {"removed": [1], "kept": []}
    rows = await get(client, target, "/api/actions")
    assert len(rows) == 2 and all(a["date"] == today and a["postpone_count"] == 0 for a in rows)
    assert (await get(client, owner, timer_url))["running"]
    assert (await get(client, owner, "/api/actions"))[1]["date"] == plan["tomorrow"]
    assert (await client.delete(f"/api/auth/users/{other['user_id']}", headers=owner)).is_success
    async with database.SessionLocal() as db:
        assert not (await db.execute(text('SELECT 1 FROM work_sessions'))).first()
        for table in (*V3_TABLES, "week_steps"):
            ids = list(await db.scalars(text(f'SELECT user_id FROM "{table}"')))
            assert ids == [account["user_id"]]
        assert not (await db.execute(text("PRAGMA foreign_key_check"))).all()
