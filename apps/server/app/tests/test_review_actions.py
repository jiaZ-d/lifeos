"""An explicit choice may reuse today's work, never add or count it twice."""
import asyncio
import datetime as dt

from sqlalchemy import event, select

from app import db
from app.models import Action, ActionStatus, GoalSnapshot, WorkSession
from app.services import llm
from .acceptance import acceptance_client, get, post, register


async def prepare(client, name, **fields):
    auth = await register(client, name)
    gid = (await post(client, auth, "/api/goals", json={"title": name, **fields}))["id"]
    return auth, gid, f"/api/goals/{gid}/review"


def choose(review, **fields):
    return {"day": review["day"], "revision": review["choices"]["revision"], **fields}


async def test_link_today_without_changing_action_or_denominator(acceptance_client):
    c = acceptance_client
    auth, gid, path = await prepare(c, "link-today")
    task = await post(c, auth, "/api/tasks", json={"goal_id": gid, "title": "核对", "granularity": "week"})
    step = await post(c, auth, "/api/actions", json={"task_id": task["id"], "title": "确认尾款", "minutes": 33})
    original = await get(c, auth, "/api/actions")
    assert (await c.put("/api/today/budget", headers=auth, json={"minutes": 30})).is_success
    request = await c.post(path, headers=auth)
    assert request.headers["cache-control"] == "no-store"
    data = request.json()
    assert data["choices"]["budget"] == {"used": 33, "remaining": 0, "limit": 30}
    assert data["choices"]["existing"] == [{"title": "确认尾款", "id": step["id"], "minutes": 33, "postponed": 0}]
    link = choose(data, action_id=step["id"])
    result = await post(c, auth, path + "/link", json=link)
    assert result == {"action_id": step["id"], "decision": "accepted"}
    assert (await c.post(path + "/link", headers=auth, json=link)).status_code == 409
    assert await get(c, auth, "/api/actions") == original
    revised = await post(c, auth, path)
    assert revised["goal"] == data["goal"] and revised["choices"] is None
    assert revised["monitoring"][0]["source"] == "existing"
    assert revised["monitoring"][0]["today_id"] == step["id"]
    await post(c, auth, f"/api/actions/{step['id']}/complete")
    complete = await post(c, auth, path)
    assert complete["monitoring"][0]["status"] == "done"
    assert complete["goal"]["progress"] == 1
    assert complete["follow_up"]["pending"] == 1


async def test_link_requires_eligible_action_and_fresh_version(acceptance_client):
    c = acceptance_client
    auth, gid, path = await prepare(c, "link-check", tracking="numeric", target=20)
    foreign, other, _ = await prepare(c, "other-owner")
    tomorrow = (dt.date.today() + dt.timedelta(days=1)).isoformat()
    mine = {"goal_id": gid}
    ids = []
    for user, fields in [(foreign, {"goal_id": other}), (auth, {}), (auth, {**mine, "date": tomorrow}),
                         (auth, mine), (auth, mine)]:
        row = await post(c, user, "/api/actions", json={**fields, "title": f"安排{len(ids)}"})
        ids.append(row["id"])
    await post(c, auth, f"/api/actions/{ids[-2]}/complete")
    view = await post(c, auth, path)
    assert view["choices"]["eligible"] == 1
    for aid in ids[:-1]:
        response = await c.post(path + "/link", headers=auth, json=choose(view, action_id=aid))
        assert response.status_code == 409
    assert (await c.put(f"/api/actions/{ids[-1]}", headers=auth, json={"title": "修改了安排"})).is_success
    stale = choose(view, action_id=ids[-1])
    assert (await c.post(path + "/link", headers=auth, json=stale)).status_code == 409
    assert (await c.post(path + "/link", headers=foreign, json=stale)).status_code == 409
    fresh = await post(c, auth, path)
    assert fresh["decision"] is None
    await post(c, auth, path + "/link", json=choose(fresh, action_id=ids[-1]))
    assert (await post(c, auth, path))["monitoring"][0]["title"] == "修改了安排"


