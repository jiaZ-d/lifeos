"""Regression cases for interrupted generation, concurrent retries and review inputs."""
import asyncio
import datetime as dt

import pytest
from sqlalchemy import text, update
from sqlalchemy.exc import IntegrityError

from app import db as database
from app.models import Action, ActionStatus
from app.services import llm
from .acceptance import acceptance_client, get, post, register


async def test_concurrent_generation_is_atomic_and_preserves_preview(acceptance_client):
    client = acceptance_client
    auth = await register(client, "retry-plan")
    goal = await post(client, auth, "/api/goals", json={"title": "完成阅读报告"})
    url = "/api/llm/generate-tasks"
    body = {"goal_id": goal["id"], "granularity": "year"}
    preview = await post(client, auth, url, json=body)
    assert preview["degraded"] and len(preview["tasks"]) == 3
    assert await get(client, auth, "/api/tasks") == []
    # Make the second insert fail inside SQLite, after the first insert has succeeded.
    async with database.engine.begin() as conn:
        await conn.execute(text("""
            CREATE TRIGGER fail_next BEFORE INSERT ON tasks WHEN NEW.priority = 2
            BEGIN SELECT RAISE(ABORT, 'simulated write failure'); END
        """))
    with pytest.raises(IntegrityError, match="simulated write failure"):
        await post(client, auth, url, json={**body, "apply": True})
    assert await get(client, auth, "/api/tasks") == []
    async with database.engine.begin() as conn:
        await conn.execute(text("DROP TRIGGER fail_next"))

    async def apply():
        return await post(client, auth, url, json={**body, "apply": True})

    both = await asyncio.gather(apply(), apply())
    assert sorted((r["created"], r["skipped"]) for r in both) == [(0, 3), (3, 0)]
    tasks = await get(client, auth, "/api/tasks")
    assert len(tasks) == 3 and {t["title"] for t in tasks} == {t["title"] for t in preview["tasks"]}
    other = await register(client, "other-owner")
    assert (await client.post(url, headers=other, json={**body, "apply": True})).status_code == 404
    assert await get(client, other, "/api/tasks") == []


async def test_retry_scope_and_calendar(acceptance_client):
    client = acceptance_client
    auth = await register(client, "retry-scope")
    start = dt.date.today().replace(day=1)
    due = (start + dt.timedelta(days=32)).replace(day=1)
    year = await post(client, auth, "/api/tasks",
                      json={"granularity": "year", "title": "阅读", "due_date": str(due)})

    async def split(parent):
        return await post(client, auth, f"/api/tasks/{parent['id']}/decompose", json={})

    months = (await split(year))["children"]
    assert len(months) == 2
    # A user edit must survive another attempt for the same calendar slot.
    changed = await client.put(f"/api/tasks/{months[0]['id']}", headers=auth, json={"title": "我的阶段成果"})
    changed.raise_for_status()
    assert (await split(year))["children"] == []
    weeks = (await split(months[0]))["children"]
    assert len(weeks) == 3 and (await split(months[0]))["skipped"] == 3
    assert len((await split(months[1]))["children"]) == 3
    tasks = await get(client, auth, "/api/tasks")
    assert len(tasks) == 9 and any(t["title"] == "我的阶段成果" for t in tasks)

    url = "/api/llm/generate-actions"
    task = weeks[0]["id"]
    preview = await post(client, auth, url, json={"task_id": task})
    assert await get(client, auth, "/api/actions") == []
    first = preview["actions"][0]["title"]
    yesterday = str(dt.date.today() - dt.timedelta(days=1))
    for when in (yesterday, str(dt.date.today())):
        await post(client, auth, "/api/actions",
                   json={"task_id": task, "date": when, "title": first, "minutes": 17})

    async def apply(task_id):
        return await post(client, auth, url, json={"task_id": task_id, "apply": True})

    both = await asyncio.gather(apply(task), apply(task))
    assert sorted(r["created"] for r in both) == [0, 2]
    assert (await apply(weeks[1]["id"]))["created"] == 3
    actions = await get(client, auth, "/api/actions")
    assert len(actions) == 7
    assert [a["minutes"] for a in actions if a["task_id"] == task and a["title"] == first] == [17, 17]


async def test_parent_change_while_model_runs(acceptance_client, monkeypatch):
    client = acceptance_client
    auth = await register(client, "changed-plan")
    task = await post(client, auth, "/api/tasks", json={"granularity": "week", "title": "原任务"})

    async def changed(*args):
        response = await client.put(f"/api/tasks/{task['id']}", headers=auth, json={"title": "不同的任务"})
        response.raise_for_status()
        return [{"title": "准备", "minutes": 15}, {"title": "提交", "minutes": 15}]

    monkeypatch.setattr(llm, "generate_actions", changed)
    response = await client.post("/api/llm/generate-actions", headers=auth, json={"task_id": task["id"], "apply": True})
    assert response.status_code == 409
    assert await get(client, auth, "/api/actions") == []


async def test_weekly_report_counts_debt_without_completion_time(acceptance_client):
    client = acceptance_client
    auth = await register(client, "weekly-owner")
    other = await register(client, "weekly-other")
    today = dt.date.today()

    async def debt(headers, title, ago):
        row = await post(client, headers, "/api/actions",
                         json={"title": title, "date": str(today - dt.timedelta(days=ago))})
        async with database.SessionLocal() as db:
            await db.execute(update(Action).where(Action.id == row["id"]).values(status=ActionStatus.debt))
            await db.commit()

    await debt(auth, "核对书目", 6)
    await debt(auth, "更早的欠账", 7)
    await debt(other, "别人的欠账", 1)
    done = await post(client, auth, "/api/actions", json={"title": "整理", "minutes": 25})
    await post(client, auth, f"/api/actions/{done['id']}/complete")
    facts = (await get(client, auth, "/api/stats/weekly-report"))["facts"]
    assert "完成行动 1 个" in facts and "预计用时合计 25 分钟" in facts
    assert "欠账 1 项" in facts and "核对书目" in facts
    assert "更早" not in facts and "别人" not in facts


async def test_committed_retry_reuses_cached_result(acceptance_client, monkeypatch):
    client = acceptance_client
    auth = await register(client, "cached-retry")
    goal = await post(client, auth, "/api/goals", json={"title": "读两篇论文"})
    calls = []

    async def respond(messages, force_json):
        calls.append(messages)
        return ('{"tasks":[{"title":"阅读","priority":1,"estimate_hours":2},'
                '{"title":"复查","priority":2,"estimate_hours":1}]}')

    monkeypatch.setattr(llm, "_API_KEY", "test-only")
    monkeypatch.setattr(llm, "_call_glm", respond)
    body = {"goal_id": goal["id"], "granularity": "year", "apply": True}
    first = await post(client, auth, "/api/llm/generate-tasks", json=body)
    repeat = await post(client, auth, "/api/llm/generate-tasks", json=body)
    assert first["created"] == 2 and not first["cached"]
    assert repeat["created"] == 0 and repeat["cached"] and len(calls) == 1
    assert first["tasks"] == repeat["tasks"]
