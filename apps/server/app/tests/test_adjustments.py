"""Budget changes are proposals. Only a confirmed and still feasible proposal changes dates."""
import asyncio
import datetime as dt
import itertools
import random

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app import db as database, models
from app.models import Action, PlanMember
from app.services.adjustments import choose, preview
from .acceptance import acceptance_client, get, post, register

PREVIEW = "/api/today/adjust/preview"
CONFIRM = "/api/today/adjust/confirm"


async def sample(client, owner):
    return [await post(client, owner, "/api/actions", json={"title": title, "minutes": minutes})
            for title, minutes in [("整理借阅表", 15), ("查重", 30), ("提交核对清单", 15), ("归档笔记", 30)]]


def budget(**patch):
    return {"date": str(dt.date.today()), "remaining": 45, "tomorrow_limit": 75, **patch}


async def test_rebalance_visible_atomic_retry_and_undo(acceptance_client):
    client = acceptance_client
    auth = await register(client, "reschedule")
    other = await register(client, "other-date")
    items = await sample(client, auth)
    draft = await post(client, auth, PREVIEW, json=budget())
    assert draft["can_confirm"] and draft["today_before"] == 90
    assert draft["today_after"] == draft["tomorrow_after"] == draft["shifted"] == 45
    assert [r["move"] for r in draft["items"]] == [False, False, True, True]
    assert all(r["date"] == draft["day"] for r in await get(client, auth, "/api/actions"))
    body = {"ticket": draft["ticket"]}
    assert (await client.post(CONFIRM, headers=other, json=body)).status_code == 404
    assert (await client.post("/api/plans/confirm", headers=auth, json={
        **body, "items": [{"position": 0, "title": "不可挪用凭证"}]})).status_code == 422
    results = await asyncio.gather(*(post(client, auth, CONFIRM, json=body) for _ in range(2)))
    assert sorted(r["replayed"] for r in results) == [False, True]
    assert (await get(client, auth, "/api/plans/history"))["items"] == []
    assert len((await get(client, auth, "/api/plans/history?adjustments=true"))["items"]) == 1
    after = await get(client, auth, "/api/actions")
    assert all(r["original_date"] == draft["day"] for r in after)
    assert [(a["date"], a["postpone_count"]) for a in after[2:]] == [(draft["tomorrow"], 1)] * 2
    changed = items[-1]["id"]
    assert (await client.put(f"/api/actions/{changed}", headers=auth, json={"minutes": 20})).is_success
    url = "/api/plans/" + draft["batch_key"] + "/undo"
    result = await post(client, auth, url)
    assert result["undo"]["removed"] == [2] and result["undo"]["kept"][0]["reason"] == "已被修改"
    assert (await post(client, auth, url))["replayed"]
    assert (await post(client, auth, CONFIRM, json=body))["undone_at"]
    final = await get(client, auth, "/api/actions")
    assert len(final) == 4 and final[-1]["date"] == draft["tomorrow"] and final[-1]["minutes"] == 20
    assert final[2]["date"] == draft["day"] and final[2]["postpone_count"] == 0


async def test_multi_row_move_keeps_each_persisted_version_for_undo(acceptance_client, monkeypatch):
    client = acceptance_client
    auth = await register(client, "move-together")
    monkeypatch.setattr(models, "_write_tick", dt.datetime.min)
    tick = dt.datetime.combine(dt.date.today(), dt.time(8, 45))
    monkeypatch.setattr(models, "utcnow", lambda: tick)
    await sample(client, auth)
    draft = await post(client, auth, PREVIEW, json=budget())
    await post(client, auth, CONFIRM, json={"ticket": draft["ticket"]})
    async with database.SessionLocal() as session:
        versions = (await session.execute(
            select(PlanMember.version, Action.updated_at).join(Action, PlanMember.action_id == Action.id)
        )).all()
        assert len(versions) == 2
        for receipt, saved in versions:
            assert receipt == saved.isoformat(timespec="microseconds")
    undone = await post(client, auth, f"/api/plans/{draft['batch_key']}/undo")
    assert undone["undo"] == {"removed": [2, 3], "kept": []}
    assert all(row["date"] == draft["day"] for row in await get(client, auth, "/api/actions"))


async def test_guard_bookings_stale_dates_zero_limit_and_untimed(acceptance_client):
    client = acceptance_client
    auth = await register(client, "reschedule-stale")
    items = await sample(client, auth)
    draft = await post(client, auth, PREVIEW, json=budget())
    await post(client, auth, "/api/actions", json={"title": "明天已有安排", "date": draft["tomorrow"], "minutes": 45})
    assert (await client.post(CONFIRM, headers=auth, json={"ticket": draft["ticket"]})).status_code == 409
    blocked = await post(client, auth, PREVIEW, json=budget())
    assert not blocked["can_confirm"] and "ticket" not in blocked and "还差 15 分钟" in blocked["conflicts"][0]
    assert not (await post(client, auth, PREVIEW, json=budget(tomorrow_limit=None)))["can_confirm"]
    await post(client, auth, "/api/actions", json={"title": "无时长", "minutes": 0})
    zero = await post(client, auth, PREVIEW, json=budget(remaining=0, tomorrow_limit=135))
    assert zero["untimed"] == 1 and zero["shifted"] == 90 and zero["can_confirm"]
    assert zero["items"][-1]["fixed"] and not zero["items"][-1]["move"]
    assert (await client.put("/api/today/budget", headers=auth, json={"minutes": 30})).is_success
    assert (await client.post(CONFIRM, headers=auth, json={"ticket": zero["ticket"]})).status_code == 409
    assert (await client.post(PREVIEW, headers=auth, json=budget(locked=[items[-1]["id"] + 9999]))).status_code == 409
    assert (await client.post(PREVIEW, headers=auth, json=budget(date=draft["tomorrow"]))).status_code == 409


