"""Recommendation evidence is read-only, owner-scoped and dated by what it measures."""
import datetime as dt

from sqlalchemy import event

from app import db as database
from app.models import Action, Goal, Task, WeekFocus, WorkSession
from app.services.priorities import recommend
from app.services.progress import Progress
from .acceptance import acceptance_client, get, post, register


def goal(key, **overrides):
    values = dict(user_id=1, id=key, title=f"Goal {key}", tracking="numeric", target=100,
                  created_at=dt.datetime(2024, 1, 1))
    return Goal(**{**values, **overrides})


def completed(day, **values):
    return Action(user_id=1, title="Work", date=day, status="done",
                  done_at=dt.datetime.combine(day, dt.time.max), **values)


async def test_calendar_evidence_uses_dates_and_task_owner(acceptance_client):
    await register(acceptance_client, "employee")
    await register(acceptance_client, "another")
    today = dt.date(2024, 3, 1)  # Friday, with a leap day in the same week.
    leap = dt.date(2024, 2, 29)
    monday = dt.date(2024, 2, 26)
    prior = dt.date(2024, 2, 25)
    async with database.SessionLocal() as db:
        db.add_all([goal(1, current_value=40), goal(2, status="paused"), goal(3, user_id=2)])
        await db.flush()
        task = Task(user_id=1, goal_id=1, title="Task", granularity="month")
        db.add(task)
        await db.flush()
        segmented = completed(today, task_id=task.id, goal_id=2, actual_minutes=35)
        pending = Action(user_id=1, title="Reuse", date=today, goal_id=1, original_date=prior, postpone_count=2)
        db.add_all([
            segmented, pending, completed(monday, goal_id=1, actual_minutes=10),
            completed(leap, goal_id=1), completed(prior, goal_id=1),
            completed(dt.date(2024, 2, 1), goal_id=1), completed(dt.date(2024, 1, 31), goal_id=1),
            completed(today + dt.timedelta(days=1), goal_id=1, actual_minutes=450),
            Action(user_id=1, title="Waiting", date=leap, status="waiting", goal_id=1),
            Action(user_id=1, title="Debt", date=today, status="debt", goal_id=1),
            Action(user_id=1, title="Removed", date=prior, status="given_up", goal_id=1),
            Action(user_id=1, title="Later", date=dt.date(2024, 3, 4), goal_id=1),
            Action(user_id=2, title="Other account", date=today, goal_id=3),
        ])
        await db.flush()
        db.add_all([WorkSession(user_id=1, action_id=segmented.id, day=leap, minutes=25),
                    WorkSession(user_id=1, action_id=segmented.id, day=today, minutes=10),
                    WorkSession(user_id=1, action_id=pending.id, day=today, minutes=4)])
        await db.commit()
        result = await recommend(db, 1, today)
        month, week = result["month"], result["week"]
        assert (month["previous_start"], month["previous_end"]) == ("2024-02-01", "2024-02-29")
        assert (week["start"], week["end"]) == ("2024-02-26", "2024-03-03")
        assert month["eligible_count"] == week["eligible_count"] == 1
        [m], [w] = month["items"], week["items"]
        assert m["evidence"] == dict(current_done=1, previous_done=4, previous_unfinished=2,
                                     pending=2, postponed=2, minutes=14, progress=40, gap=None, deadline=None)
        assert w["evidence"] == dict(current_done=3, previous_done=1, previous_unfinished=1,
                                     pending=1, postponed=2, minutes=49, progress=40, gap=None, deadline=None)
        assert m["pending_action_id"] == w["pending_action_id"] == pending.id
        assert m["pending_title"] == w["pending_title"] == "Reuse"
        assert "顺延" in w["adjustment"]
        [other] = (await recommend(db, 2, today))["week"]["items"]
        assert other["goal_id"] == 3 and other["pending_title"] == "Other account"
        assert other["evidence"]["minutes"] is None and other["evidence"]["current_done"] == 0


