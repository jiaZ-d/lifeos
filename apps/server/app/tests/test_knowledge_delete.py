"""A delete confirmation describes a particular collection, not a numerical ID."""
import asyncio
import datetime as dt

import pytest
from sqlalchemy import event, insert, select

from app import db
from app.models import KnowledgeFolder, KnowledgeNote
from .acceptance import acceptance_client, get, post, register

ROOT = "/api/knowledge"
HEADER = "X-LifeOS-Preview"


async def setup(client):
    auth = await register(client, "collection-owner")
    area = await post(client, auth, ROOT + "/domains", json={"name": "观察与写作"})
    base = f"{ROOT}/domains/{area['id']}"
    book = await post(client, auth, base + "/folders", json={"name": "长街\n录音 / 甲"})
    folder = f"{ROOT}/folders/{book['id']}"
    return auth, base, folder, book["id"]


async def note(c, h, folder, title, **params):
    return await post(c, h, ROOT + "/notes", json={"title": title, "folder_id": folder, **params})


async def review(c, h, route, **params):
    r = await c.post(route + "/delete-preview", headers=h, json=params)
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store", r.text
    return r.json()


async def remove(c, h, route, preview, status=409):
    r = await c.delete(route, headers={**h, HEADER: preview["revision"]})
    assert r.status_code == status, r.text
    return r.json()


@pytest.mark.parametrize("whole_domain", [False, True])
async def test_same_count_new_revision_and_receipt_after_delete(acceptance_client, whole_domain):
    c = acceptance_client
    h, area, book, fid = await setup(c)
    route = area if whole_domain else book
    created = await note(c, h, fid, "采访提纲", content_md="原稿", request_id="3" * 32)
    url = f"{ROOT}/notes/{created['id']}"
    stable = await review(c, h, route)
    preview = await review(c, h, route, note_ids=[created["id"], 76543], folder_ids=[fid, 123456])
    assert stable["revision"] == preview["revision"]
    assert preview["affected_notes"] == [created["id"]] and preview["affected_folders"] == [fid]
    assert preview["folder_count"] == preview["note_count"] == 1
    assert preview["recent"] == [{"title": created["title"], "id": created["id"], "folder_id": fid,
                                  "updated_at": created["updated_at"]}]
    assert "原稿" not in str(preview)
    assert (await c.put(url, headers=h, json={"content_md": "另一窗口的更新"})).is_success
    await remove(c, h, route, stable)
    assert (await get(c, h, url))["content_md"] == "另一窗口的更新"
    latest = await review(c, h, route)
    assert latest["revision"] != stable["revision"]
    result = await remove(c, h, route, latest, 200)
    assert result["note_count"] == result["folder_count"] == 1
    assert (await c.get(url, headers=h)).status_code == 404
    # A stale create retry must not resurrect content deleted with the notebook.
    retry = await c.post(ROOT + "/notes", headers=h, json={
        "folder_id": fid, "title": "采访提纲", "content_md": "原稿", "request_id": "3" * 32,
    })
    assert retry.status_code == 409
    await remove(c, h, route, latest, 404)
    assert len(await get(c, h, ROOT + "/tree")) == (0 if whole_domain else 1)


async def test_members_swap_book_move_rename_and_empty_book(acceptance_client):
    c = acceptance_client
    h, area, book, fid = await setup(c)
    another = await post(c, h, ROOT + "/domains", json={"name": "其他"})
    elsewhere = f"{ROOT}/domains/{another['id']}"
    outside = await post(c, h, elsewhere + "/folders", json={"name": "其他"})
    first = await note(c, h, fid, "同名")
    second = await note(c, h, outside["id"], "同名")
    old_domain = await review(c, h, area)
    old_folder = await review(c, h, book)
    for item, destination in [(first, outside["id"]), (second, fid)]:
        assert (await c.put(f"{ROOT}/notes/{item['id']}", headers=h, json={"folder_id": destination})).is_success
    await remove(c, h, area, old_domain)
    await remove(c, h, book, old_folder)
    assert (await get(c, h, ROOT + "/library"))["total"] == 2
    now = await review(c, h, area)
    empty = await post(c, h, area + "/folders", json={"name": "空本"})
    await remove(c, h, area, now)
    assert (await review(c, h, area))["folder_count"] == 2
    assert (await review(c, h, book))["note_count"] == 1
    path = f"{ROOT}/folders/{empty['id']}"
    original = await review(c, h, path)
    assert (await c.put(path, headers=h, json={"domain_id": another["id"]})).is_success
    await remove(c, h, path, original)
    changed = await review(c, h, path)
    assert changed["domain_id"] == another["id"]
    assert (await c.put(elsewhere, headers=h, json={"name": "归档"})).is_success
    await remove(c, h, path, changed)
    await remove(c, h, path, await review(c, h, path), 200)
    # Changes wholly outside this book do not invalidate its own review.
    current = await review(c, h, book)
    await note(c, h, outside["id"], "不相关的文字")
    await remove(c, h, book, current, 200)
    assert (await get(c, h, ROOT + "/library"))["total"] == 2