async def test_deadline_precedence_focus_and_priority(acceptance_client):
    client = acceptance_client
    auth = await register(client, "reschedule-hard")
    items = await sample(client, auth)
    ids = [i["id"] for i in items]
    option = budget(preferred=[ids[-1]], dependencies=[{"id": ids[-1], "after": ids[2]}])
    preferred = await post(client, auth, PREVIEW, json=option)
    assert [r["move"] for r in preferred["items"]] == [True, True, False, False]
    cycle = {**option, "dependencies": option["dependencies"] + [{"id": ids[2], "after": ids[-1]}]}
    assert (await client.post(PREVIEW, headers=auth, json=cycle)).status_code == 422
    goal = await post(client, auth, "/api/goals", json={"title": "今天交", "deadline": str(dt.date.today())})
    await post(client, auth, "/api/actions", json={"title": "不能挪动", "goal_id": goal["id"], "minutes": 20})
    assert (await client.put("/api/today/focus", headers=auth, json={
        "date": str(dt.date.today()), "action_id": ids[-1], "outcome": "提交"})).is_success
    locked = await post(client, auth, PREVIEW, json=option)
    assert not locked["can_confirm"] and "今天" in locked["conflicts"][0]
    assert [r["fixed"] for r in locked["items"][-3:]] == ["锁定项的前置步骤", "今日重点", "已到截止日"]
    assert all(not r["move"] for r in locked["items"][-3:])


def test_priorities_match_exhaustive_feasible_choices():
    rng = random.Random(20261226)
    for _ in range(150):
        count = rng.randint(2, 8)
        capacity = rng.randint(0, 90)
        minimum = rng.randint(0, capacity)
        rows = [{"id": n, "minutes": rng.choice((5, 10, 15, 25, 30)), "preferred": n % 3 == 0,
                 "fixed": "固定" if rng.randrange(10) == 0 else None, "due": None, "priority": rng.randint(1, 3),
                 "after": rng.choice([None, *range(n)])} for n in range(count)]
        ranks = sorted(rows, key=lambda r: (not r["preferred"], r["priority"], r["id"]))
        possible = []
        for mask in itertools.product([False, True], repeat=count):
            if any((r["fixed"] and not mask[r["id"]]) or
                   (r["after"] is not None and mask[r["id"]] and not mask[r["after"]]) for r in rows):
                continue
            if minimum <= sum(r["minutes"] for r in rows if mask[r["id"]]) <= capacity:
                possible.append(mask)
        actual = choose(rows, capacity, minimum)
        if possible:
            expected = max(possible, key=lambda mask: [mask[r["id"]] for r in ranks])
            assert actual == {i for i in range(count) if expected[i]}
        assert all(r["id"] in actual for r in rows if r["fixed"])
    with pytest.raises(HTTPException):
        choose([{"id": 1, "after": 1}], 0, 0)


async def test_year_boundary_same_priority_and_fixed_tomorrow_capacity(acceptance_client):
    client = acceptance_client
    auth = await register(client, "year-end-adjust")
    uid = (await get(client, auth, "/api/auth/me"))["user_id"]
    day = dt.date(dt.date.today().year + 1, 12, 31)
    tomorrow = day + dt.timedelta(days=1)
    for name, date in (("先录入", day), ("后录入", day), ("元旦已有安排", tomorrow)):
        await post(client, auth, "/api/actions", json={"title": name, "minutes": 30, "date": str(date)})
    options = {"remaining": 30, "tomorrow_limit": 60, "locked": [], "preferred": [], "dependencies": []}
    async with database.SessionLocal() as db:
        result, moved, version = await preview(db, uid, day, options)
        assert result["tomorrow"] == str(tomorrow) and result["tomorrow"].endswith("-01-01")
        assert result["can_confirm"] and result["tomorrow_after"] == 60
        assert [row.title for row in moved] == ["后录入"]
        assert (await preview(db, uid, day, options))[2] == version
        tight, _, _ = await preview(db, uid, day, {**options, "tomorrow_limit": 59})
        assert not tight["can_confirm"] and "还差 1 分钟" in tight["conflicts"][0]


async def test_explain_estimates_without_mixing_goals_or_changing_minutes(acceptance_client):
    client = acceptance_client
    owner = await register(client, "timing-examples")
    uid = (await get(client, owner, "/api/auth/me"))["user_id"]
    goal = await post(client, owner, "/api/goals", json={"title": "借阅清单"})
    other = await post(client, owner, "/api/goals", json={"title": "其他清单"})
    day = dt.date.today()
    await post(client, owner, "/api/actions", json={"title": "查重", "goal_id": goal["id"], "minutes": 40})
    async with database.SessionLocal() as db:
        for ago, value, gid in [(3, 27, goal["id"]), (2, 30, goal["id"]), (1, 36, goal["id"]),
                                (1, 180, other["id"]), (57, 99, goal["id"])]:
            date = day - dt.timedelta(days=ago)
            db.add(Action(user_id=uid, goal_id=gid, title="查重", date=date, status="done",
                          done_at=dt.datetime.combine(date, dt.time(12)), actual_minutes=value, minutes=35))
        await db.commit()
    proposed = await post(client, owner, PREVIEW, json=budget(remaining=30))
    assert proposed["items"][0]["history"] == {"days": 3, "typical": 30, "recent": [27, 30, 36]}
    assert proposed["shifted"] == 40
    confirmed = await post(client, owner, CONFIRM, json={"ticket": proposed["ticket"]})
    assert confirmed["selected"][0]["minutes"] == 40 and "history" not in confirmed["proposed"][0]