async def test_explicit_focus_deadlines_and_period_rollover(acceptance_client):
    await register(acceptance_client, "priorities")
    today = dt.date(2025, 1, 1)
    async with database.SessionLocal() as db:
        db.add_all([goal(1), goal(2, deadline=dt.datetime(2024, 12, 30)),
                    goal(3, deadline=dt.datetime(2025, 1, 31)),
                    goal(4, deadline=dt.datetime(2025, 3, 1), current_value=10),
                    goal(5, tracking="habit", target=4), goal(6, status="abandoned"),
                    goal(7, current_value=100), goal(8, status="done")])
        await db.flush()
        chosen = Action(user_id=1, goal_id=1, date=today, title="Explicit step")
        db.add_all([Action(user_id=1, goal_id=1, date=today, title="Older step"), chosen])
        await db.flush()
        focus = WeekFocus(user_id=1, goal_id=1, week_start=dt.date(2024, 12, 30),
                          focus_date=today, outcome="Finish", action_id=chosen.id)
        db.add(focus)
        await db.commit()
        results = await recommend(db, 1, today)
        month, week = results["month"], results["week"]
        assert (month["previous_start"], month["previous_end"]) == ("2024-12-01", "2024-12-31")
        assert (week["start"], week["end"]) == ("2024-12-30", "2025-01-05")
        assert week["eligible_count"] == 5
        assert [i["goal_id"] for i in month["items"]] == [2, 3, 4]
        assert [i["goal_id"] for i in week["items"]] == [1, 2]
        assert week["items"][0]["pending_action_id"] == chosen.id
        assert week["focus"] == {"goal_id": 1, "outcome": "Finish", "finished": False}
        assert "本周重点" in week["items"][0]["reason"]
        assert month["items"][2]["evidence"]["gap"] < 0 and "落后" in month["items"][2]["reason"]
        focus.finished_at = dt.datetime.combine(today, dt.time())
        await db.commit()
        week = (await recommend(db, 1, today))["week"]
        assert week["items"][0]["goal_id"] == 2 and week["focus"]["finished"] is True


async def test_standalone_focus_and_unfinished_choices(acceptance_client):
    await register(acceptance_client, "focus-owner")
    today = dt.date(2025, 6, 4)
    monday = dt.date(2025, 6, 2)
    async with database.SessionLocal() as db:
        db.add(WeekFocus(user_id=1, week_start=monday, focus_date=today, outcome="个人成果"))
        await db.commit()
        week = (await recommend(db, 1, today))["week"]
        assert not week["items"] and week["focus"] == dict(goal_id=None, outcome="个人成果", finished=False)
        db.add_all([goal(1), goal(2, tracking="plan", target=None), goal(3)])
        await db.flush()
        db.add_all([
            Action(user_id=1, goal_id=1, title="Later", date=dt.date(2025, 6, 7)),
            Action(user_id=1, goal_id=1, title="Nearer", date=dt.date(2025, 6, 5)),
            Task(user_id=1, goal_id=2, title="Existing plan", granularity="month"),
            Action(user_id=1, goal_id=3, title="Waiting", date=dt.date(2025, 5, 30), status="waiting"),
        ])
        await db.commit()
        result = await recommend(db, 1, today)
        by_id = {i["goal_id"]: i for i in result["month"]["items"]}
        assert by_id[1]["pending_title"] == "Nearer" and by_id[1]["evidence"]["pending"] == 2
        assert "已有计划" in by_id[2]["adjustment"] and "拆分" not in by_id[2]["adjustment"]
        assert by_id[3]["pending_action_id"] is None and "等待" in by_id[3]["adjustment"]
        assert (await recommend(db, 1, monday + dt.timedelta(weeks=1)))["week"]["focus"] is None


async def test_reuses_workspace_tree_with_bounded_read_only_queries(acceptance_client):
    await register(acceptance_client, "workspace")
    today = dt.date(2026, 1, 1)
    async with database.SessionLocal() as db:
        assert not (await recommend(db, 1, today))["month"]["items"]
        db.add_all([goal(i) for i in range(1, 101)])
        await db.flush()
        db.add(Action(user_id=1, goal_id=100, date=today, title="Only available"))
        await db.commit()
        plan = await Progress.load(db, 1)
        goals = await plan.goals(db, 1, today)
        statements = []

        def trace(_, __, statement, *args):
            statements.append(statement)

        event.listen(database.engine.sync_engine, "before_cursor_execute", trace)
        try:
            result = await recommend(db, 1, today, goals)
        finally:
            event.remove(database.engine.sync_engine, "before_cursor_execute", trace)
        assert len(statements) <= 5
        assert all(sql.startswith("SELECT") and "FROM goals" not in sql and "FROM tasks" not in sql
                   for sql in statements)
        assert result == await recommend(db, 1, today, list(reversed(goals)))
        assert [i["rank"] for i in result["month"]["items"]] == [1, 2, 3]
        assert [i["goal_id"] for i in result["week"]["items"]] == [100, 1]
        item = result["week"]["items"][1]
        assert item["pending_title"] is item["pending_action_id"] is None
        assert "停滞" not in item["reason"] and item["evidence"]["minutes"] is None
        assert item["adjustment"] == ""