async def test_no_cross_account_cross_target_or_old_id_confirmation(acceptance_client):
    c = acceptance_client
    h, area, book, fid = await setup(c)
    guest = await register(c, "collection-writer")
    for path in [area, book]:
        assert (await c.post(path + "/delete-preview", headers=guest)).status_code == 404
        assert (await c.delete(path, headers=guest)).status_code == 404
        assert (await c.delete(path, headers=h)).status_code == 428
        assert (await c.post(path + "/delete-preview", headers=h, json={"note_ids": [True]})).status_code == 422
    old = await review(c, h, book)
    await remove(c, h, area, old)
    await remove(c, h, book, {"revision": "stale"})
    await remove(c, h, book, old, 200)
    new = await post(c, h, area + "/folders", json={"name": old["name"]})
    assert new["id"] == fid
    assert old["created_at"] != (await review(c, h, book))["created_at"]
    await remove(c, h, book, old)
    old_domain = await review(c, h, area)
    await remove(c, h, area, old_domain, 200)
    replacement = await post(c, h, ROOT + "/domains", json={"name": old_domain["name"]})
    assert replacement["id"] == old_domain["id"]
    await remove(c, h, area, old_domain)
    assert (await review(c, h, area))["folder_count"] == 0


async def test_bounded_metadata_only_hidden_member_also_checked(acceptance_client):
    c = acceptance_client
    h, area, _, fid = await setup(c)
    uid = (await get(c, h, "/api/auth/me"))["user_id"]
    stamp = dt.datetime(2024, 1, 1)
    async with db.SessionLocal() as session:
        await session.execute(insert(KnowledgeNote), [
            dict(user_id=uid, title=f"原稿 {i}", folder_id=fid, content_md="正文不会进入确认框" * 100,
                 updated_at=stamp) for i in range(640)
        ])
        oldest = await session.scalar(select(KnowledgeNote.id).order_by(KnowledgeNote.id))
        await session.commit()
    statements = []

    def trace(conn, cursor, statement, parameters, context, many):
        if "knowledge_notes" in statement:
            statements.append(statement)

    event.listen(db.engine.sync_engine, "before_cursor_execute", trace)
    try:
        preview = await review(c, h, area, note_ids=[oldest])
    finally:
        event.remove(db.engine.sync_engine, "before_cursor_execute", trace)
    assert statements and all("content_md" not in sql for sql in statements)
    assert preview["affected_notes"] == [oldest]
    assert preview["note_count"] == 640 and len(str(preview)) < 1024
    assert [n["title"] for n in preview["recent"]] == ["原稿 639", "原稿 638", "原稿 637"]
    url = f"{ROOT}/notes/{oldest}"
    assert (await c.put(url, headers=h, json={"content_md": "隐藏项目已修改"})).is_success
    await remove(c, h, area, preview)
    assert (await get(c, h, url))["content_md"] == "隐藏项目已修改"
    assert (await get(c, h, ROOT + "/library"))["total"] == 640


async def test_delete_revalidates_after_a_concurrent_writer_commits(acceptance_client, monkeypatch):
    from app.api import knowledge_delete
    c = acceptance_client
    h, area, _, fid = await setup(c)
    await note(c, h, fid, "已有内容")
    before = await review(c, h, area)
    waiting = asyncio.Event()
    original = knowledge_delete.lock_account

    async def signal(db, uid):
        waiting.set()
        await original(db, uid)

    monkeypatch.setattr(knowledge_delete, "lock_account", signal)
    async with db.SessionLocal() as writer:
        user_id = await writer.scalar(select(KnowledgeFolder.user_id).where(KnowledgeFolder.id == fid))
        writer.add(KnowledgeNote(user_id=user_id, title="等待锁时写入", folder_id=fid))
        await writer.flush()
        deleting = asyncio.create_task(remove(c, h, area, before))
        await asyncio.wait_for(waiting.wait(), timeout=4)
        await writer.commit()
    await asyncio.wait_for(deleting, timeout=5)
    assert (await get(c, h, ROOT + "/library"))["total"] == 2


