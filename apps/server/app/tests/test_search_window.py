"""Bounded public searches must match the original visible slice, including tenant filters."""
import datetime as dt

from sqlalchemy import update

from app import db
from app.models import Entry, KnowledgeNote
from .acceptance import acceptance_client, post, register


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
