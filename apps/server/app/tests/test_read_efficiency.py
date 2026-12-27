"""Shared reads and schema changes must preserve existing data and route behavior."""
import datetime as dt

from sqlalchemy import event, insert, select, text

from app import db, models
from .acceptance import acceptance_client, get, post, register


async def test_workspace_reads_progress_once_and_matches_individual_routes(acceptance_client):
    c = acceptance_client
    auth = await register(c, "read-once")
    goal = await post(c, auth, "/api/goals", json={"title": "读书"})
    task = await post(c, auth, "/api/tasks", json={"title": "第 1 章", "goal_id": goal["id"], "granularity": "week"})
    await post(c, auth, "/api/actions", json={"title": "摘录", "task_id": task["id"]})
    sql = []

    def count(_, __, statement, *args):
        sql.append(" ".join(statement.split()))

    event.listen(db.engine.sync_engine, "before_cursor_execute", count)
    try:
        data = await get(c, auth, "/api/goals/workspace")
    finally:
        event.remove(db.engine.sync_engine, "before_cursor_execute", count)
    assert data == {"goals": await get(c, auth, "/api/goals"), "tasks": await get(c, auth, "/api/tasks"),
                    "week": await get(c, auth, "/api/goals/review-week")}
    assert sum("FROM tasks WHERE" in q for q in sql) == 1
    assert sum("GROUP BY actions.task_id, actions.goal_id" in q for q in sql) == 1


async def test_repeated_upgrade_replaces_redundant_indexes_and_keeps_literal_search(acceptance_client):
    c = acceptance_client
    auth = await register(c, "index-upgrade")
    title = "重排 50%_ / Task-A"
    item = await post(c, auth, "/api/actions", json={"title": title})
    await post(c, auth, "/api/actions", json={"title": "重排 5000 / Task-B"})
    async with db.engine.begin() as connection:
        for sql in ("DROP INDEX ix_entry_request",
                    "CREATE UNIQUE INDEX ix_entry_request ON entries(user_id, request_id)",
                    "DROP INDEX ix_action_occurrence",
                    "CREATE UNIQUE INDEX ix_action_occurrence ON actions(user_id, series_id, occurrence)",
                    "CREATE INDEX ix_privacy_settings_user_id ON privacy_settings(user_id)",
                    "CREATE INDEX ix_actions_date ON actions(date)",
                    "CREATE INDEX ix_actions_user_week_start ON actions(user_id, week_start)",
                    "CREATE INDEX ix_rewards_user ON rewards(user_id)"):
            await connection.execute(text(sql))
    for _ in range(2):
        await db.init_db()
    async with db.engine.connect() as connection:
        names = set(await connection.scalars(text("SELECT name FROM sqlite_master WHERE type='index'")))
        assert not {"ix_actions_date", "ix_actions_user_week_start", "ix_rewards_user"} & names
        assert {"ix_actions_user_date", "ix_actions_user_id", "ix_actions_state_earned", "ix_actions_linked",
                "ix_actions_scheduled", "ix_actions_present_done_at", "ix_rewards_user_id"} <= names
        assert "ix_privacy_settings_user_id" not in names and "ix_privacy_user_cat" in names
        for name in ("ix_entry_request", "ix_action_occurrence", "ix_work_session_receipt"):
            definition = await connection.scalar(
                text("SELECT sql FROM sqlite_master WHERE type='index' AND name=:name"), {"name": name}
            )
            assert "UNIQUE INDEX" in definition and " IS NOT NULL" in definition
        assert (await connection.scalar(text("PRAGMA integrity_check"))) == "ok"
    for term in ("50%_", "task-a", "%_ /"):
        res = await c.get("/api/actions/browse", headers=auth, params={"q": term, "limit": 1})
        data = res.raise_for_status().json()
        assert data["total"] == 1 and data["items"][0]["id"] == item["id"]
    assert (await get(c, auth, "/api/actions/browse?q=TASK&page=3&limit=1"))["items"] == []


async def test_note_version_advances_even_when_system_clock_is_frozen(acceptance_client, monkeypatch):
    c = acceptance_client
    owner = await register(c, "same-tick")
    folder = await post(c, owner, "/api/knowledge/domains", json={"name": "D"})
    book = await post(c, owner, f"/api/knowledge/domains/{folder['id']}/folders", json={"name": "F"})
    monkeypatch.setattr(models, "_write_tick", dt.datetime.min)
    monkeypatch.setattr(models, "utcnow", lambda: dt.datetime(2026, 10, 1, 12))
    notes = [await post(c, owner, "/api/knowledge/notes", json={"folder_id": book["id"], "title": name})
             for name in ("第一篇", "第二篇")]
    url = f"/api/knowledge/notes/{notes[0]['id']}"
    data = {"content_md": "修改", "expected_updated_at": notes[0]["updated_at"]}
    saved = (await c.put(url, headers=owner, json=data)).raise_for_status().json()
    assert notes[0]["updated_at"] < notes[1]["updated_at"] < saved["updated_at"]
    assert (await c.put(url, headers=owner, json=data)).status_code == 409
    assert (await get(c, owner, "/api/knowledge/recent"))[0]["id"] == notes[0]["id"]
    # A restart resets the local tick. The existing row still protects itself.
    monkeypatch.setattr(models, "_write_tick", dt.datetime.min)
    data["expected_updated_at"] = saved["updated_at"]
    newer = (await c.put(url, headers=owner, json=data)).raise_for_status().json()
    assert newer["updated_at"] > saved["updated_at"]


