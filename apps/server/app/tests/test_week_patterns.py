"""Suggestions, confirmation and actual scheduling are independent observations."""
import datetime as dt
from contextlib import closing
import sqlite3

from sqlalchemy import select

from app import db
from app.models import Action, User, WeekFocus, WeekStep, WorkSession
from app.services import weekly
from .acceptance import acceptance_client, get, post, register
from .test_reliability_restore import archive, restore

PLAN = "/api/goals/next-week"
FOUR = "/api/goals/weekly-patterns"


async def test_confirmed_schedule_rejects_stale_date_and_old_snapshots_remain_unknown(acceptance_client, tmp_path):
    client = acceptance_client
    auth = await register(client, "days-source")
    goal = await post(client, auth, "/api/goals", json={"title": "完成第一稿"})
    plan = await get(client, auth, PLAN)
    option, = plan["suggestions"]
    start = dt.date.fromisoformat(plan["start"])
    chosen = str(start + dt.timedelta(days=2))
    item = {**option, "date": chosen, "suggested_date": chosen}
    body = {"start": str(start), "items": [item]}
    conflict = await client.post(PLAN, headers=auth, json=body)
    assert conflict.status_code == 409 and "日期" in conflict.text
    assert not (await get(client, auth, "/api/actions/browse"))["items"]
    item["suggested_date"] = option["date"]
    created, = (await post(client, auth, PLAN, json=body))["created"]
    async with db.SessionLocal() as session:
        action = await session.get(Action, created)
        assert action.goal_id == goal["id"] and str(action.original_date) == chosen
        action.date = start + dt.timedelta(days=5)
        await session.commit()
        summary = await weekly.retrospective(session, action.user_id, start, 0)
        assert summary["choices"] == summary["changed"] == summary["moved"] == 1
    raw = await archive(client, auth)
    await restore(client, await register(client, "days-current"), raw)
    path = tmp_path / "previous.db"
    path.write_bytes(raw)
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("ALTER TABLE actions DROP COLUMN week_suggested_date")
        conn.commit()
    await restore(client, await register(client, "days-previous"), path.read_bytes())
    async with db.SessionLocal() as session:
        for name, count in (("days-current", 1), ("days-previous", 0)):
            uid = await session.scalar(select(User.id).where(User.username == name))
            summary = await weekly.retrospective(session, uid, start, 0)
            assert summary["choices"] == summary["changed"] == count and summary["moved"] == 1
            assert summary["items"][0]["suggested_date"] == (start if count else None)


async def test_four_week_window_counts_distinct_weeks_and_actual_effort(acceptance_client):
    client = acceptance_client
    auth = await register(client, "patterns")
    other = await register(client, "example")
    current = dt.date.today() - dt.timedelta(days=dt.date.today().weekday())
    day = dt.timedelta(days=1)
    times = [current - dt.timedelta(weeks=i) for i in (5, 4, 3, 2, 1, 0)]
    async with db.SessionLocal() as session:
        uid = await session.scalar(select(User.id).where(User.username == "patterns"))
        for i, monday in enumerate(times):
            # The first and last weeks are outside the closed window.
            if i == 3:
                continue
            done = dt.datetime.combine(monday + 2 * day, dt.time(8))
            act = Action(user_id=uid, title="bounded", week_start=monday, date=monday + 2 * day,
                         week_suggested_date=monday if i != 4 else None, original_date=monday + day,
                         status="done", done_at=done, actual_minutes=23)
            session.add(act)
            await session.flush()
            if i == 1:
                session.add(Action(user_id=uid, title="same weekday", week_start=monday,
                                   week_suggested_date=monday, date=monday + day, original_date=monday + day))
                session.add(WorkSession(user_id=uid, action_id=act.id, day=monday - day, minutes=8))
                session.add(WorkSession(user_id=uid, action_id=act.id, day=monday + day, minutes=15))
            focus = WeekFocus(user_id=uid, week_start=monday, focus_date=monday, action_id=act.id,
                              outcome="private outcome", finished_at=done if i == 1 else None)
            session.add(focus)
            await session.flush()
            if i == 1:
                session.add(WeekStep(user_id=uid, focus_id=focus.id, action_id=act.id, selected_on=monday))
        await session.commit()

    data = await get(client, auth, FOUR)
    a, b, c, d = data["weeks"]
    assert a["start"] == str(times[1]) and d["start"] == str(times[4])
    assert a["outcome"] == "delivered" and b["outcome"] == "pending" and c["outcome"] == "unset"
    assert a["completed_steps"] == a["steps"] == b["steps"] == 1
    assert (a["minutes"], b["minutes"], c["minutes"], d["minutes"]) == (15, 23, None, 23)
    assert a["changed"] == a["planned"] == 2 and a["moved"] == a["on_time"] == 1
    assert d["choices"] == 0 and d["moved"] == 1
    assert data["repeated"] == [{"weekday": 0, "weeks": 2}]
    assert "private outcome" not in str(data)
    assert all(w["planned"] == w["steps"] == 0 for w in (await get(client, other, FOUR))["weeks"])