async def test_plan_compares_after_insertion_and_still_rejects_later_edits(acceptance_client):
    c = acceptance_client
    auth, gid, path = await prepare(c, "new-denominator")
    for title in ("完成", "进行中"):
        row = await post(c, auth, "/api/actions", json={"goal_id": gid, "title": title})
        if title == "完成":
            await post(c, auth, f"/api/actions/{row['id']}/complete")
    view = await post(c, auth, path)
    assert view["goal"]["progress"] == .5
    step = await post(c, auth, path + "/decision", json=choose(
        view, title="检查附录", decision="accepted", source="local", minutes=8))
    aid = step["action_id"]
    today = dt.date.today()
    async with db.SessionLocal() as session:
        observed = await session.scalar(select(GoalSnapshot).where(GoalSnapshot.goal_id == gid))
        assert observed.actual == 33.3 and observed.decision_context["actual"] == 50
        assert observed.decision_context["after_add"]["actual"] == 33.3
        observed.day = today - dt.timedelta(days=7)
        action = await session.get(Action, aid)
        assert action.minutes == 8
        action.done_at = dt.datetime.combine(today - dt.timedelta(days=1), dt.time(12))
        action.status = ActionStatus.done
        await session.commit()
    follow = (await post(c, auth, path))["follow_up"]["items"][0]
    assert follow["baseline"] == "after_add" and follow["result"] == "done"
    assert follow["change"] == 33.4 and not follow["reason"]
    await post(c, auth, "/api/actions", json={"goal_id": gid, "title": "变更计划"})
    later = (await post(c, auth, path))["follow_up"]["items"][0]
    assert later["reason"] == "changed" and later["change"] is None


async def test_race_existing_vs_new_only_one_wins(acceptance_client):
    c = acceptance_client
    auth, gid, path = await prepare(c, "review-race")
    step = await post(c, auth, "/api/actions", json={"goal_id": gid, "title": "原安排"})
    data = await post(c, auth, path)
    results = await asyncio.gather(
        c.post(path + "/link", headers=auth, json=choose(data, action_id=step["id"])),
        c.post(path + "/decision", headers=auth, json=choose(data, decision="accepted", title="新安排")))
    assert sorted(r.status_code for r in results) == [200, 409]
    assert len(await get(c, auth, "/api/actions")) == (1 if results[0].is_success else 2)
    assert len((await post(c, auth, path))["monitoring"]) == 1


async def test_reservation_duplicate_limit_and_stale_preview(acceptance_client):
    c = acceptance_client
    auth, gid, path = await prepare(c, "today-budget", tracking="numeric", target=30)
    today = dt.date.today()
    step = await post(c, auth, "/api/actions", json={"title": "原安排", "minutes": 15, "goal_id": gid})
    async with db.SessionLocal() as session:
        first = await session.get(Action, step["id"])
        session.add(Action(user_id=first.user_id, title="两天任务", minutes=10, date=today - dt.timedelta(days=1),
                           reserve_date=today, reserve_minutes=13))
        await session.commit()
    assert (await c.put("/api/today/budget", headers=auth, json={"minutes": 40})).is_success
    view = await post(c, auth, path)
    assert view["choices"]["budget"] == {"limit": 40, "used": 28, "remaining": 12}
    for title, minutes in [("原安排 ", 2), ("新安排", 13)]:
        response = await c.post(path + "/decision", headers=auth, json=choose(
            view, decision="accepted", title=title, minutes=minutes))
        assert response.status_code == 409
    assert (await c.put("/api/today/budget", headers=auth, json={"minutes": 38})).is_success
    stale = choose(view, decision="accepted", title="核对一次", minutes=10)
    assert (await c.post(path + "/decision", headers=auth, json=stale)).status_code == 409
    fresh = await post(c, auth, path)
    assert fresh["decision"] is None and fresh["choices"]["budget"]["remaining"] == 10
    await post(c, auth, path + "/decision", json=choose(fresh, decision="accepted", title="核对一次", minutes=10))