async def test_two_rapid_writers_cannot_reuse_record_or_action_version(acceptance_client, monkeypatch):
    c = acceptance_client
    auth = await register(c, "frozen-versions")
    monkeypatch.setattr(models, "_write_tick", dt.datetime.min)
    monkeypatch.setattr(models, "utcnow", lambda: dt.datetime(2026, 10, 1, 12))
    entry = await post(c, auth, "/api/entries", json={"categories": ["study"], "content": "第一稿"})
    action = await post(c, auth, "/api/actions", json={"title": "起草"})
    for area, row, stamp in [("entries", entry, "updated_at"), ("actions", action, "version")]:
        url = f"/api/{area}/{row['id']}"
        key = "expected_updated_at" if area == "entries" else "version"
        data = {key: row[stamp], "title": "保留新版本"}
        saved = (await c.put(url, headers=auth, json=data)).raise_for_status().json()
        assert saved[stamp] != row[stamp]
        second = await c.put(url, headers=auth, json={**data, "title": "之前的草稿"})
        assert second.status_code == 409


async def test_library_pages_preserve_empty_folders_and_older_notes(acceptance_client):
    c = acceptance_client
    owner = await register(c, "open-book")
    guest = await register(c, "other-book")
    path = "/api/knowledge"
    domain = await post(c, owner, path + "/domains", json={"name": "阅读"})
    await post(c, owner, path + "/domains", json={"name": "尚未分类"})
    folders = [await post(c, owner, path + f"/domains/{domain['id']}/folders", json={"name": name})
               for name in ("甲", "乙", "空白")]
    first, second, _ = [f["id"] for f in folders]
    stamp = dt.datetime(2025, 4, 3, 12, 34, 56)
    async with db.SessionLocal() as session:
        uid = await session.scalar(select(models.User.id).where(models.User.username == "open-book"))
        await session.execute(insert(models.KnowledgeNote), [
            dict(user_id=uid, title=f"笔记 #{i}", folder_id=first if i % 2 == 0 else second,
                 content_md="不应出现在响应正文", updated_at=stamp) for i in range(107)
        ])
        await session.commit()
    library = await get(c, owner, path + "/library")
    assert library["total"] == 107 and library["has_more"]
    assert len(library["notes"]) == 50 and library["notes"][0]["title"] == "笔记 #106"
    assert "content_md" not in str(library) and "不应出现在响应正文" not in str(library)
    assert [f["count"] for f in library["domains"][0]["folders"]] == [54, 53, 0]
    assert not library["domains"][1]["folders"]
    assert (await get(c, guest, path + "/library")) == {"domains": [], "total": 0, "notes": [], "has_more": False}
    assert not (await get(c, guest, path + f"/notes?folder_id={first}"))["notes"]
    for incomplete in ("before_id=1", "before=2025-04-03", "folder_id=-1", "before_id=99999999999999999999999"):
        assert (await c.get(path + "/notes?" + incomplete, headers=owner)).status_code == 422

    book = await get(c, owner, path + f"/notes?folder_id={first}")
    await post(c, owner, path + "/notes", json={"folder_id": first, "title": "翻页时插入"})
    for initial, params, step in [(library, {}, 1), (book, {"folder_id": first}, 2)]:
        items, page = [], initial
        for _ in range(4):
            items.extend(page["notes"])
            if not page["has_more"]:
                break
            cursor = items[-1]
            params.update(before=cursor["updated_at"], before_id=cursor["id"])
            page = (await c.get(path + "/notes", params=params, headers=owner)).raise_for_status().json()
        assert not page["has_more"]
        assert [row["title"] for row in items] == [f"笔记 #{i}" for i in range(106, -1, -step)]
        assert all(row["domain"] == "阅读" for row in items)
    assert (await get(c, owner, path + "/tree"))[0]["folders"][0]["notes"][-1]["title"] == "笔记 #0"


async def test_category_days_numeric_fields_and_public_recent_titles(acceptance_client):
    c = acceptance_client
    owner = await register(c, "stats-time")
    guest = await register(c, "stats-scope")
    today = dt.date.today()
    async with db.SessionLocal() as session:
        uid, other = (await session.scalars(select(models.User.id).order_by(models.User.id))).all()
        def row(title, ago=0, extra=None, category="work", private=False, account=uid):
            return dict(user_id=account, title=title, categories=[category], primary_category=category,
                        content="摘" * 60, is_private=private, extra_json=extra,
                        created_at=dt.datetime.combine(today - dt.timedelta(days=ago), dt.time.min))
        await session.execute(insert(models.Entry), [
            row("", 0, {"minutes": "不是数字", "duration": 12.5, "时长": 99, "sleep_hours": 0, "健康度": 3}),
            row("以前", 1, {"时长": 5.5, "睡眠时长": 7.5, "health": 0}),
            row("未来", -1), row("更早", 2), row("私密", private=True),
            row("其他", category="study"), row("另一个人", account=other),
            *[row("旧记录", 15) for _ in range(12)],
        ])
        await session.commit()
    path = "/api/stats/category/work"
    result = await get(c, owner, path + "?days=2")
    assert result == {"category": "work", "days": 2, "total": 2, "minutes": 18,
                      "avg_sleep": 3.8, "avg_diet_health": 1.5,
                      "recent": [{"title": "摘" * 30, "date": str(today)},
                                 {"title": "以前", "date": str(today - dt.timedelta(days=1))}]}
    assert (await get(c, owner, path + "?days=1"))["avg_sleep"] == 0
    older = await get(c, owner, path)
    assert older["total"] == 15 and len(older["recent"]) == 10
    assert (await get(c, guest, path))["total"] == 1
    assert (await c.get(path + "?days=0", headers=owner)).status_code == 422
    assert (await c.get(path + "zzz", headers=owner)).status_code == 400
    empty = await get(c, guest, "/api/stats/category/study")
    assert not empty["total"] and empty["avg_sleep"] is None and empty["minutes"] == 0
