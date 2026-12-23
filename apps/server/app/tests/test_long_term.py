"""Boundaries, attribution, missing evidence, local capacity and account isolation."""
import datetime as dt

from sqlalchemy import func, select

from app import db as database
from app.models import Action, Goal, GoalSnapshot, Task, User
from app.services.long_term import periods, review
from .acceptance import acceptance_client, get, register

DAY = dt.timedelta(days=1)


def test_periods_cover_leap_day_and_calendar_year():
    today = dt.date(2024, 3, 4)
    months = list(periods(today, "month"))
    assert months[1] == (dt.date(2024, 2, 1), dt.date(2024, 2, 29))
    quarters = list(periods(today, "quarter"))
    assert quarters[0] == (dt.date(2024, 1, 1), today)
    assert quarters[1] == (dt.date(2023, 10, 1), dt.date(2023, 12, 31))
    assert all(later[0] == earlier[1] + DAY for later, earlier in zip(months, months[1:]))


def completed(day, **kwargs):
    return Action(user_id=1, title="One", date=day, status="done",
                  done_at=dt.datetime.combine(day, dt.time(23, 59, 59)), **kwargs)


async def test_snapshot_boundaries_and_paired_time(acceptance_client):
    client = acceptance_client
    await register(client, "owner")
    today = dt.date(2025, 1, 3)
    last = dt.date(2024, 12, 31)
    start = dt.date(2024, 11, 30)
    async with database.SessionLocal() as db:
        for gid in range(1, 6):
            db.add(Goal(id=gid, user_id=1, title=str(gid), tracking="numeric", target=100))
        await db.flush()
        for gid in range(1, 6):
            for day in (start, last):
                if gid == 3 and day == start:
                    continue
                plan = {"title": "Goal " + str(gid), "tracking": "habit" if gid == 4 else "numeric",
                        "target": 80 if gid == 2 and day == start else 100}
                db.add(GoalSnapshot(user_id=1, goal_id=gid, day=day, plan=plan,
                                    actual=100 if day == last and gid in (4, 5) else 40))
        task = Task(user_id=1, goal_id=1, title="Practice", granularity="week")
        db.add(task)
        await db.flush()
        for day in (start + DAY, last - DAY, last):
            db.add(completed(day, task_id=task.id, minutes=20, actual_minutes=40, postpone_count=2,
                             week_start=day - dt.timedelta(days=day.weekday()),
                             week_base_minutes=15, week_suggested_minutes=32))
        db.add_all([completed(last, goal_id=1, minutes=240), completed(last, minutes=15, actual_minutes=23),
                    completed(last + DAY, goal_id=1, actual_minutes=17), completed(today + DAY, actual_minutes=50)])
        await db.commit()
        data = await review(db, 1, today, "month")
        now, dec = data["periods"][:2]
        assert now["done"] == 1 and now["minutes"] == 17
        assert (dec["achieved"], dec["observed"], dec["minutes"], dec["done"]) == (1, 4, 143, 5)
        assert dec["accuracy"] == {"samples": 3, "mae": {"base": 25, "suggested": 8, "confirmed": 20}}
        assert now["accuracy"]["samples"] == 0 and now["accuracy"]["mae"]["base"] is None
        by_goal = {item["id"]: item for item in dec["goals"]}
        assert by_goal[1]["signals"] == ["flat", "underestimated", "delayed"]
        assert by_goal[1]["paired"] == 3 and by_goal[1]["estimated"] == 60
        assert by_goal[2]["reason"] == "changed" and by_goal[2]["change"] is None
        assert by_goal[3]["reason"] == "missing" and by_goal[4]["reason"] == "habit"
        assert by_goal[5]["change"] == 60 and by_goal[None]["minutes"] == 23
        quarter = (await review(db, 1, today, "quarter"))["periods"][1]
        assert quarter["minutes"] == 143 and quarter["goals"][0]["change"] is None
        assert await db.scalar(select(func.count()).select_from(GoalSnapshot)) == 9


async def test_capacity_is_bounded_and_not_automatically_scheduled(acceptance_client):
    client = acceptance_client
    user = await register(client, "personal")
    other = await register(client, "unrelated")
    today = dt.date.today()
    async with database.SessionLocal() as db:
        owner = await db.get(User, 1)
        owner.daily_budget = 55
        db.add_all([Goal(user_id=1, id=i, title="Personal" + str(i), tracking="numeric", target=20,
                         deadline=dt.datetime.combine(today, dt.time())) for i in range(1, 4)])
        await db.flush()
        for weeks in (1, 2, 3):
            for gid in (1, 2, 3):
                db.add(completed(today - dt.timedelta(weeks=weeks), goal_id=gid, minutes=15, actual_minutes=25))
        action = Action(user_id=1, title="Delayed", date=today, goal_id=1, minutes=20, postpone_count=3)
        db.add(action)
        await db.commit()
        result = (await get(client, user, "/api/stats/long-term"))["today"]
        assert result["typical"] == 75 and result["basis"] == "weekday"
        assert result["budget"]["remaining"] == 35
        assert [s["minutes"] for s in result["suggestions"]] == [25, 10]
        assert [s["id"] for s in result["suggestions"]] == [2, 3]
        assert result["delayed"][0]["title"] == "Delayed"
        assert await db.scalar(select(func.count()).select_from(Action)) == 10
        action.minutes = 0
        await db.commit()
        assert not (await review(db, 1, today, "month"))["today"]["suggestions"]
        action.minutes = 20
        owner.daily_budget = 0
        await db.commit()
        advice = (await review(db, 1, today, "month"))["today"]
        assert not advice["suggestions"] and advice["budget"]["remaining"] == 0
    empty = await get(client, other, "/api/stats/long-term?unit=quarter")
    assert len(empty["periods"]) == 4 and all(not item["goals"] for item in empty["periods"])
    assert empty["today"]["typical"] is None and not empty["today"]["delayed"]
    assert (await client.get("/api/stats/long-term?unit=week", headers=user)).status_code == 422
