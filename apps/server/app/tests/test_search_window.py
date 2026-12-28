"""Bounded public searches must match the original visible slice, including tenant filters."""
import datetime as dt

from sqlalchemy import update

from app import db
from app.models import Entry, KnowledgeNote
from .acceptance import acceptance_client, get, post, register


async def add(c, headers, title):
    return await post(c, headers, "/api/entries", json={
        "title": title, "content": "里程碑，复盘 50%_ " + "x" * 60, "categories": ["work"], "tags": ["标记关键词"],
    })


async def test_search_cursor_matches_full_results_without_leaking_columns(acceptance_client):
    c = acceptance_client
    user, other = await register(c, "window-user"), await register(c, "window-other")
    rows = []
    for i in range(5):
        await add(c, other, "another account")
        rows.append(await add(c, user, f"日记{i}" if i else None))

    async def search(q, **kwargs):
        return await post(c, user, "/api/entries/search", json={"q": q, **kwargs})

    for q in ("里程碑", "复盘", "标记关键词", "50%_"):
        old = await search(q)
        assert set(old) == {"results", "private_hits"} and len(old["results"]) == 5
        first = await search(q, limit=2)
        assert first["next_after"] == rows[1]["id"]
        second = await search(q, limit=2, after_id=first["next_after"])
        last = await search(q, limit=2, after_id=second["next_after"])
        assert last["next_after"] is None
        assert first["results"] + second["results"] + last["results"] == old["results"]
        mini = await search(q, limit=2, compact=True)
        assert mini["results"] == [{"id": r["id"], "title": r["title"],
                                    "content": None if r["title"] else r["content"][:32]} for r in rows[:2]]
    # A deleted cursor is a position, not a foreign key. A later insert is still reachable.
    (await c.delete(f"/api/entries/{rows[1]['id']}", headers=user)).raise_for_status()
    extra = await add(c, user, "新记录")
    page = await search("里程碑", limit=4, after_id=rows[1]["id"])
    assert [r["id"] for r in page["results"]] == [r["id"] for r in rows[2:] + [extra]]
    assert page["next_after"] is None
    assert (await search("another", limit=2))["results"] == []
    assert (await search("50%a", limit=2))["results"] == []


async def test_compact_mode_and_cursor_are_explicit_and_bounded(acceptance_client):
    c = acceptance_client
    user = await register(c, "search-bounds")
    for invalid in [{"limit": 0}, {"limit": 101}, {"limit": True}, {"after_id": 1},
                    {"compact": True}, {"compact": True, "pin": "123456", "limit": 2},
                    {"after_id": -1, "limit": 5}, {"after_id": 2**63, "limit": 1}]:
        r = await c.post("/api/entries/search", headers=user, json={"q": "关键词", **invalid})
        assert r.status_code == 422, invalid


async def test_category_cursor_handles_ties_insert_delete_and_legacy_offset(acceptance_client):
    client = acceptance_client
    owner = await register(client, "journal-owner")
    other = await register(client, "journal-other")
    created = [await add(client, owner, f"首批{i}") for i in range(6)]
    await post(client, owner, "/api/entries", json={"title": "学习", "categories": ["study"], "content": "笔记"})
    await add(client, other, "其他账户")
    async with db.SessionLocal() as session:
        await session.execute(update(Entry).values(created_at=dt.datetime(2025, 3, 19, 10, 28)))
        await session.commit()

    async def page(**params):
        r = await client.get("/api/entries", headers=owner, params={"category": "work", "limit": 2, **params})
        return r.raise_for_status().json()

    first = await page()
    assert [row["id"] for row in first] == [created[5]["id"], created[4]["id"]]
    cursor = {"before": first[-1]["created_at"], "before_id": first[-1]["id"]}
    second = await page(offset=2)
    assert second == await page(**cursor)
    (await client.delete(f"/api/entries/{first[-1]['id']}", headers=owner)).raise_for_status()
    await add(client, owner, "新增")
    assert second == await page(**cursor)
    final = await page(before=second[-1]["created_at"], before_id=second[-1]["id"])
    assert [row["id"] for row in second + final] == [row["id"] for row in reversed(created[:4])]
    assert not await page(before=final[-1]["created_at"], before_id=final[-1]["id"])
    for invalid in ({"before_id": 1}, {"before": cursor["before"]}, {"offset": -1},
                    {**cursor, "offset": 1}, {**cursor, "entry_id": 1}, {**cursor, "before_id": 2**63},
                    {"category": "unknown"}, {"limit": 0}):
        r = await client.get("/api/entries", params=invalid, headers=owner)
        assert r.status_code == 422, invalid


