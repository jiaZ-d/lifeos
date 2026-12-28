"""Command palette pagination keeps each section bounded and independently available."""
import datetime as dt

from sqlalchemy import delete
from sqlalchemy.exc import SQLAlchemyError

from app import db
from app.api import search
from app.models import Action, ActionStatus, Entry, EntryCategory, Goal, KnowledgeNote
from .acceptance import acceptance_client, get, post, register
from .test_workspace import add_notebook


URL = "/api/search/quick"


async def fixture(client):
    auth = await register(client, "palette-pages")
    uid = (await get(client, auth, "/api/auth/me"))["user_id"]
    folder = await add_notebook(client, auth)
    stamp = dt.datetime(2026, 1, 1)
    today = dt.date.today()
    async with db.SessionLocal() as session:
        for i in range(29):
            title = f"读书 ÉTÉ 50%_ {i:02d}"
            session.add(Goal(user_id=uid, title=title, created_at=stamp))
            session.add(Action(user_id=uid, title=title, date=today + dt.timedelta(days=i % 3 - 1),
                               status=ActionStatus.done if i % 4 == 0 else ActionStatus.open))
            session.add(KnowledgeNote(user_id=uid, folder_id=folder["id"], title=title if i % 2 else f"札记 {i:02d}",
                                      content_md="读书 50%_ Test 不带回正文", updated_at=stamp))
            session.add(Entry(user_id=uid, title=title, content="内容", categories=["work"],
                              primary_category=EntryCategory.work, is_private=i % 10 == 0))
        await session.commit()
    return auth


async def test_paged_quick_search_matches_all_sections(acceptance_client):
    client = acceptance_client
    auth = await fixture(client)
    other = await register(client, "palette-nobody")
    assert all(not rows for k, rows in (await post(client, other, URL, json={"q": "读书", "scope": "all"})).items()
               if k in search.PREVIEW)

    async def find(scope, after=None, term="读书"):
        result = await post(client, auth, URL, json={"q": term, "scope": scope, "after": after})
        assert not result["failed"] and not result["unavailable"]
        assert "不带回正文" not in str(result)
        return result

    preview = await find("all")
    legacy = await post(client, auth, URL, json={"q": "读书"})
    assert set(preview["more"]) == set(search.PREVIEW) and not preview["next"]
    assert len(legacy["goals"]) == 29 and "next" not in legacy
    for key, count in search.PREVIEW.items():
        assert preview[key] == legacy[key][:count] and len(preview[key]) == count
        rows = []
        after = None
        for _ in range(3):
            part = await find(key, after)
            assert not any(part[k] for k in search.PREVIEW if key != k)
            rows += part[key]
            after = part["next"]
            assert part["more"] == ([key] if after else [])
            if after:
                assert len(part[key]) == 12
            else:
                assert 0 < len(part[key]) < 12
        assert after is None
        assert len(rows) == len({row["id"] for row in rows}) == (26 if key == "entries" else 29)
        assert preview[key] == rows[:count]
        if key == "goals":
            assert rows == legacy[key]
        if key == "entries":
            assert all(int(row["title"][-2:]) % 10 for row in rows)
        if key == "todos":
            today = dt.date.today()

            def rank(row):
                distance = abs((dt.date.fromisoformat(row["date"]) - today).days)
                return row["status"] != "open", distance, -row["id"]

            assert rows == sorted(rows, key=rank)
        if key == "notes":
            assert [int(row["title"][-2:]) for row in rows] == list(range(27, 0, -2)) + list(range(28, -1, -2))
            assert all(set(row) == {"id", "title", "folder"} for row in rows)

    assert len((await find("goals", term="été"))["goals"]) == 12
    assert (await find("notes", term="tEsT"))["notes"]
    assert len((await find("entries", term="读"))["entries"]) == 12
    assert not (await find("entries", term=""))["entries"]
    for key in search.PREVIEW:
        assert (await find(key, term="50%_"))[key]
        assert not (await find(key, term="50%x"))[key]


async def test_palette_position_is_validated_and_does_not_require_the_anchor(acceptance_client):
    client = acceptance_client
    auth = await fixture(client)
    first = await post(client, auth, URL, json={"scope": "notes"})
    cursor = first["next"]
    assert set(cursor) == {"id", "stamp"}
    async with db.SessionLocal() as session:
        await session.execute(delete(KnowledgeNote).where(KnowledgeNote.id == cursor["id"]))
        await session.commit()
    second = await post(client, auth, URL, json={"scope": "notes", "after": cursor})
    assert second["notes"][0]["id"] == cursor["id"] - 1
    assert not {r["id"] for r in first["notes"]} & {r["id"] for r in second["notes"]}
    for body in ({"scope": "all", "after": cursor}, {"scope": "notes", "q": "读书", "after": cursor},
                 {"scope": "entries", "after": {"id": -1}}, {"scope": "goals", "after": {"id": 4}},
                 {"scope": "todos", "after": {"id": 1, "extra": 2}}, {"scope": "unknown"}, {"after": cursor}):
        assert (await client.post(URL, headers=auth, json=body)).status_code == 422, body


async def test_section_failure_is_partial_and_skipped_for_other_scopes(acceptance_client, monkeypatch):
    client = acceptance_client
    auth = await fixture(client)
    calls = []

    async def fail(*args):
        calls.append(True)
        raise SQLAlchemyError("No index")

    monkeypatch.setattr(search, "public_hits", fail)
    found = await post(client, auth, URL, json={"scope": "all", "q": "读书"})
    assert found["failed"] and found["unavailable"] == ["entries"]
    assert found["notes"] and found["goals"] and found["todos"] and not found["entries"]
    found = await post(client, auth, URL, json={"scope": "goals", "q": "读书"})
    assert found["goals"] and not found["failed"] and len(calls) == 1
