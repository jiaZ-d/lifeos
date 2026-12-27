"""Exercise migration twice and restore both the legacy and the extended account archive."""
import datetime as dt
import sqlite3
from contextlib import closing

from sqlalchemy import text

from .. import db as database
from .acceptance import acceptance_client, get, post, register


async def archive(c, h):
    item = await post(c, h, "/api/stats/export")
    res = await c.get("/api/stats/backups/" + item["file"], headers=h)
    res.raise_for_status()
    return res.content


async def restore(c, h, contents):
    return await post(c, h, "/api/stats/import?conflict=restore", files={"file": ("archive.db", contents)})


async def test_archive_preserves_receipt_series_schedule_progress_and_report(acceptance_client):
    c = acceptance_client
    source = await register(c, "source-reliable")
    other = await register(c, "copy-reliable")
    original = {"title": "月度结算", "request_id": "6" * 32, "recurrence": "monthly"}
    first = await post(c, source, "/api/actions", json=original)
    await post(c, source, f"/api/actions/{first['id']}/complete")
    for title in ("初稿", "校对"):
        await post(c, source, "/api/tasks", json={"granularity": "week", "title": title})
    draft = await get(c, source, "/api/today/plan-preview")
    items = [{k: row[k] for k in ("position", "title", "minutes")} for row in draft["items"]]
    batch = await post(c, source, "/api/today/plan-preview/confirm", json={"ticket": draft["ticket"], "items": items})
    action = next(a for a in await get(c, source, "/api/actions") if a["title"] == "推进：初稿")
    await post(c, source, f"/api/actions/{action['id']}/complete")
    path = f"/api/timeline/reports/year/{dt.date.today().year}"
    for content in ("保留的版本", "修订后的版本"):
        assert (await c.put(path, headers=source, json={"content_md": content})).is_success
    await restore(c, other, await archive(c, source))
    retrieved = await get(c, other, path)
    assert retrieved["content_md"] == "修订后的版本" and retrieved["can_restore"]
    restored = await post(c, other, path + "/restore", json={"version": retrieved["version"]})
    assert restored["content_md"] == "保留的版本"
    retry = await post(c, other, "/api/actions", json=original)
    assert retry["id"] != first["id"] and retry["status"] == "done"
    await post(c, other, f"/api/actions/{retry['id']}/reopen")
    await post(c, other, f"/api/actions/{retry['id']}/complete")
    tasks = await get(c, other, "/api/tasks")
    assert tasks[0]["status"] == "doing" and tasks[0]["sessions_done"] == 1
    undone = await post(c, other, f"/api/plans/{batch['batch_key']}/undo")
    assert undone["undo"]["removed"] == [1] and len(undone["undo"]["kept"]) == 1
    assert len(await get(c, other, "/api/actions")) == 3
    assert len(await get(c, source, "/api/actions")) == 4
    assert (await get(c, source, path))["content_md"] == "修订后的版本"


async def test_upgrade_and_restore_without_v25_columns(acceptance_client, tmp_path):
    c = acceptance_client
    owner = await register(c, "old-owner")
    for title in ("有来源", "没有来源"):
        t = await post(c, owner, "/api/tasks", json={"title": title, "granularity": "week"})
        act = await post(c, owner, "/api/actions", json={"title": "推进：同名", "task_id": t["id"]})
        await post(c, owner, f"/api/actions/{act['id']}/complete")
    parent = await post(c, owner, "/api/actions", json={"title": "旧循环", "recurrence": "daily"})
    await post(c, owner, f"/api/actions/{parent['id']}/complete")
    async with database.engine.begin() as conn:
        await conn.execute(text("UPDATE actions SET auto_planned_on=date WHERE id=1"))
    raw = await archive(c, owner)
    old = tmp_path / "legacy.db"
    old.write_bytes(raw)
    fields = {"actions": ("series_id", "occurrence", "session_only"), "tasks": ("needs_confirmation",),
              "reports": ("previous_content", "previous_source"), "capture_receipts": ("payload_key",)}
    # Simulate the pre-upgrade table shapes, never touch the project's actual database.
    with closing(sqlite3.connect(old)) as db:
        async with database.engine.begin() as conn:
            await conn.execute(text("DROP INDEX ix_action_occurrence"))
            for table, names in fields.items():
                for name in names:
                    sql = f"ALTER TABLE {table} DROP COLUMN {name}"
                    db.execute(sql)
                    await conn.execute(text(sql))
        db.commit()
    await database.init_db()
    await database.init_db()
    restored = await register(c, "legacy-copy")
    await restore(c, restored, old.read_bytes())
    for headers in (owner, restored):
        tasks = await get(c, headers, "/api/tasks")
        assert [(t["status"], t["sessions_done"]) for t in tasks] == [("doing", 1), ("done", 0)]
        actions = await get(c, headers, "/api/actions")
        done = next(a for a in actions if a["recurrence"] and a["status"] == "done")
        await post(c, headers, f"/api/actions/{done['id']}/reopen")
        await post(c, headers, f"/api/actions/{done['id']}/complete")
        assert len(await get(c, headers, "/api/actions")) == len(actions) == 4
        pending = next(a for a in actions if a["recurrence"] and a["status"] == "open")
        await post(c, headers, f"/api/actions/{pending['id']}/complete")
        assert len(await get(c, headers, "/api/actions")) == 5
    async with database.engine.connect() as conn:
        assert not (await conn.execute(text("PRAGMA foreign_key_check"))).all()
        assert (await conn.execute(text("PRAGMA integrity_check"))).scalar() == "ok"