async def test_effort_and_today_details_stay_local(acceptance_client, monkeypatch):
    c = acceptance_client
    auth, gid, path = await prepare(c, "local-only", tracking="numeric", target=30)
    today = dt.date.today()
    step = await post(c, auth, "/api/actions", json={"goal_id": gid, "title": "这条待办不发给模型"})
    async with db.SessionLocal() as session:
        action = await session.get(Action, step["id"])
        for ago in (0, 6, 7):
            session.add(WorkSession(user_id=action.user_id, action_id=action.id, day=today - dt.timedelta(days=ago),
                                    minutes=19, note="工作片段不发送"))
        await session.commit()
    calls = []

    async def model(func, system, payload, options, db):
        calls.append(payload)
        return {"action": "复核数字"}

    monkeypatch.setattr(llm, "generate_json", model)
    view = await post(c, auth, path)
    assert view["evidence"]["recorded_minutes"] == 38 and view["evidence"]["facts"]["completed"] == 0
    await post(c, auth, path + "?ai=true", json={"revision": view["choices"]["revision"]})
    assert len(calls) == 1
    assert not any(word in calls[0] for word in ["工作片段", "这条待办", "recorded_minutes", "revision", "existing"])
    assert (await c.put(f"/api/goals/{gid}", headers=auth, json={"current_value": 1})).is_success
    stale = choose(view, title="录入", decision="accepted")
    assert (await c.post(path + "?ai=true", headers=auth, json=stale)).status_code == 409
    assert (await c.post(path + "/decision", headers=auth, json=stale)).status_code == 409
    assert len(calls) == 1 and (await post(c, auth, path))["decision"] is None


async def test_rolled_over_action_cannot_be_attributed_twice(acceptance_client):
    c = acceptance_client
    auth, gid, path = await prepare(c, "attribute-once")
    step = await post(c, auth, "/api/actions", json={"goal_id": gid, "title": "旧计划"})
    data = await post(c, auth, path)
    await post(c, auth, path + "/link", json=choose(data, action_id=step["id"]))
    async with db.SessionLocal() as session:
        row = await session.scalar(select(GoalSnapshot).where(GoalSnapshot.goal_id == gid))
        row.day -= dt.timedelta(days=1)
        await session.commit()
    view = await post(c, auth, path)
    assert view["choices"]["existing"] == []
    assert view["monitoring"][0]["today_id"] == step["id"]
    assert (await c.post(path + "/link", headers=auth,
                         json=choose(view, action_id=step["id"]))).status_code == 409

async def test_revisit_read_only_until_values_change(acceptance_client):
    c = acceptance_client
    auth, gid, path = await prepare(c, "read-stable", tracking="numeric", target=50)
    first = await post(c, auth, path)
    writes = []

    def watch(_, __, sql, *args):
        if sql.strip().upper().startswith(("INSERT", "UPDATE", "DELETE")):
            writes.append(sql)

    event.listen(db.engine.sync_engine, "before_cursor_execute", watch)
    try:
        repeated = await post(c, auth, path)
        assert repeated == first and not writes
        assert (await c.put(f"/api/goals/{gid}", headers=auth, json={"current_value": 10})).is_success
        writes.clear()
        revised = await post(c, auth, path)
        assert len(writes) == 1 and revised["history"][-1]["actual"] == 20
        writes.clear()
        assert await post(c, auth, path) == revised and not writes
    finally:
        event.remove(db.engine.sync_engine, "before_cursor_execute", watch)


