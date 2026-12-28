"""One note per explicit save, even if the original response never arrives."""
import asyncio

from .acceptance import acceptance_client, get, post, register
from .test_workspace import add_notebook


NOTES = "/api/knowledge/notes"


async def test_note_receipt_scoped_atomic_and_optional(acceptance_client):
    client = acceptance_client
    owner, other = [await register(client, name) for name in ("retry-note", "other-writer")]
    folder = await add_notebook(client, owner)
    foreign = await add_notebook(client, other)
    body = {"title": "同步编辑", "folder_id": folder["id"], "content_md": "摘录\n", "request_id": "b" * 32}
    assert (await client.post(NOTES, headers=owner, json={**body, "request_id": "bad"})).status_code == 422
    assert (await client.post(NOTES, headers=other, json=body)).status_code == 404
    a, b = await asyncio.gather(*(post(client, owner, NOTES, json=body) for _ in range(2)))
    assert a == b
    assert a["created_at"] == (await get(client, owner, f"{NOTES}/{a['id']}"))["created_at"]
    assert len(await get(client, owner, "/api/knowledge/recent")) == 1
    private = await post(client, other, NOTES, json={**body, "folder_id": foreign["id"]})
    assert private["id"] != a["id"]
    for change in ({"title": "另一个标题"}, {"content_md": "摘录"}, {"goal_id": 40}, {"folder_id": foreign["id"]}):
        conflict = await client.post(NOTES, headers=owner, json={**body, **change})
        assert conflict.status_code == 409 and conflict.headers["X-LifeOS-Note-Id"] == str(a["id"])
        assert conflict.headers["X-LifeOS-Created-At"] == a["created_at"]
    assert await post(client, owner, NOTES, json=body) == a
    legacy = {k: v for k, v in body.items() if k != "request_id"}
    copies = [await post(client, owner, NOTES, json=legacy) for _ in range(2)]
    assert len({a["id"], copies[0]["id"], copies[1]["id"]}) == 3


async def test_note_receipt_no_cross_feature_replay_or_resurrection(acceptance_client):
    client = acceptance_client
    owner = await register(client, "retry-deleted")
    account = await get(client, owner, "/api/auth/me")
    folder = await add_notebook(client, owner)
    body = {"title": "会议笔记", "folder_id": folder["id"], "request_id": "1" * 32}
    note = await post(client, owner, NOTES, json=body)
    capture = {"owner": account["user_id"], "account_created_at": account["created_at"], "text": "收件箱",
               "folder_id": folder["id"], "kind": "note", "request_id": body["request_id"]}
    assert (await client.post("/api/inbox/confirm", headers=owner, json=capture)).status_code == 409
    await post(client, owner, "/api/inbox/confirm", json={**capture, "request_id": "2" * 32})
    assert (await client.post(NOTES, headers=owner, json={**body, "request_id": "2" * 32})).status_code == 409
    path = f"{NOTES}/{note['id']}"
    assert (await client.put(path, headers=owner, json={"title": "另一窗口"})).is_success
    assert (await client.post(NOTES, headers=owner, json=body)).status_code == 409
    assert (await get(client, owner, path))["title"] == "另一窗口"
    assert (await client.delete(path, headers=owner)).is_success
    conflict = await client.post(NOTES, headers=owner, json=body)
    assert conflict.status_code == 409 and "X-LifeOS-Note-Id" not in conflict.headers
    assert len(await get(client, owner, "/api/knowledge/recent")) == 1


async def test_note_receipt_survives_local_restore_with_new_ids(acceptance_client):
    client = acceptance_client
    source = await register(client, "note-backup")
    target = await register(client, "note-restored")
    goal = await post(client, source, "/api/goals", json={"title": "写作计划"})
    folder = await add_notebook(client, source)
    body = {"title": "旅行随笔", "content_md": "序章", "goal_id": goal["id"],
            "folder_id": folder["id"], "request_id": "e" * 32}
    original = await post(client, source, NOTES, json=body)
    check = await post(client, source, "/api/stats/recovery-check")
    assert check["ok"]
    package = (await client.get("/api/stats/backups/" + check["file"], headers=source)).content
    await post(client, target, "/api/stats/import?conflict=restore", files={"file": ("copy.db", package)})
    [copied] = await get(client, target, "/api/knowledge/recent")
    detail = await get(client, target, f"{NOTES}/{copied['id']}")
    assert copied["id"] != original["id"] and detail["goal_id"] != goal["id"]
    replay = await post(client, target, NOTES,
                        json={**body, "folder_id": detail["folder_id"], "goal_id": detail["goal_id"]})
    assert replay["id"] == copied["id"] and replay["updated_at"] == detail["updated_at"]
    assert len(await get(client, target, "/api/knowledge/recent")) == 1


async def test_stale_note_delete_checks_the_version_shown_before_confirmation(acceptance_client):
    client = acceptance_client
    owner = await register(client, "note-confirm")
    other = await register(client, "note-elsewhere")
    folder = await add_notebook(client, owner)
    body = {"title": "原稿", "folder_id": folder["id"], "request_id": "d" * 32}
    note = await post(client, owner, NOTES, json=body)
    path = f"{NOTES}/{note['id']}"
    edit = {"content_md": "打开确认框之后保存的改动"}
    assert (await client.put(path, headers=owner, json=edit)).is_success
    old = {"expected_updated_at": note["updated_at"]}
    assert (await client.delete(path, headers=other, params=old)).status_code == 404
    assert (await client.delete(path, headers=owner, params=old)).status_code == 409
    assert (await get(client, owner, path))["content_md"] == edit["content_md"]
    saved = await post(client, owner, NOTES, json={**body, **edit})
    assert saved["id"] == note["id"]
    assert (await client.delete(path, headers=owner, params={"expected_updated_at": saved["updated_at"]})).is_success
    assert (await client.post(NOTES, headers=owner, json=body)).status_code == 409
