"""Paging must never turn a summary of an entire period into one of its first screen."""
import datetime as dt

from sqlalchemy import insert

from app import db
from app.models import Entry, PrivacySetting, User
from .acceptance import acceptance_client, register, get


async def test_period_window_counts_ai_scope_cursor_and_ownership(acceptance_client):
    client = acceptance_client
    headers = await register(client, "timeline-window")
    await register(client, "timeline-other")
    async with db.SessionLocal() as session:
        from sqlalchemy import select
        uid, other = (await session.scalars(select(User.id).order_by(User.id))).all()
        session.add(PrivacySetting(user_id=uid, category="study", ai_allowed=False))
        await session.execute(insert(Entry), [
            dict(user_id=uid if i != 12 else other, title="secret" if i == 4 else f"title{i}", is_private=i == 4,
                 categories=["work", "study"] if i == 2 else ["work"], ai_allowed=i != 5,
                 primary_category="social" if i == 6 else "work", mood=(i % 5) + 1,
                 created_at=dt.datetime(2024, 12, 30 if i < 7 else 31, 8))
            for i in range(13)])
        await session.commit()

    for period in ["week", "month", "year", "day"]:
        url = f"/api/timeline?view={period}&date=2024-12-30"
        original = await get(client, headers, url)
        page = await get(client, headers, url + "&limit=3")
        assert original["periods"] == page["periods"]
        for key in ("prev", "next"):
            assert page[key] == original[key]
            assert dt.date.fromisoformat(page[key])
        empty = await get(client, headers, f"/api/timeline?view={period}&date=2020-01-01&limit=3")
        assert empty["next_cursor"] is None and dt.date.fromisoformat(empty["next"])
        assert [p["count"] for p in page["periods"] if p["current"]] == [len(original["entries"])]
        assert page["usable_entries"] == original["usable_entries"] == (None if period == "day" else 8)
        assert page["overview"]["entries"] == len(original["entries"])
        assert page["overview"]["categories"] == 2
        moods = [e["mood"] for e in original["entries"] if e["mood"]]
        assert page["overview"]["mood"] == sum(moods) / len(moods)
        items = []
        while True:
            assert len(page["entries"]) <= 3
            items.extend(page["entries"])
            if not page["next_cursor"]:
                break
            cursor = page["next_cursor"]
            page = await get(client, headers, url + f"&limit=3&after_at={cursor['at']}&after_id={cursor['id']}")
        assert items == original["entries"]
        assert "secret" not in str(items)
    for invalid in ["limit=0", "limit=501", "after_id=1", "limit=1&after_at=2024-01-01T00:00:00"]:
        assert (await client.get("/api/timeline?" + invalid, headers=headers)).status_code == 422