async def test_note_search_cursor_keeps_title_rank_and_legacy_shape(acceptance_client):
    client = acceptance_client
    owner, other = await register(client, "paged-notes"), await register(client, "other-notes")
    url = "/api/knowledge"
    domain = await post(client, owner, url + "/domains", json={"name": "甲"})
    folder = await post(client, owner, f"{url}/domains/{domain['id']}/folders", json={"name": "乙"})
    for i in range(7):
        await post(client, owner, url + "/notes", json={
            "folder_id": folder["id"], "title": ("海洋" if i % 2 == 0 else "札记") + str(i),
            "content_md": "前言" * 30 + "海洋 %_ / " + "尾声" * 60,
        })
    async with db.SessionLocal() as session:
        await session.execute(update(KnowledgeNote).values(updated_at=dt.datetime(2025, 2, 1)))
        await session.commit()

    async def search(**params):
        r = await client.get(url + "/search", params={"q": "海洋", **params}, headers=owner)
        return r.raise_for_status().json()

    results = await search()
    assert [row["title"][-1] for row in results] == list("6420531")
    assert all("海洋" in row["snippet"] and "content_md" not in row for row in results)
    assert await search(q="%_") and await search(q="%x") == []
    first = await search(limit=3)
    assert first["next_cursor"]["before_title"] is True
    second = await search(limit=3, **first["next_cursor"])
    assert second["next_cursor"]["before_title"] is False
    third = await search(limit=3, **second["next_cursor"])
    assert not third["next_cursor"] and first["notes"] + second["notes"] + third["notes"] == results
    assert not (await client.get(url + "/search", params={"q": "海洋", "limit": 3},
                                 headers=other)).json()["notes"]
    for invalid in ({"before_id": 1, "limit": 3}, {"limit": 41}, first["next_cursor"]):
        response = await client.get(url + "/search", params={"q": "海洋", **invalid}, headers=owner)
        assert response.status_code == 422


async def test_palette_uses_lightweight_results_and_no_other_account(acceptance_client):
    c = acceptance_client
    owner = await register(c, "palette-owner")
    other = await register(c, "palette-other")
    for headers, name in [(other, "别人"), (owner, "本人")]:
        title = f"里程碑 {name}"
        await post(c, headers, "/api/goals", json={"title": title})
        await post(c, headers, "/api/actions", json={"title": title})
        domain = await post(c, headers, "/api/knowledge/domains", json={"name": name})
        folder = await post(c, headers, f"/api/knowledge/domains/{domain['id']}/folders", json={"name": name})
        await post(c, headers, "/api/knowledge/notes", json={
            "folder_id": folder["id"], "title": title, "content_md": "不带回这段文字"})
        for i in range(7):
            await add(c, headers, title)

    initial = await post(c, owner, "/api/search/quick", json={})
    assert initial["entries"] == [] and len(initial["notes"]) == 1
    found = await post(c, owner, "/api/search/quick", json={"q": "里程碑"})
    assert not found["failed"] and "别人" not in str(found)
    assert all(len(found[k]) == 1 for k in ["todos", "notes", "goals"])
    assert len(found["entries"]) == 5
    assert set(found["goals"][0]) == {"id", "title"}
    assert set(found["notes"][0]) == {"id", "title", "folder"}
    assert set(found["todos"][0]) == {"id", "title", "status", "date"}
    assert "不带回" not in str(found)
    assert not (await post(c, owner, "/api/search/quick", json={"q": "x" * 121}))["failed"]