async def test_review_pages_bound_to_the_whole_set(acceptance_client):
    c = acceptance_client
    h, area, _, fid = await setup(c)
    branch = await post(c, h, area + "/folders", json={"name": "随笔"})
    uid = (await get(c, h, "/api/auth/me"))["user_id"]
    async with db.SessionLocal() as session:
        await session.execute(insert(KnowledgeNote), [
            dict(user_id=uid, folder_id=branch["id"] if i % 2 else fid, title=f"口述史 {i}", content_md="保密的原文",
                 updated_at=dt.datetime(2026, 2, 1)) for i in range(23)
        ])
        await session.commit()
    decision = await review(c, h, area)
    url = area + "/delete-preview"
    headers = {**h, HEADER: decision["revision"]}
    seen = []
    for page, count in [(1, 10), (2, 10), (3, 3)]:
        result = await post(c, headers, url, json={"page": page})
        assert result["revision"] == decision["revision"]
        assert result["pages"] == 3 and result["page"] == page
        assert len(result["members"]) == count and "保密的原文" not in str(result)
        seen.extend(result["members"])
    assert [row["title"] for row in seen] == [f"口述史 {i}" for i in reversed(range(23))]
    assert {row["folder"] for row in seen} == {"随笔", "长街\n录音 / 甲"}
    assert (await c.post(url, headers=h, json={"page": 2})).status_code == 409
    for value in [0, False, -1, "2"]:
        assert (await c.post(url, headers=headers, json={"page": value})).status_code == 422
    await note(c, h, branch["id"], "确认时移入")
    assert (await c.post(url, headers=headers, json={"page": 2})).status_code == 409
    await remove(c, h, area, decision)
    assert (await get(c, h, ROOT + "/library"))["total"] == 24


async def test_notebook_pages_include_empty_books_and_revalidate_the_entire_domain(acceptance_client):
    c = acceptance_client
    h, area, book, first_id = await setup(c)
    created = [await post(c, h, area + "/folders", json={"name": f"空本 {i}"}) for i in range(11)]
    await note(c, h, first_id, "同名笔记", content_md="原稿不返回")
    await note(c, h, created[-1]["id"], "同名笔记")
    decision = await review(c, h, area)
    assert [row["folder"] for row in decision["recent"]] == ["空本 10", "长街\n录音 / 甲"]
    url = area + "/delete-preview"
    headers = {**h, HEADER: decision["revision"]}
    pages = []
    for page in (1, 2):
        body = {"members": "folders", "page": page}
        response = await c.post(url, headers=headers, json=body)
        assert response.is_success, response.text
        data = response.json()
        assert data["page"] == page and data["pages"] == 2 and data["revision"] == decision["revision"]
        assert "同名笔记" not in response.text and "原稿不返回" not in response.text
        pages.extend(data["members"])
    assert [row["id"] for row in pages] == [first_id, *(book["id"] for book in created)]
    assert [row["note_count"] for row in pages] == [1] + [0] * 10 + [1]
    assert (await c.post(url, headers=h, json=body)).status_code == 409
    assert (await c.post(url, headers=headers, json={"members": "folders"})).status_code == 422
    assert (await c.post(book + "/delete-preview", headers=headers, json=body)).status_code == 422
    await note(c, h, first_id, "另一页上的改动")
    assert (await c.post(url, headers=headers, json=body)).status_code == 409
    await remove(c, h, area, decision)
    assert (await get(c, h, ROOT + "/library"))["total"] == 3


