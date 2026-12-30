"""Bulk deletion from Today must cover the full selection or leave it intact."""
import datetime as dt

import pytest
from sqlalchemy import func, select

from app import db
from app.models import Action, ActionStatus, FocusTimer, User, WorkSession
from app.services.plan_receipts import version
from .acceptance import acceptance_client, get, post, register


PATH = "/api/actions/batch-delete"


async def seed(client, count):
    headers = await register(client, "pending-deletion")
    async with db.SessionLocal() as session:
        uid = await session.scalar(select(User.id).where(User.username == "pending-deletion"))
        items = [Action(user_id=uid, title=f"待核对 {i}", date=dt.date.today(), status=ActionStatus.debt)
                 for i in range(count)]
        session.add_all(items)
        await session.commit()
        return headers, uid, {item.id: version(item) for item in items}


async def remaining(uid):
    async with db.SessionLocal() as session:
        return set(await session.scalars(select(Action.id).where(Action.user_id == uid)))


@pytest.mark.parametrize("count", [50, 51, 63, 1001])
async def test_delete_large_selection(acceptance_client, count):
    client = acceptance_client
    headers, uid, versions = await seed(client, count + 1)
    untouched = max(versions)
    del versions[untouched]
    payload = {"ids": [*versions, min(versions)]}
    if count != 63:  # The previous client also sends the entire selection.
        payload["debt_versions"] = versions
    result = await post(client, headers, PATH, json=payload)
    assert result == {"deleted": count}
    assert await remaining(uid) == {untouched}


async def test_validate_whole_selection_and_guard_timer(acceptance_client):
    client = acceptance_client
    headers, uid, versions = await seed(client, 501)
    other = await register(client, "other-pending")
    foreign = (await post(client, other, "/api/actions", json={"title": "保留"}))["id"]
    ids = list(versions)
    payload = {"ids": ids, "debt_versions": versions}
    for body, code in [
        ({"ids": [*ids, foreign]}, 404),
        ({"ids": [*ids, foreign + 1]}, 404),
        ({"ids": ids, "debt_versions": {}}, 422),
        ({"ids": [False]}, 422),
        ({"ids": []}, 422),
        ({"ids": [2**63]}, 422),
        ({"ids": ids, "debt_versions": {**versions, ids[-1]: "stale"}}, 409),
    ]:
        response = await client.post(PATH, headers=headers, json=body)
        assert response.status_code == code
        assert await remaining(uid) == set(ids)
    assert [a["id"] for a in await get(client, other, "/api/actions")] == [foreign]

    async with db.SessionLocal() as session:
        session.add(FocusTimer(user_id=uid, action_id=ids[-1], version="a" * 32))
        await session.commit()
    response = await client.post(PATH, headers=headers, json=payload)
    assert response.status_code == 409 and "计时" in response.text
    assert await remaining(uid) == set(ids)


async def test_rearranged_or_replaced_selection_is_not_deleted(acceptance_client):
    client = acceptance_client
    headers, uid, versions = await seed(client, 3)
    ids = list(versions)
    async with db.SessionLocal() as session:
        session.add(WorkSession(user_id=uid, action_id=ids[0], day=dt.date.today(), minutes=12))
        await session.commit()
    moved = await post(client, headers, f"/api/actions/{ids[1]}/debt/do")
    versions[ids[1]] = moved["version"]  # Even a matching version is no longer a pending decision.
    response = await client.post(PATH, headers=headers, json={"ids": ids, "debt_versions": versions})
    assert response.status_code == 409
    assert await remaining(uid) == set(ids)
    assert (await client.delete(f"/api/actions/{ids[2]}", headers=headers)).is_success
    async with db.SessionLocal() as session:
        session.add(Action(id=ids[2], user_id=uid, date=dt.date.today(), title="替换项", status=ActionStatus.debt))
        await session.commit()
    del versions[ids[1]]
    response = await client.post(PATH, headers=headers, json={"ids": list(versions), "debt_versions": versions})
    assert response.status_code == 409
    assert await remaining(uid) == set(ids)
    async with db.SessionLocal() as session:
        assert await session.scalar(select(func.count()).select_from(WorkSession)) == 1
    fresh = {item["id"]: item["version"] for item in (await get(client, headers, "/api/today"))["debts"]}
    assert await post(client, headers, PATH, json={"ids": list(fresh), "debt_versions": fresh}) == {"deleted": 2}
    assert await remaining(uid) == {ids[1]}
    async with db.SessionLocal() as session:
        assert await session.scalar(select(func.count()).select_from(WorkSession)) == 0
