"""Guard user ownership, atomic confirmation, stable retries, selective undo and restore."""
import asyncio
import datetime as dt

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app import db as database
from app.services import llm
from .acceptance import acceptance_client, get, post, register

PREVIEW = "/api/plans/preview"
CONFIRM = "/api/plans/confirm"
HISTORY = "/api/plans/history"


async def preview(client, auth, kind="year", source=None, local=True):
    if not source:
        source = await post(client, auth, "/api/goals", json={"title": "交付图书报告"})
    return await post(client, auth, PREVIEW, json={"kind": kind, "source_id": source["id"], "local": local})


def selection(proposal, *positions):
    return {"ticket": proposal["ticket"], "items": [
        {"position": index, "title": proposal["items"][index]["title"]}
        for index in positions or range(len(proposal["items"]))]}


def undo_url(proposal):
    return "/api/plans/" + proposal["batch_key"] + "/undo"


async def test_preview_validation_and_concurrent_confirmation(acceptance_client):
    client = acceptance_client
    auth = await register(client, "preview-owner")
    other = await register(client, "preview-other")
    draft = await preview(client, auth)
    assert draft["origin"] == "local"
    assert (await get(client, auth, HISTORY))["items"] == []
    assert await get(client, auth, "/api/tasks") == []
    data = selection(draft, 0, 2)
    data["items"][0].update(title="  核对报告  ", priority=3, estimate_hours=0.5)
    for invalid in ([{"position": 0, "title": "  "}], data["items"] * 2,
                    [{"position": 0, "title": "标题", "minutes": 15}],
                    [{"position": 6, "title": "越界"}]):
        assert (await client.post(CONFIRM, headers=auth, json={**data, "items": invalid})).status_code == 422
    assert (await client.post(CONFIRM, headers=other, json=data)).status_code == 404
    changed = {**data, "ticket": draft["ticket"] + "bad"}
    assert (await client.post(CONFIRM, headers=auth, json=changed)).status_code == 422
    assert (await client.get(HISTORY, headers={"Authorization": "Bearer " + draft["ticket"]})).status_code == 401
    results = await asyncio.gather(*(post(client, auth, CONFIRM, json=data) for _ in range(2)))
    assert sorted(row["replayed"] for row in results) == [False, True]
    tasks = await get(client, auth, "/api/tasks")
    assert len(tasks) == 2
    task = next(r for r in tasks if r["title"] == "核对报告")
    assert task["priority"] == 3 and task["estimate_hours"] == 0.5
    assert (await client.put("/api/tasks/" + str(task["id"]), headers=auth, json={"title": "新标题"})).is_success
    # Retry with a changed title and selection. The original receipt wins even after editing a task.
    retry = await post(client, auth, CONFIRM, json=selection(draft))
    assert retry["replayed"] and retry["created"] == 2 and retry["selected"][0]["title"] == "核对报告"
    assert len((await get(client, auth, HISTORY))["items"]) == 1
    assert (await get(client, other, HISTORY))["items"] == []
    assert (await client.post(undo_url(draft), headers=other)).status_code == 404
    result = await post(client, auth, undo_url(draft))
    assert result["undo"] == {"removed": [2], "kept": [{"position": 0, "reason": "已被修改"}]}
    assert (await post(client, auth, undo_url(draft)))["replayed"]
    assert (await post(client, auth, CONFIRM, json=data))["undo"] == result["undo"]
    assert [r["title"] for r in await get(client, auth, "/api/tasks")] == ["新标题"]


async def test_confirm_stale_and_failed_receipt(acceptance_client):
    client = acceptance_client
    auth = await register(client, "stale-batch")
    goal = await post(client, auth, "/api/goals", json={"title": "先核对清单"})
    draft = await preview(client, auth, source=goal)
    assert (await client.put("/api/goals/" + str(goal["id"]), headers=auth, json={"title": "另一个目标"})).is_success
    assert (await client.post(CONFIRM, headers=auth, json=selection(draft))).status_code == 409
    draft = await preview(client, auth, source=goal)
    async with database.engine.begin() as conn:
        await conn.execute(text("""
            CREATE TRIGGER reject_member BEFORE INSERT ON plan_members WHEN NEW.position = 1
            BEGIN SELECT RAISE(ABORT, 'simulated receipt failure'); END
        """))
    with pytest.raises(IntegrityError, match="simulated receipt failure"):
        await client.post(CONFIRM, headers=auth, json=selection(draft))
    assert await get(client, auth, "/api/tasks") == []
    assert (await get(client, auth, HISTORY))["items"] == []
    async with database.engine.begin() as conn:
        await conn.execute(text("DROP TRIGGER reject_member"))
    assert (await post(client, auth, CONFIRM, json=selection(draft)))["created"] == 3
    duplicate = await preview(client, auth, source=goal)
    assert all(item["duplicate"] for item in duplicate["items"])
    result = await post(client, auth, CONFIRM, json=selection(duplicate))
    assert (result["created"], result["skipped"]) == (0, 3)
    await post(client, auth, undo_url(duplicate))
    assert len(await get(client, auth, "/api/tasks")) == 3