async def test_habit_uses_a_preparation_after_today_and_tree_scope(acceptance_client, monkeypatch):
    c = acceptance_client
    auth, gid, path = await prepare(c, "habit-once", tracking="habit", target=7)
    task = await post(c, auth, "/api/tasks", json={"goal_id": gid, "title": "打卡", "granularity": "week"})
    for link in [{"task_id": task["id"]}, {"goal_id": gid}]:
        item = await post(c, auth, "/api/actions", json={**link, "title": "步行"})
        await post(c, auth, f"/api/actions/{item['id']}/complete")
    data = await post(c, auth, path)
    assert data["habit_done"] and "下一次" in data["suggestion"]
    assert data["goal"] == (await get(c, auth, "/api/goals"))[0]
    assert data["goal"]["current_value"] == 1

    async def model(func, system, payload, options, db):
        assert "准备" in system and "不要建议今天再次打卡" in system
        return {"action": "准备步行鞋"}

    monkeypatch.setattr(llm, "generate_json", model)
    reply = await post(c, auth, path + "?ai=true", json={"revision": data["choices"]["revision"]})
    assert reply["source"] == "ai" and reply["suggestion"] == "准备步行鞋"


async def test_review_decisions_round_trip_with_remapped_ids(acceptance_client):
    c = acceptance_client
    auth, first, path = await prepare(c, "review-export")
    target = await register(c, "review-import")
    source = await post(c, auth, "/api/actions", json={"goal_id": first, "title": "核对待办"})
    await post(c, auth, path + "/link", json=choose(await post(c, auth, path), action_id=source["id"]))
    second = (await post(c, auth, "/api/goals", json={"title": "计划变化"}))["id"]
    new_path = f"/api/goals/{second}/review"
    await post(c, auth, new_path + "/decision", json=choose(
        await post(c, auth, new_path), title="新计划", decision="accepted", minutes=10))
    backup = await post(c, auth, "/api/stats/export")
    content = (await c.get("/api/stats/backups/" + backup["file"], headers=auth)).content
    await post(c, target, "/api/stats/import?conflict=restore",
               files={"file": ("goal-review.db", content, "application/octet-stream")})
    goals = {g["title"]: g for g in await get(c, target, "/api/goals")}
    restored = goals["review-export"]["id"]
    linked = await post(c, target, f"/api/goals/{restored}/review")
    assert restored != first and linked["action_id"] != source["id"]
    assert linked["monitoring"][0]["source"] == "existing"
    assert linked["monitoring"][0]["today_id"] == linked["action_id"]
    current = goals["计划变化"]
    async with db.SessionLocal() as session:
        snapshot = await session.scalar(select(GoalSnapshot).where(GoalSnapshot.goal_id == current["id"]))
        assert snapshot.decision_context["after_add"]["plan"]["plan_version"] == current["plan_version"]
    assert (await c.delete(f"/api/actions/{linked['action_id']}", headers=target)).is_success
    assert (await post(c, target, f"/api/goals/{restored}/review"))["monitoring"][0]["status"] == "deleted"
    assert (await post(c, auth, path))["monitoring"][0]["status"] == "open"


async def test_reuse_is_bounded_and_only_open_today_is_offered(acceptance_client):
    c = acceptance_client
    auth, gid, path = await prepare(c, "recent-review")
    tasks = []
    for i in range(7):
        step = await post(c, auth, "/api/actions", json={"title": f"步骤{i}", "goal_id": gid, "minutes": 3})
        tasks.append(step["id"])
    async with db.SessionLocal() as session:
        (await session.get(Action, tasks[-1])).postpone_count = 2
        (await session.get(Action, tasks[-2])).status = ActionStatus.waiting
        await session.commit()
    view = await post(c, auth, path)
    options = view["choices"]
    assert options["eligible"] == 6 and options["budget"]["used"] == 18
    assert [a["id"] for a in options["existing"]] == [tasks[-1], *tasks[:4]]
    hidden = choose(view, action_id=tasks[4])
    assert (await c.post(path + "/link", headers=auth, json=hidden)).status_code == 409
    assert (await c.post(path + "/decision", headers=auth, json=choose(
        view, decision="accepted", title="步骤4"))).status_code == 409
    assert (await post(c, auth, path))["decision"] is None