async def test_v3_restores_last_known_step_and_manual_effort_and_rejects_incomplete_v4(acceptance_client, tmp_path):
    c = acceptance_client
    source = await register(c, "old-steps")
    other = await register(c, "new-steps")
    saved = await c.put("/api/today/focus", headers=source, json={
        "date": str(dt.date.today()), "title": "最后一步", "outcome": "完成报告", "minutes": 40})
    saved.raise_for_status()
    aid = saved.json()["action_id"]
    await post(c, source, f"/api/actions/{aid}/complete")
    assert (await c.put(f"/api/actions/{aid}/actual", headers=source, json={"minutes": 26})).is_success
    old = tmp_path / "earlier.db"
    old.write_bytes(await archive(c, source))
    with closing(sqlite3.connect(old)) as db:
        for table in ("work_sessions", "week_steps"):
            db.execute(f"DROP TABLE {table}")
        for name in ("rollover_count", "reserve_date", "reserve_minutes", "check_on", "wait_reason"):
            db.execute(f"ALTER TABLE actions DROP COLUMN {name}")
        db.commit()
    for endpoint in ("/api/stats/import/preview", "/api/stats/import?conflict=restore"):
        res = await c.post(endpoint, headers=other, files={"file": ("invalid.db", old.read_bytes())})
        assert res.status_code == 400 and "分段" in res.text
    assert not (await get(c, other, "/api/actions"))
    with closing(sqlite3.connect(old)) as db:
        db.execute("UPDATE backup_version SET version=3")
        db.commit()
    await restore(c, other, old.read_bytes())
    focus = (await get(c, other, "/api/today/focus"))["intention"]
    assert len(focus["steps"]) == 1 and focus["steps"][0]["title"] == "最后一步"
    assert focus["action_id"] == focus["steps"][0]["id"] != aid
    path = f"/api/actions/{focus['action_id']}"
    assert (await get(c, other, "/api/today"))["summary"]["actual_minutes"] == 26
    reopened = await post(c, other, path + "/reopen")
    assert reopened["recorded_minutes"] == 26 and reopened["rollover_count"] == 0
    assert (await post(c, other, path + "/complete"))["actual_minutes"] == 26
    assert (await get(c, other, "/api/today"))["summary"]["actual_minutes"] == 26
    assert len((await get(c, other, path + "/sessions"))["items"]) == 1


async def test_batch_undo_keeps_previous_outcome_step(acceptance_client):
    c = acceptance_client
    h = await register(c, "retained-step")
    await post(c, h, "/api/tasks", json={"granularity": "week", "title": "复核"})
    draft = await get(c, h, "/api/today/plan-preview")
    items = [{k: row[k] for k in ("position", "title", "minutes")} for row in draft["items"]]
    batch = await post(c, h, "/api/today/plan-preview/confirm", json={"ticket": draft["ticket"], "items": items})
    aid = (await get(c, h, "/api/actions"))[0]["id"]
    focus = "/api/today/focus"
    fields = {"date": str(dt.date.today()), "outcome": "提交报告"}
    first = await c.put(focus, headers=h, json={**fields, "action_id": aid})
    first.raise_for_status()
    second = await c.put(focus, headers=h, json={**fields, "version": first.json()["version"], "title": "发送报告"})
    second.raise_for_status()
    undo = await post(c, h, f"/api/plans/{batch['batch_key']}/undo")
    assert not undo["undo"]["removed"] and undo["undo"]["kept"]
    assert [s["id"] for s in (await get(c, h, focus))["intention"]["steps"]] == [aid, second.json()["action_id"]]
