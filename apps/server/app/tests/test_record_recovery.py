"""A delayed retry cannot resurrect a deleted entry or attach to a reused row number."""
from contextlib import asynccontextmanager

from sqlalchemy import select

from app import db
from app.config import settings
from app.models import CaptureReceipt
from app.services import storage
from .acceptance import acceptance_client, get, post, register


BODY = {"categories": ["study"], "content": "写作练习记录", "request_id": "a" * 32}
ATTACHMENT = {"file": ("original.txt", b"belongs to the old entry")}


async def test_deleted_submission_retires_only_the_number(acceptance_client):
    client = acceptance_client
    owner = await register(client, "entry-retry")
    other = await register(client, "entry-retry-other")
    old = await post(client, owner, "/api/entries", json=BODY)
    path = f"/api/entries/{old['id']}"
    assert (await client.delete(path, headers=owner)).is_success
    async with db.SessionLocal() as session:
        receipt = (await session.scalars(select(CaptureReceipt))).one()
        assert receipt.request_id == BODY["request_id"] and receipt.kind == "entry-del"
        assert receipt.payload_key is receipt.entry_id is receipt.action_id is receipt.note_id is None
    for changes in ({}, {"content": "另一条记录"}):
        response = await client.post("/api/entries", headers=owner, json={**BODY, **changes})
        assert response.status_code == 409 and response.headers["X-LifeOS-Entry-State"] == "retired"
    assert not await get(client, owner, "/api/entries")
    assert not (await post(client, owner, "/api/entries/search", json={"q": "写作练习"}))["results"]
    edit = await client.put(path, headers=owner, json={"content": "旧的修改"})
    assert edit.status_code == 404 and edit.headers["X-LifeOS-Entry-State"] == "retired"
    await post(client, other, "/api/entries", json=BODY)
    await post(client, owner, "/api/entries", json={**BODY, "request_id": "b" * 32})
    assert len(await get(client, owner, "/api/entries")) == 1


async def test_pending_upload_checks_version_and_legacy_submission(acceptance_client):
    client = acceptance_client
    owner = await register(client, "entry-upload")
    old = await post(client, owner, "/api/entries", json=BODY)
    path = f"/api/entries/{old['id']}"
    url = path + "/attachments"
    assert (await client.delete(path, headers=owner)).is_success
    other = await post(client, owner, "/api/entries", json={**BODY, "request_id": "b" * 32})
    assert old["id"] == other["id"] and old["updated_at"] != other["updated_at"]
    for proof in ({"expected_updated_at": old["updated_at"]}, {"match_submission": "true"}):
        response = await client.post(url, headers=owner, files=ATTACHMENT,
                                     data={"upload_id": BODY["request_id"], **proof})
        assert response.status_code == 409 and response.headers["X-LifeOS-Entry-State"] == "stale"
    assert not any(p.is_file() for p in settings.files_dir.rglob("*"))
    assert not (await get(client, owner, "/api/entries"))[0]["attachments"]
    # An old create draft may not have a timestamp, but it knows the original submission.
    await post(client, owner, url, files=ATTACHMENT, data={"upload_id": "b" * 32, "match_submission": "true"})
    assert len((await get(client, owner, "/api/entries"))[0]["attachments"]) == 1


async def test_upload_rechecks_version_after_staging_and_cleans_up(acceptance_client, monkeypatch):
    client = acceptance_client
    owner = await register(client, "entry-change-during-upload")
    original = await post(client, owner, "/api/entries", json=BODY)
    path = f"/api/entries/{original['id']}"
    stage = storage.staged_upload

    @asynccontextmanager
    async def concurrent_edit(*args, **kwargs):
        async with stage(*args, **kwargs) as temp:
            assert temp.is_file()
            response = await client.put(path, headers=owner, json={"title": "传输中的新版本"})
            assert response.is_success
            yield temp

    monkeypatch.setattr(storage, "staged_upload", concurrent_edit)
    response = await client.post(path + "/attachments", headers=owner, files=ATTACHMENT, data={
        "upload_id": "c" * 32, "expected_updated_at": original["updated_at"]})
    assert response.status_code == 409 and response.headers["X-LifeOS-Entry-State"] == "stale"
    assert not any(p.is_file() for p in settings.files_dir.rglob("*"))
    [saved] = await get(client, owner, "/api/entries")
    assert saved["title"] == "传输中的新版本" and not saved["attachments"]


async def test_stale_delete_preserves_search_and_submission(acceptance_client):
    client = acceptance_client
    owner = await register(client, "old-confirm")
    other = await register(client, "wrong-confirm")
    entry = await post(client, owner, "/api/entries", json=BODY)
    path = f"/api/entries/{entry['id']}"
    update = {"content": "确认期间的新版本"}
    changed = (await client.put(path, headers=owner, json=update)).json()
    replay = await client.post("/api/entries", headers=owner, json=BODY)
    assert replay.status_code == 409 and replay.headers["X-LifeOS-Created-At"] == entry["created_at"]
    old = {"expected_updated_at": entry["updated_at"]}
    assert (await client.delete(path, headers=other, params=old)).status_code == 404
    assert (await client.delete(path, headers=owner, params=old)).status_code == 409
    found = await post(client, owner, "/api/entries/search", json={"q": "确认期间"})
    assert [row["id"] for row in found["results"]] == [entry["id"]]
    assert await post(client, owner, "/api/entries", json={**BODY, **update}) == changed
    async with db.SessionLocal() as session:
        assert not await session.scalar(select(CaptureReceipt))
    assert (await client.delete(path, headers=owner, params={"expected_updated_at": changed["updated_at"]})).is_success
    assert not (await post(client, owner, "/api/entries/search", json={"q": "确认期间"}))["results"]
    assert (await client.post("/api/entries", headers=owner, json=BODY)).status_code == 409


async def test_reused_private_row_does_not_prompt_for_pin_on_public_retry(acceptance_client):
    client = acceptance_client
    auth = await register(client, "reused-private")
    entry = await post(client, auth, "/api/entries", json=BODY)
    path = f"/api/entries/{entry['id']}"
    assert (await client.delete(path, headers=auth)).is_success
    await post(client, auth, "/api/auth/pin/setup", json={"pin": "273951"})
    other = await post(client, auth, "/api/entries", json={
        "is_private": True, "pin": "273951", "content": "私密新记录", "categories": ["study"],
    })
    assert other["id"] == entry["id"]
    previous = {"expected_updated_at": entry["updated_at"]}
    response = await client.put(path, headers=auth, json={**previous, "content": "旧记录的输入"})
    assert response.status_code == 404 and response.headers["X-LifeOS-Entry-State"] == "retired"
    url = path + "/attachments"
    response = await client.post(url, headers=auth, data=previous, files=ATTACHMENT)
    assert response.status_code == 409 and response.headers["X-LifeOS-Entry-State"] == "stale"
    assert (await client.post(url, headers=auth, files=ATTACHMENT)).status_code == 401
    assert not any(p.is_file() for p in settings.files_dir.rglob("*"))
    assert await get(client, auth, "/api/entries") == [other]
