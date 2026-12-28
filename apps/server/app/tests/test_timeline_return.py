"""Opening an original entry should not require replaying every page on return."""
import datetime as dt
from itertools import combinations

from sqlalchemy import delete, insert, select, update

from app import db
from app.models import Entry, EntryCategory, PrivacySetting, User
from .acceptance import acceptance_client, get, register


def position(direction, row):
    return f"&{direction}_at={row['created_at']}&{direction}_id={row['id']}"


def advance(direction, cursor):
    return f"&{direction}_at={cursor['at']}&{direction}_id={cursor['id']}"


async def test_anchor_edges_and_two_way_walk_keep_the_full_period(acceptance_client):
    client = acceptance_client
    headers = await register(client, "timeline-travel")
    others = await register(client, "another-account")
    date = dt.datetime(2025, 12, 31, 23, 59, 59, 876543)
    async with db.SessionLocal() as session:
        uid, other = (await session.scalars(select(User.id).order_by(User.id))).all()
        await session.execute(insert(Entry), [
            dict(user_id=other if i == 18 else uid, title="hidden" if i == 19 else f"log-{i}",
                 categories=["work"], primary_category="work", is_private=i == 19,
                 ai_allowed=i != 16, created_at=date, mood=i % 5 + 1) for i in range(40)
        ] + [
            dict(user_id=uid, title="past the boundary", categories=["work"], primary_category="work",
                 is_private=False, ai_allowed=True, created_at=date + dt.timedelta(seconds=1), mood=1)
        ])
        await session.commit()

    url = "/api/timeline?view=year&date=2025-12-31"
    original = (await get(client, headers, url))["entries"]
    assert len(original) == 39 and "hidden" not in str(original)
    row = original[18]
    assert row["is_private"] and not row["mood"]
    link = f"/api/entries?entry_id={row['id']}&entry_at={row['created_at']}"
    locked, = await get(client, headers, link)
    assert locked["title"] is None and locked["mood"] is None and locked["content"] is None
    for size in (1, 6, 7, 100):
        page_url = f"{url}&limit={size}"
        first = await get(client, headers, page_url + "&edge=first")
        last = await get(client, headers, page_url + "&edge=last")
        assert first["entries"] == original[:size] and not first["previous_cursor"]
        assert last["entries"] == original[-size:] and not last["next_cursor"]
        assert "overview" not in last and "periods" not in first
        centered = await get(client, headers, page_url + position("around", row))
        assert centered["overview"]["entries"] == len(original) and centered["usable_entries"] == 37
        assert row in centered["entries"] and len(centered["entries"]) <= size
        assert (await get(client, others, page_url + position("around", row)))["overview"]["entries"] == 1
        items = centered["entries"].copy()
        for direction, cursor_name in (("before", "previous_cursor"), ("after", "next_cursor")):
            cursor = centered[cursor_name]
            while cursor:
                page = await get(client, headers, page_url + advance(direction, cursor))
                assert page["entries"] and "overview" not in page and "periods" not in page
                assert len(items) < len(original)
                cursor = page[cursor_name]
                if direction == "before":
                    items[:0] = page["entries"]
                else:
                    items.extend(page["entries"])
        assert items == original

    async with db.SessionLocal() as session:
        await session.execute(delete(Entry).where(Entry.id == row["id"]))
        await session.commit()
    around = await get(client, headers, url + "&limit=4" + position("around", row))
    assert around["entries"] == original[16:18] + original[19:21]
    assert around["overview"]["entries"] == 38 and around["usable_entries"] == 37


async def test_reused_id_cannot_open_a_different_original(acceptance_client):
    client = acceptance_client
    headers = await register(client, "timeline-bookmark")
    other = await register(client, "not-the-owner")
    old = dt.datetime(2024, 2, 29, 7, 4, 20, 123456)
    async with db.SessionLocal() as session:
        uid = await session.scalar(select(User.id).where(User.username == "timeline-bookmark"))
        data = dict(user_id=uid, categories=["work"], primary_category="work", title="", created_at=old)
        record = Entry(**data, content="书" * 10000)
        session.add(record)
        await session.commit()
        eid = record.id
    original = (await get(client, headers, "/api/timeline?date=2024-02-29&limit=2"))["entries"][0]
    assert original["title"] == "书" * 40 and original["created_at"] == old.isoformat()
    link = f"/api/entries?entry_id={eid}&entry_at={old.isoformat()}"
    assert len(await get(client, headers, link)) == 1 and not await get(client, other, link)
    async with db.SessionLocal() as session:
        await session.execute(delete(Entry).where(Entry.id == eid))
        data.update(title="replacement", created_at=old + dt.timedelta(microseconds=1))
        session.add(Entry(id=eid, **data))
        await session.commit()
    assert not await get(client, headers, link)
    unlock = f"/api/entries/unlock/{eid}?entry_at={old.isoformat()}"
    assert (await client.post(unlock, headers=headers, json={"pin": "572684"})).status_code == 412
    assert (await get(client, headers, f"/api/entries?entry_id={eid}"))[0]["title"] == "replacement"
    for path in ("/api/entries?entry_at=2020-01-01", link + "Z"):
        assert (await client.get(path, headers=headers)).status_code == 422


