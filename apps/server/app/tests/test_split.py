"""A split is one action with two planned portions, never a second completion."""
import datetime as dt

from sqlalchemy import text

from .. import db as database
from .test_continuity import pause
from .acceptance import acceptance_client, get, post, register
from .test_reliability_restore import archive, restore

PREVIEW = "/api/today/adjust/preview"
CONFIRM = "/api/today/adjust/confirm"


async def fixture(c, h):
    today = dt.date.today()
    focus = await c.put("/api/today/focus", headers=h, json={
        "date": str(today), "title": "核对清单", "minutes": 60, "outcome": "提交报告"})
    assert focus.is_success
    return focus.json()["action_id"], {"date": str(today), "remaining": 15, "tomorrow_limit": 75}


async def test_split_is_one_action_and_can_undo_only_untouched(acceptance_client):
    c = acceptance_client
    h, other = await register(c, "split-one"), await register(c, "split-other")
    aid, params = await fixture(c, h)
    draft = await post(c, h, PREVIEW, json=params)
    part = draft["splits"][0]
    assert (part["first"], part["later"]) == (15, 45)
    assert not draft["can_confirm"]
    assert not (await post(c, h, PREVIEW, json={**params, "tomorrow_limit": 44}))["splits"]
    assert (await c.post(CONFIRM, headers=other, json={"ticket": part["ticket"]})).status_code == 404
    existing = await post(c, h, "/api/actions", json={"title": "先预约的", "date": draft["tomorrow"], "minutes": 31})
    assert (await c.post(CONFIRM, headers=h, json={"ticket": part["ticket"]})).status_code == 409
    assert not (await post(c, h, PREVIEW, json=params))["splits"]
    assert (await c.delete(f"/api/actions/{existing['id']}", headers=h)).is_success
    req = {"ticket": (await post(c, h, PREVIEW, json=params))["splits"][0]["ticket"]}
    receipt = await post(c, h, CONFIRM, json=req)
    assert receipt["kind"] == "split" and (await post(c, h, CONFIRM, json=req))["replayed"]
    today = await get(c, h, "/api/today")
    assert today["summary"]["total"] == 1 and today["budget"]["used"] == 15
    row = today["actions"][0]
    assert row["original_minutes"] == 60 and row["reserve_minutes"] == 45
    result = await get(c, h, "/api/actions/browse?scope=upcoming")
    assert result["total"] == 1 and result["items"][0]["id"] == aid
    again = await post(c, h, PREVIEW, json=params)
    assert not again["splits"] and again["tomorrow_before"] == 45
    assert len(await get(c, h, "/api/actions")) == 1
    await restore(c, other, await archive(c, h))
    undo = f"/api/plans/{receipt['batch_key']}/undo"
    assert (await post(c, other, undo))["undo"]["removed"] == [0]
    restored = (await get(c, other, "/api/actions"))[0]
    assert restored["minutes"] == 60 and restored["reserve_date"] is None and restored["id"] != aid
    assert (await c.post(f"/api/actions/{aid}/complete", headers=h)).status_code == 409
    assert (await c.put(f"/api/actions/{aid}", headers=h, json={"minutes": 20})).status_code == 409
    await post(c, h, f"/api/actions/{aid}/continue-reserved", json={"version": row["version"], "minutes": 12})
    assert not (await get(c, h, "/api/today"))["actions"]
    assert (await get(c, h, "/api/today"))["summary"]["actual_minutes"] == 12
    carried = (await get(c, h, "/api/actions"))[0]
    assert carried["id"] == aid and carried["date"] == draft["tomorrow"] and carried["minutes"] == 45
    assert carried["reserve_date"] is None and carried["recorded_minutes"] == 12
    assert carried["status"] == "open" and carried["postpone_count"] == 0
    assert (await post(c, h, undo))["undo"]["kept"]


async def test_split_complete_all_no_extra_row(acceptance_client):
    c = acceptance_client
    h = await register(c, "finish-all")
    aid, params = await fixture(c, h)
    option = (await post(c, h, PREVIEW, json=params))["splits"][0]
    await post(c, h, CONFIRM, json={"ticket": option["ticket"]})
    item = (await get(c, h, "/api/today"))["actions"][0]
    path = f"/api/actions/{aid}"
    done = await post(c, h, path + "/complete", json={"finish_all": True, "version": item["version"]})
    assert done["status"] == "done" and not done["reserve_date"]
    assert (await get(c, h, "/api/actions/browse?scope=upcoming"))["total"] == 0
    assert len(await get(c, h, "/api/actions")) == 1


