"""Regression coverage for selecting and deleting pending decisions in Today."""
import datetime as dt
from contextlib import closing
from pathlib import Path
import sqlite3

from playwright.sync_api import expect, sync_playwright

from browser_e2e import browser_scratch, isolated_server
from browser_ui import button, register, resize


def exercise(browser, root, base):
    page = browser.new_page(viewport={"width": 390, "height": 844}, has_touch=True, locale="zh-CN",
                            service_workers="block", reduced_motion="reduce")
    page.set_default_timeout(7500)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    headers = register(page, base, "debt-check")
    path = base + "/api/actions/batch-delete"

    def seed(count):
        now = dt.datetime.now()
        with closing(sqlite3.connect(root / "data/lifeos.db")) as db:
            uid, = db.execute("SELECT id FROM users WHERE username='debt-check'").fetchone()
            db.executemany("""INSERT INTO actions(user_id, title, minutes, date, status, postpone_count,
                            created_at, updated_at) VALUES(?,?,15,?,'debt',3,?,?)""",
                           [(uid, f"核对第 {i} 项", now.date().isoformat(), now.isoformat(), now.isoformat())
                            for i in range(count)])
            db.commit()
        page.reload()
        expect(rows).to_have_count(count)

    def pending():
        response = page.request.get(base + "/api/today", headers=headers)
        assert response.ok
        return response.json()["debts"]

    rows = page.locator(".debt-item")
    toggle = page.get_by_role("checkbox", name="全选", exact=True)
    dialog = page.get_by_role("dialog")

    def ask(count):
        button(page, f"删除所选（{count}）").click()
        expect(dialog).to_contain_text(f"{count} 条")

    seed(63)
    toggle.check()
    ask(63)
    button(dialog, "取消").click()
    assert len(pending()) == 63
    ask(63)
    with page.expect_response(path) as sent:
        button(dialog, "删除").click()
    result = sent.value
    assert result.ok and result.json() == {"deleted": 63}
    body = result.request.post_data_json
    assert len(body["ids"]) == len(body["debt_versions"]) == 63
    expect(rows).to_have_count(0)
    expect(page.get_by_text("已删除 63 条待办。", exact=True)).to_be_visible()
    page.reload()
    page.get_by_label("待办名称", exact=True).wait_for()
    assert not pending()
    print("PASS 390px cancel, one 63-item request, success and persisted deletion")

    seed(4)
    rows.first.locator("input").check()
    rows.nth(1).locator("input").check()
    first = pending()[0]
    ask(2)
    moved = page.request.post(base + f"/api/actions/{first['id']}/debt/do", headers=headers)
    assert moved.ok
    with page.expect_response(path) as sent:
        button(dialog, "删除").click()
    assert sent.value.status == 409 and len(pending()) == 3
    alert = page.get_by_role("alert").filter(has_text="本次未删除任何待办")
    expect(alert).to_be_visible()
    expect(page.locator(".debt-item :checked")).to_have_count(2)
    button(alert, "刷新列表").click()
    expect(rows).to_have_count(3)
    expect(page.locator(".debt-item :checked")).to_have_count(1)
    expect(page.locator(".action-item").filter(has_text=first["title"])).to_be_visible()
    print("PASS stale selection refused, inline feedback, only unchanged checked rows retained")

    resize(page, 1366, 920)
    ask(1)
    page.route(path, lambda route: route.abort(), times=1)
    button(dialog, "删除").click()
    alert = page.get_by_role("alert").filter(has_text="无法确认删除结果")
    expect(alert).to_be_visible()
    expect(page.locator(".debt-item :checked")).to_have_count(1)
    assert len(pending()) == 3
    button(alert, "刷新列表").click()
    expect(alert).to_have_count(0)
    ask(1)
    page.route(base + "/api/today", lambda route: route.abort(), times=1)
    button(dialog, "删除").click()
    alert = page.get_by_role("alert").filter(has_text="已删除 1 条待办，列表尚未更新")
    expect(alert).to_be_visible()
    expect(page.locator(".debt-item :checked")).to_have_count(0)
    assert len(pending()) == 2
    button(alert, "刷新列表").click()
    expect(rows).to_have_count(2)
    print("PASS desktop failed submit retains selection, failed refresh after success only refetches")

    toggle.check()
    rows.last.locator("input").uncheck()
    keep = pending()[-1]["id"]
    ask(1)

    def lose_reply(route):
        assert route.fetch().ok
        route.abort()

    page.route(path, lose_reply, times=1)
    button(dialog, "删除").click()
    alert = page.get_by_role("alert").filter(has_text="无法确认删除结果")
    expect(alert).to_be_visible()
    button(alert, "刷新列表").click()
    expect(rows).to_have_count(1)
    expect(page.locator(".debt-item :checked")).to_have_count(0)
    assert [a["id"] for a in pending()] == [keep]
    expect(page.locator(".action-item").filter(has_text=first["title"])).to_be_visible()
    print("PASS lost acknowledgement, no automatic retry, unchecked and rescheduled items preserved")
    assert not errors, errors
    page.context.close()


if __name__ == "__main__":
    with browser_scratch(prefix="lifeos-debts-") as tmp:
        work = Path(tmp).resolve()
        with isolated_server(work) as base, sync_playwright() as pw, pw.chromium.launch(channel="chrome") as chrome:
            exercise(chrome, work, base)