async def test_reused_destinations_reject_note_move_inbox_and_rename(acceptance_client):
    c = acceptance_client
    h, area, _, source = await setup(c)
    guest = await register(c, "other-lib")
    domain = await post(c, h, ROOT + "/domains", json={"name": "原领域"})
    target_path = f"{ROOT}/domains/{domain['id']}"
    target = await post(c, h, target_path + "/folders", json={"name": "原笔记本"})
    target_id = target["id"]
    before = await review(c, h, target_path)
    captured = await note(c, h, source, "保留内容")
    listing = await get(c, h, ROOT + "/folders")
    assert all(set(f) == {"id", "name", "domain", "created_at"} for f in listing)
    assert [f["id"] for f in listing] == [source, target_id]
    assert (await get(c, guest, ROOT + "/folders")) == []
    assert listing[-1]["created_at"] == (await get(c, h, ROOT + "/library"))["domains"][-1]["folders"][0]["created_at"]
    await remove(c, h, target_path, before, 200)
    again = await post(c, h, ROOT + "/domains", json={"name": "原领域"})
    assert again["id"] == domain["id"]
    stale_domain = {"name": "旧操作", "expected_domain_created_at": before["created_at"]}
    assert (await c.post(target_path + "/folders", headers=h, json=stale_domain)).status_code == 412
    assert (await c.put(target_path, headers=h, json=stale_domain)).status_code == 412
    new = await post(c, h, target_path + "/folders", json={"name": "原笔记本"})
    assert new["id"] == target_id
    old_choice = {"folder_id": target_id, "expected_folder_created_at": listing[-1]["created_at"]}
    original = f"{ROOT}/notes/{captured['id']}"
    body = {**old_choice, "title": "保留我的草稿", "request_id": "a" * 32}
    assert (await c.post(ROOT + "/notes", headers=h, json=body)).status_code == 412
    assert (await c.put(original, headers=h, json=old_choice)).status_code == 412
    assert (await get(c, h, original))["folder_id"] == source
    user = await get(c, h, "/api/auth/me")
    capture = {"owner": user["user_id"], "account_created_at": user["created_at"], "kind": "note",
               **old_choice, "request_id": "b" * 32, "text": "暂存于本地"}
    assert (await c.post("/api/inbox/confirm", headers=h, json=capture)).status_code == 412
    stale_move = {"domain_id": int(area.split("/")[-1]), "expected_source_id": domain["id"],
                  "expected_folder_created_at": listing[-1]["created_at"]}
    assert (await c.put(f"{ROOT}/folders/{target_id}", headers=h, json=stale_move)).status_code == 412
    assert (await get(c, h, ROOT + "/library"))["total"] == 1
    current = (await get(c, h, ROOT + "/folders"))[-1]["created_at"]
    assert current != old_choice["expected_folder_created_at"]
    for payload, url in [(body, ROOT + "/notes"), (capture, "/api/inbox/confirm")]:
        payload["expected_folder_created_at"] = current
        saved = await post(c, h, url, json=payload)
        assert saved["id"] == (await post(c, h, url, json=payload))["id"]
    assert (await get(c, h, ROOT + "/library"))["total"] == 3


async def test_notebook_read_and_original_are_bound_to_reviewed_versions(acceptance_client):
    client = acceptance_client
    auth, base, folder, fid = await setup(client)
    guest = await register(client, "library-guest")
    before = await note(client, auth, fid, "夏天")
    expected = (await get(client, auth, ROOT + "/folders"))[0]["created_at"]
    notes = ROOT + "/notes"
    path = notes + f"?folder_id={fid}&folder_created_at={expected}"
    origin = notes + f"/{before['id']}?expected_updated_at={before['updated_at']}"
    assert (await get(client, auth, path))["notes"][0]["title"] == "夏天"
    assert (await get(client, auth, origin))["title"] == "夏天"
    cursor = f"&before_id={before['id']}&before={before['updated_at']}"
    assert await get(client, auth, path + cursor) == {"notes": [], "has_more": False}
    assert (await client.get(notes + "?folder_created_at=" + expected, headers=auth)).status_code == 422
    for route in (path, origin):
        assert (await client.get(route, headers=guest)).status_code == 412

    plain = notes + f"/{before['id']}"
    changed = await client.put(plain, json={"content_md": "房间里新写的内容"}, headers=auth)
    assert changed.status_code == 200
    response = await client.get(origin, headers=auth)
    assert response.status_code == 412 and "房间里" not in response.text
    assert (await get(client, auth, plain))["content_md"] == "房间里新写的内容"
    await remove(client, auth, folder, await review(client, auth, folder), 200)
    new = await post(client, auth, base + "/folders", json={"name": "秋天"})
    assert new["id"] == fid and new["created_at"] != expected
    other = await note(client, auth, fid, "不要误读", content_md="重建的同编号笔记")
    assert other["id"] == before["id"]
    for route in (path, path + cursor, origin):
        response = await client.get(route, headers=auth)
        assert response.status_code == 412 and "不要误读" not in response.text
    fresh = await get(client, auth, path.replace(expected, new["created_at"]))
    assert [r["title"] for r in fresh["notes"]] == ["不要误读"]
    assert (await get(client, auth, plain))["title"] == "不要误读"


async def test_preview_identity_is_independent_of_unrelated_domain_size(acceptance_client):
    client = acceptance_client
    auth, base, _, fid = await setup(client)
    second = await post(client, auth, base + "/folders", json={"name": "同区域"})
    for i in range(6):
        await note(client, auth, fid if i % 2 else second["id"], f"原版 {i}")
    first = await review(client, auth, base)
    external = await post(client, auth, ROOT + "/domains", json={"name": "其他领域"})
    unrelated = await post(client, auth, f"{ROOT}/domains/{external['id']}/folders", json={"name": "不属于此处"})
    for i in range(7):
        await note(client, auth, unrelated["id"], f"外部 {i}")
    # The same metadata now uses the selective index path. Neither the
    # signature, the sort order nor the number of reviewed rows may change.
    assert await review(client, auth, base) == first
    await remove(client, auth, base, first, 200)
    assert (await get(client, auth, ROOT + "/library"))["total"] == 7