async def test_split_timer_choice_rechecks_reservations_and_preserves_elapsed(acceptance_client):
    c = acceptance_client
    h = await register(c, "pause-split")
    aid, params = await fixture(c, h)
    assert (await c.put("/api/today/budget", headers=h, json={"minutes": 75})).is_success
    locked = await post(c, h, PREVIEW, json={**params, "locked": [aid]})
    assert not locked["splits"]
    draft = await post(c, h, PREVIEW, json=params)
    await post(c, h, CONFIRM, json={"ticket": draft["splits"][0]["ticket"]})
    path = f"/api/actions/{aid}"
    timer = await pause(c, h, aid)
    assert timer["reserve_date"] == draft["tomorrow"] and timer["reserve_minutes"] == 45
    finish = {"minutes": 17, "version": timer["version"]}
    assert (await c.post(path + "/finish-timer", headers=h, json=finish)).status_code == 409
    todo = await post(c, h, "/api/actions", json={"date": draft["tomorrow"], "title": "开会", "minutes": 30})
    save = {"minutes": 17, "timer_version": timer["version"], "resume_on": draft["tomorrow"], "remaining": 46}
    assert (await c.post(path + "/sessions", headers=h, json=save)).status_code == 409
    assert (await get(c, h, "/api/today"))["timer"]["version"] == timer["version"]
    await post(c, h, path + "/sessions", json={**save, "remaining": 45, "note": "继续第 3 行"})
    items = (await get(c, h, "/api/actions/browse?scope=upcoming"))["items"]
    assert len(items) == 2 and {a["id"] for a in items} == {aid, todo["id"]}
    carried = next(a for a in items if a["id"] == aid)
    assert carried["recorded_minutes"] == 17 and carried["reserve_date"] is None
    assert (await get(c, h, "/api/today"))["summary"]["actual_minutes"] == 17


async def test_rollover_does_not_assume_an_unconfirmed_split_was_done(acceptance_client):
    c = acceptance_client
    h = await register(c, "ignored-split")
    aid, params = await fixture(c, h)
    draft = await post(c, h, PREVIEW, json=params)
    await post(c, h, CONFIRM, json={"ticket": draft["splits"][0]["ticket"]})
    async with database.engine.begin() as conn:
        await conn.execute(text("UPDATE actions SET date=date(date,'-1 day'), reserve_date=date WHERE id=:id"),
                           {"id": aid})
    today = await get(c, h, "/api/today")
    assert len(today["actions"]) == 1
    item = today["actions"][0]
    assert item["reserve_date"] is None and item["minutes"] == 60 and item["rollover_count"] == 1
    assert item["status"] == "open" and today["summary"]["actual_minutes"] is None


async def test_remaining_override_is_one_day_only(acceptance_client):
    c = acceptance_client
    h = await register(c, "budget-choice")
    assert (await c.put("/api/today/budget", headers=h, json={"minutes": 90})).is_success
    a = await post(c, h, "/api/actions", json={"title": "提前完成", "minutes": 60})
    await post(c, h, f"/api/actions/{a['id']}/complete")
    assert (await c.put(f"/api/actions/{a['id']}/actual", headers=h, json={"minutes": 20})).is_success
    await post(c, h, "/api/actions", json={"title": "保留", "minutes": 65})
    await post(c, h, "/api/actions", json={"title": "移动", "minutes": 20})
    params = {"date": str(dt.date.today()), "remaining": 70, "tomorrow_limit": 30}
    normal = await post(c, h, PREVIEW, json=params)
    assert normal["remaining"] == 30
    override = await post(c, h, PREVIEW, json={**params, "override_today": True})
    assert override["remaining"] == 70 and override["can_confirm"] and override["today_after"] == 65
    await post(c, h, CONFIRM, json={"ticket": override["ticket"]})
    assert (await get(c, h, "/api/today"))["budget"]["limit"] == 90