async def test_notebook_search_uses_one_scope_and_metadata_only_title_mode(acceptance_client):
    from sqlalchemy import event

    c = acceptance_client
    owner = await register(c, "search-within")
    guest = await register(c, "search-within-guest")
    kb = "/api/knowledge"
    area = await post(c, owner, kb + "/domains", json={"name": "记录"})
    books = [await post(c, owner, f"{kb}/domains/{area['id']}/folders", json={"name": name})
             for name in ["观察", "研究"]]
    target = books[0]["id"]
    ids = []
    for i in range(12):
        note = await post(c, owner, kb + "/notes", json={
            "folder_id": books[i % 2]["id"],
            "title": ("50%_Story" if i % 4 == 0 or i % 2 else "手记") + str(i),
            "content_md": "正文带有 50%_STORY 只在这里展示。" * 500,
        })
        ids.append(note["id"])
    async with db.SessionLocal() as session:
        await session.execute(update(KnowledgeNote).values(updated_at=dt.datetime(2025, 1, 1)))
        await session.commit()
    folder = (await get(c, owner, kb + "/folders"))[0]
    scoped = {"q": "50%_story", "folder_id": target, "folder_created_at": folder["created_at"], "limit": 2}
    url = kb + "/search"

    async def collect(options):
        hits = []
        page = options
        for _ in range(10):
            found = await post(c, owner, url, json=page)
            hits.extend(found["notes"])
            if not found["next_cursor"]:
                return hits
            page = {**options, **found["next_cursor"]}
        assert False, "cursor did not terminate"

    full = await collect(scoped)
    assert [row["id"] for row in full] == [ids[i] for i in (8, 4, 0, 10, 6, 2)]
    assert all(row["folder_id"] == target and "正文" in row["snippet"] for row in full)
    all_notes = await collect({"q": "50%_story", "limit": 4})
    assert len(all_notes) == 12
    assert all_notes == (await c.get(url, headers=owner, params={"q": "50%_story"})).json()
    assert (await post(c, guest, url, json=scoped)) == {"notes": [], "next_cursor": None}
    assert await collect({**scoped, "folder_created_at": "2000-01-01T00:00:00"}) == []
    assert await collect({**scoped, "q": "50%XStory"}) == []

    statements = []

    def capture(conn, cur, sql, params, ctx, many):
        if "knowledge_notes" in sql:
            statements.append(sql)

    event.listen(db.engine.sync_engine, "before_cursor_execute", capture)
    try:
        titles = await collect({**scoped, "title_only": True})
    finally:
        event.remove(db.engine.sync_engine, "before_cursor_execute", capture)
    assert [row["id"] for row in titles] == [ids[i] for i in (8, 4, 0)]
    assert all(row["snippet"] == "" for row in titles)
    assert len(statements) == 2 and all("content_md" not in sql for sql in statements)
    for invalid in [{"folder_id": True}, {"folder_id": -1}, {"limit": 0}, {"title_only": 1}, {"before_id": 1},
                    {"title_only": True, "before_title": False, "before": "2026-02-10", "before_id": 1},
                    {"folder_created_at": "2026-02-10"}, {"q": "字" * 121}]:
        assert (await c.post(url, headers=owner, json={"q": "xx", **invalid})).status_code == 422


async def test_snippet_keeps_the_whole_keyword_and_unicode_offsets(acceptance_client):
    c = acceptance_client
    owner = await register(c, "long-snippet")
    kb = "/api/knowledge"
    area = await post(c, owner, kb + "/domains", json={"name": "摘录"})
    book = await post(c, owner, f"{kb}/domains/{area['id']}/folders", json={"name": "阅读"})
    keyword = "甲乙" * 57 + "Ab%_🪶Z"
    assert len(keyword) == 120
    text = "İ📝" * 50000 + keyword + "段落末尾" * 1000
    await post(c, owner, kb + "/notes", json={"title": "直接命中", "content_md": text, "folder_id": book["id"]})

    async def excerpt(q):
        data = await post(c, owner, kb + "/search", json={"q": q})
        assert len(data["notes"]) == 1 and data["next_cursor"] is None
        return data["notes"][0]["snippet"]

    assert await excerpt(keyword.lower()) == "…" + keyword + "…"
    assert "Ab%_🪶Z" in await excerpt("aB%_🪶z")
    assert await excerpt("直接命中") == text[:120] + "…"
    assert await excerpt("İ📝") == text[:120] + "…"
    assert "段落末尾" in await excerpt("段落末尾")