async def test_month_choice_honors_week_commitment_expiry_and_feedback(acceptance_client):
    await register(acceptance_client, "month-owner")
    today = dt.date(2025, 1, 1)  # Monday belongs to December, but the January choice applies.
    async with database.SessionLocal() as db:
        db.add_all([goal(1, deadline=dt.datetime(2025, 1, 1)), goal(2), goal(3), goal(4, status="paused")])
        await db.flush()
        db.add(completed(today, goal_id=2))
        await db.commit()
        plan = await Progress.load(db, 1)
        goals = await plan.goals(db, 1, today)
        by_id = {g["id"]: g for g in goals}
        by_id[2]["priority_month"] = "2024-12-01"
        by_id[3]["priority_month"] = by_id[4]["priority_month"] = "2025-01-01"
        selected = await recommend(db, 1, today, goals)
        assert [i["goal_id"] for i in selected["month"]["items"]] == [3, 1, 2]
        assert selected["month"]["items"][0]["reason"] == "你已选为本月重点"
        assert [i["goal_id"] for i in selected["week"]["items"]] == [1, 3]
        assert selected["week"]["items"][1]["reason"] == "延续本月重点"
        assert "今天" in selected["week"]["items"][0]["adjustment"]

        focus = WeekFocus(user_id=1, goal_id=3, week_start=dt.date(2024, 12, 30),
                          focus_date=today, outcome="本周一小步")
        db.add(focus)
        await db.commit()
        weekly = (await recommend(db, 1, today, goals))["week"]["items"]
        assert [i["goal_id"] for i in weekly] == [3, 1]
        assert "本周要交付" in weekly[0]["adjustment"]
        db.add(completed(today, goal_id=3))
        focus.finished_at = dt.datetime.combine(today, dt.time(18))
        await db.commit()
        delivered = await recommend(db, 1, today, goals)
        assert [i["goal_id"] for i in delivered["week"]["items"]] == [1, 2]
        assert delivered["month"]["items"][0]["goal_id"] == 3
        [done] = (await recommend(db, 1, today, [by_id[3]]))["week"]["items"]
        assert done["reason"] == "本周成果已交付" and "暂不追加" in done["adjustment"]
        assert "拆分" not in done["adjustment"]

        by_id[3]["priority_month"] = "2024-12-01"
        expired = await recommend(db, 1, today, goals)
        assert expired["month"]["items"][0]["goal_id"] == 1
        assert not any("本月重点" in item["reason"] for item in expired["month"]["items"])


async def test_habit_progress_counts_days_and_resets_on_monday(acceptance_client):
    await register(acceptance_client, "habits")
    sunday = dt.date(2025, 6, 8)
    async with database.SessionLocal() as db:
        db.add(goal(1, tracking="habit", target=4))
        await db.flush()
        db.add_all([completed(sunday, goal_id=1), completed(sunday, goal_id=1)])
        await db.commit()
        current = await recommend(db, 1, sunday)
        [item] = current["week"]["items"]
        assert item["evidence"]["progress"] == 25 and item["evidence"]["current_done"] == 2
        assert "剩余天数不足" in item["adjustment"]
        following = await recommend(db, 1, sunday + dt.timedelta(days=1))
        [item] = following["week"]["items"]
        assert item["evidence"]["progress"] == 0 and item["evidence"]["previous_done"] == 2
        assert "还需打卡 4 天" in item["adjustment"]
        assert "落后" not in following["month"]["items"][0]["reason"]


async def test_workspace_opt_in_preserves_plan_and_tracks_actual_completion(acceptance_client):
    client = acceptance_client
    headers = await register(client, "calendar")
    path = "/api/goals/workspace"
    assert "priorities" not in await get(client, headers, path)
    url = path + "?priorities=true"
    start = await get(client, headers, url)
    assert start["auto_plan_goal_ids"] == []
    previous = start["priorities"]["week"]["previous_end"]
    g = await post(client, headers, "/api/goals", json={
        "title": "读书", "tracking": "numeric", "unit": "页", "target": 30})
    action = await post(client, headers, "/api/actions", json={
        "title": "读第一章", "goal_id": g["id"], "date": previous})
    assert action["original_date"] == previous
    item_url = f"/api/actions/{action['id']}"
    moved = await client.put(item_url, headers=headers, json={"date": start["date"], "version": action["version"]})
    assert moved.raise_for_status().json()["original_date"] == previous
    first = await get(client, headers, url)
    assert first == await get(client, headers, url)
    [item] = first["priorities"]["week"]["items"]
    assert item["evidence"]["previous_unfinished"] == 1 and item["pending_action_id"] == action["id"]
    assert not first["tasks"] and first["auto_plan_goal_ids"] == []
    assert len(await get(client, headers, "/api/actions")) == 1
    await post(client, headers, item_url + "/complete")
    [after] = (await get(client, headers, url))["priorities"]["week"]["items"]
    assert after["pending_action_id"] is None and after["evidence"]["previous_unfinished"] == 0
    assert after["evidence"]["current_done"] == 1 and after["evidence"]["previous_done"] == 0
    assert "更新累计值" in after["adjustment"]