async def test_aggregate_matches_unpaged_ai_scope_for_all_category_combinations(acceptance_client):
    client = acceptance_client
    headers = await register(client, "timeline-categories")
    categories = [item.value for item in EntryCategory]
    groups = [list(group) for length in range(len(categories) + 1) for group in combinations(categories, length)]
    rows = [
        dict(categories=group, primary_category=primary, is_private=i % 13 == 0,
             ai_allowed=i % 11 != 0, title=f"note {i}", created_at=dt.datetime(2024, 12, 31, 8),
             mood=i % 5 + 1 if i % 4 else None)
        for primary in categories for i, group in enumerate(groups)]
    async with db.SessionLocal() as session:
        uid = await session.scalar(select(User.id))
        await session.execute(insert(Entry), [dict(user_id=uid, **row) for row in rows])
        await session.commit()

    # Secondary opt-outs, a social opt-in, no exclusions, then no AI at all.
    for allowed in (None, {"social", "study", "diet"}, set(categories), set()):
        async with db.SessionLocal() as session:
            await session.execute(delete(PrivacySetting).where(PrivacySetting.user_id == uid))
            if allowed is not None:
                session.add_all(PrivacySetting(user_id=uid, category=c, ai_allowed=c in allowed) for c in categories)
            await session.commit()
        allowed_set = set(categories) - {"social"} if allowed is None else allowed
        expected = sum(1 for r in rows if not r["is_private"] and r["ai_allowed"]
                       and set(r["categories"] + [r["primary_category"]]) <= allowed_set)
        url = "/api/timeline?view=week&date=2025-01-01"
        full = await get(client, headers, url)
        assert full["period_key"] == "2025-W01"
        page = await get(client, headers, url + "&limit=5&around_at=2024-12-31T08:00&around_id=180")
        assert page["usable_entries"] == full["usable_entries"] == expected
        assert page["periods"] == full["periods"]
        moods = [r["mood"] for r in rows if not r["is_private"] and r["mood"] is not None]
        assert page["overview"] == {"entries": len(rows), "categories": len(categories), "mood": sum(moods) / len(moods)}

    # Both a short and a long private-only period must remain masked and unrated.
    async with db.SessionLocal() as session:
        await session.execute(update(Entry).values(is_private=True))
        await session.commit()
    for size in (1, 100):
        day = await get(client, headers, f"/api/timeline?view=day&date=2024-12-31&limit={size}")
        assert day["usable_entries"] is None
        assert day["overview"] == {"entries": len(rows), "categories": 0, "mood": None}
        assert not any("note" in row["title"] or row["mood"] is not None for row in day["entries"])


async def test_invalid_windows_and_calendar_boundaries(acceptance_client):
    client = acceptance_client
    headers = await register(client, "timeline-bounds")
    url = "/api/timeline?"
    valid = "limit=3&around_at=2024-02-29T08:00&around_id=4"
    for query in ("around_at=2025-01-01&around_id=2", "limit=5&before_id=3", "limit=5&around_at=2024-02-29",
                  "limit=1&before_at=2024-02-29T08:00Z&before_id=5", "edge=first", "limit=50&edge=other",
                  valid + "&edge=last", valid + "&after_at=2024-02-29T08:00&after_id=4",
                  valid + "&before_at=2024-02-29T08:00&before_id=5", "date=9999-12-31"):
        assert (await client.get(url + query, headers=headers)).status_code == 422
    for view in ("day", "week", "month", "year"):
        start = await get(client, headers, f"{url}view={view}&date=0001-01-01&limit=50")
        end = await get(client, headers, f"{url}view={view}&date=9998-12-31&limit=50")
        assert not start["prev"] and not end["next"]
        for data in (start, end):
            assert [r["key"] for r in data["periods"] if r["current"]] == [data["period_key"]]
    month = await get(client, headers, url + "view=month&date=2024-01-31")
    year = await get(client, headers, url + "view=year&date=2024-02-29")
    assert month["next"] == "2024-02-29" and month["prev"] == "2023-12-31"
    assert year["next"] == "2025-02-28" and year["prev"] == "2023-02-28"