async def test_decompose_tree_preserves_downstream_work_and_calendar(acceptance_client):
    client = acceptance_client
    auth = await register(client, "plan-tree")
    end = (dt.date.today().replace(day=1) + dt.timedelta(days=32)).replace(day=1)
    year = await post(client, auth, "/api/tasks", json={"granularity": "year", "title": "阅读", "due_date": str(end)})
    months = await preview(client, auth, "month", year)
    assert months["items"][1]["due_date"] == str(end)
    await post(client, auth, CONFIRM, json=selection(months))
    month = next(r for r in await get(client, auth, "/api/tasks") if r["granularity"] == "month")
    weeks = await preview(client, auth, "week", month)
    await post(client, auth, CONFIRM, json=selection(weeks, 1))
    week = next(r for r in await get(client, auth, "/api/tasks") if r["granularity"] == "week")
    draft = await preview(client, auth, "action", week)
    data = selection(draft)
    data["items"][0]["minutes"] = 28
    assert await get(client, auth, "/api/actions") == []
    await post(client, auth, CONFIRM, json=data)
    actions = await get(client, auth, "/api/actions")
    assert len(actions) == 3 and actions[0]["original_minutes"] == 28
    await post(client, auth, f"/api/actions/{actions[0]['id']}/complete")
    assert (await client.put(f"/api/actions/{actions[1]['id']}", headers=auth, json={"minutes": 17})).is_success
    assert (await post(client, auth, undo_url(draft)))["undo"]["removed"] == [2]
    assert (await post(client, auth, undo_url(weeks)))["undo"]["kept"][0]["reason"] == "已有待办"
    undone = (await post(client, auth, undo_url(months)))["undo"]
    assert len(undone["removed"]) == 1 and undone["kept"][0]["reason"] == "已有子任务"
    assert [a["minutes"] for a in await get(client, auth, "/api/actions")] == [28, 17]


async def test_receipt_restore_maps_targets_and_checks_version(acceptance_client):
    client = acceptance_client
    auth = await register(client, "plan-source")
    other = await register(client, "plan-restored")
    draft = await preview(client, auth)
    await post(client, auth, CONFIRM, json=selection(draft))
    backup = await post(client, auth, "/api/stats/export")
    package = (await client.get("/api/stats/backups/" + backup["file"], headers=auth)).content
    restored = await post(client, other, "/api/stats/import?conflict=restore",
                          files={"file": ("v22.db", package, "application/octet-stream")})
    assert restored["counts"]["plan_members"] == 3
    assert (await post(client, other, undo_url(draft)))["undo"]["removed"] == [0, 1, 2]
    assert await get(client, other, "/api/tasks") == []
    assert len(await get(client, auth, "/api/tasks")) == 3


async def test_preview_rechecks_source_after_agent(acceptance_client, monkeypatch):
    client = acceptance_client
    auth = await register(client, "plan-race")
    goal = await post(client, auth, "/api/goals", json={"title": "整理"})

    async def changed(*args, **kwargs):
        await client.put("/api/goals/" + str(goal["id"]), headers=auth, json={"title": "目标已改"})
        return llm.fallback_tasks("上次", "year"), False

    monkeypatch.setattr(llm, "generate_task_batch", changed)
    response = await client.post(PREVIEW, headers=auth, json={"kind": "year", "source_id": goal["id"]})
    assert response.status_code == 409
    assert await get(client, auth, "/api/tasks") == []


async def test_undo_after_delete_and_reused_task_id_keeps_new_work(acceptance_client):
    client = acceptance_client
    auth = await register(client, "reused-task")
    goal = await post(client, auth, "/api/goals", json={"title": "结项"})
    draft = await preview(client, auth, source=goal)
    await post(client, auth, CONFIRM, json=selection(draft, 0))
    original = (await get(client, auth, "/api/tasks"))[0]
    deleted = await client.delete("/api/tasks/" + str(original["id"]), headers=auth)
    assert deleted.is_success
    replacement = await post(client, auth, "/api/tasks", json={
        "goal_id": goal["id"], "title": "手动添加", "granularity": "year"})
    assert original["id"] == replacement["id"]
    result = await post(client, auth, undo_url(draft))
    assert result["undo"]["kept"] == [{"position": 0, "reason": "项目已移除"}]
    assert (await get(client, auth, "/api/tasks"))[0]["title"] == "手动添加"
