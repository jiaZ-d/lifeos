"""Decision, execution and follow-up checks using a disposable local account."""
import argparse
import datetime as dt
import re
from contextlib import closing
from pathlib import Path
import sqlite3

from playwright.sync_api import expect, sync_playwright

from browser_e2e import browser_scratch, isolated_server
from browser_ui import SIZES, button, capture, frame, register, resize


def exercise(browser, root, url, screens):
    page = browser.new_page(viewport={"width": 1366, "height": 920}, has_touch=True, locale="zh-CN",
                            service_workers="block", reduced_motion="reduce")
    faults = []
    page.on("pageerror", lambda err: faults.append(str(err)))
    page.on("request", lambda r: faults.append("external") if not r.url.startswith((url + "/", "data:", "blob:")) else None)
    page.set_default_timeout(9000)
    headers = register(page, url, "goal-rehearsal")
    today = dt.date.today()

    def call(path, body=None, method=None):
        r = page.request.fetch(url + "/api" + path, headers=headers, data=body,
                               method=method or ("POST" if body is not None else "GET"))
        assert r.ok, (path, r.status)
        return r.json()

    def visit(gid):
        page.goto(f"{url}/goals?review={gid}")
        expect(panel.locator(".review-summary")).to_be_visible()

    def shot(label, target=None):
        if screens:
            (target or panel).evaluate("el => el.scrollIntoView({block:'start'})")
            page.evaluate("window.scrollBy(0, -78)")
            capture(page, screens, label)

    def layout(label):
        try:
            for font in (16, 20, 24):
                page.evaluate("px => document.documentElement.style.fontSize=px+'px'", font)
                for w, h in SIZES:
                    resize(page, w, h)
                    over = page.evaluate("""() => {
                      const selector='html, .goal-review, .review-columns, .goal-review :is(label, button, .row, .form-stack, .segmented, .review-watch, .review-days, .review-budget, .review-action, .review-bar-row)'
                      return [...document.querySelectorAll(selector)].filter(el=>el.scrollWidth>el.clientWidth+2)
                        .map(el=>[el.className||el.tagName,el.scrollWidth-el.clientWidth])
                    }""")
                    assert not over, (label, w, font, over)
        finally:
            page.evaluate("document.documentElement.style.removeProperty('font-size')")
            resize(page, 390, 844)
        print(f"PASS {label} at {len(SIZES)} widths x 3 font sizes", flush=True)

    panel = page.locator(".goal-review")
    action = panel.locator(".review-action")
    guide = panel.locator(".review-summary")
    title = panel.get_by_label("复盘建议", exact=True)
    minutes = panel.get_by_label("复盘待办分钟数")
    number = call("/goals", {"title": "完成城市口述史初稿", "tracking": "numeric", "target": 60, "unit": "页",
                             "deadline": (today + dt.timedelta(days=9)).isoformat()})["id"]
    call(f"/goals/{number}", {"current_value": 24}, "PUT")
    main = call("/actions", {"title": "核对老街采访稿的最后两页", "goal_id": number, "minutes": 25})["id"]
    second = call("/actions", {"title": "补上照片说明", "goal_id": number, "minutes": 10})["id"]
    call("/today/budget", {"minutes": 45}, "PUT")
    path = f"/goals/{number}/review"
    with closing(sqlite3.connect(root / "data/lifeos.db")) as database:
        database.execute("UPDATE goals SET created_at=? WHERE id=?",
                         (f"{today - dt.timedelta(days=21)} 09:00:00.000000", number))
        database.execute("UPDATE actions SET postpone_count=2 WHERE id=?", (main,))
        database.commit()
    call(path, {})
    with closing(sqlite3.connect(root / "data/lifeos.db")) as database:
        uid, plan = database.execute("SELECT user_id, plan FROM goal_snapshots WHERE goal_id=?", (number,)).fetchone()
        for ago, actual in enumerate([40, 40, 36.7, 36.7, 35, 33.3, 33.3, 30]):
            if ago:
                database.execute("""INSERT INTO goal_snapshots(user_id,goal_id,day,actual,expected,plan,scheduled)
                                    VALUES(?,?,?,?,?,?,0)""",
                                 (uid, number, (today - dt.timedelta(days=ago)).isoformat(),
                                  actual, round((21 - ago)*100/30, 1), plan))
        database.commit()
    visit(number)
    expect(guide).to_contain_text("落后 30 个百分点")
    expect(guide).to_contain_text("还差 36 页")
    expect(guide).to_contain_text("3.6 页")
    expect(panel.locator(".review-candidate").first).to_contain_text("已顺延 2 次")
    expect(button(action, "沿用待办")).to_have_attribute("aria-pressed", "true")
    expect(panel).to_be_focused()
    capture(page, screens, "reuse-desktop")
    resize(page, 390, 844)
    shot("reuse-390")
    panel.get_by_role("radio", name="补上照片说明").check()
    expect(panel.get_by_role("radio", name="补上照片说明")).to_be_checked()
    button(action, "新增一步").tap()
    expect(minutes).to_have_value("10")
    minutes.fill("30")
    accept = button(action, "采纳并加入今日")
    expect(accept).to_be_disabled()
    expect(action).to_contain_text("还剩 10 分钟")
    shot("over-390", action)
    minutes.fill("8")
    title.fill("补上照片说明")
    expect(accept).to_be_disabled()
    title.fill("为纸质照片编索引")
    expect(action).to_contain_text("还剩 2 分钟")
    expect(accept).to_be_enabled()
    button(action, "沿用待办").tap()
    expect(panel.get_by_role("radio", name="补上照片说明")).to_be_checked()
    button(action, "新增一步").tap()
    expect(title).to_have_value("为纸质照片编索引")
    assert len(call("/actions")) == 2
    print("PASS quantitative gap, editable minutes, budget cap, duplicate and switching without writes", flush=True)

    call("/today/budget", {"minutes": 39}, "PUT")
    accept.press("Enter")
    expect(panel.get_by_role("alert")).to_contain_text("预算已变化")
    button(panel, "重新加载").click()
    expect(title).to_have_value("为纸质照片编索引")
    expect(minutes).to_have_value("8")
    expect(accept).to_be_disabled()
    assert len(call("/actions")) == 2
    button(action, "沿用待办").tap()
    panel.get_by_role("radio", name="补上照片说明").check()

    def lose_ack(route):
        assert route.fetch().ok
        route.abort()

    page.route("**/review/link", lose_ack, times=1)
    button(action, "确认沿用").press("Enter")
    expect(panel.get_by_role("alert")).to_contain_text("确认保存结果")
    button(panel, "重新加载").tap()
    expect(panel).to_contain_text("已沿用今日待办")
    assert len(call("/actions")) == 2
    expect(panel.locator(".review-watch")).to_contain_text("补上照片说明")
    expect(panel.locator(".review-watch")).to_contain_text((today + dt.timedelta(days=7)).isoformat())
    print("PASS cross-window budget conflict and lost acknowledgement recover the recorded choice", flush=True)

    panel.get_by_role("link", name="查看今日待办 →").tap()
    target = page.locator(f"#today-action-{second}")
    expect(target).to_be_focused()
    target.get_by_role("checkbox").tap()
    expect(target).to_have_class(re.compile(r"\bdone\b"))
    target.get_by_role("link", name="来自复盘").click()
    expect(panel.locator(".review-watch")).to_contain_text("已完成")
    expect(panel.get_by_label("当前累计值")).to_have_value("24")
    panel.get_by_label("当前累计值").fill("27")
    button(panel, "撤销修改").click()
    expect(panel.get_by_label("当前累计值")).to_have_value("24")
    panel.get_by_label("当前累计值").fill("27")
    button(panel, "更新进度").click()
    expect(guide).to_contain_text("实际 45%")
    shot("observed-390")
    print("PASS action round trip, completion, explicit progress update and next check-in", flush=True)

    # Keep a genuine stored decision, shift both it and its completion by seven days.
    with closing(sqlite3.connect(root / "data/lifeos.db")) as database:
        day0 = (today - dt.timedelta(days=7)).isoformat()
        database.execute("DELETE FROM goal_snapshots WHERE goal_id=? AND day=?", (number, day0))
        database.execute("UPDATE goal_snapshots SET day=? WHERE goal_id=? AND day=?", (day0, number, today.isoformat()))
        database.execute("UPDATE actions SET done_at=? WHERE id=?", (day0 + " 14:00:00.000000", second))
        database.commit()
    visit(number)
    panel.locator(".review-outcomes summary").click()
    expect(panel.locator(".review-outcomes")).to_contain_text("按期完成 1/1")
    expect(panel.locator(".review-outcomes")).to_contain_text("进度 +5 个百分点")
    shot("after-390", panel.locator(".review-outcomes"))
    assert call("/stats/review-impact")["source"]["existing"]["improved"] == 1
    print("PASS exact D+7 comparison and attribution to reused work", flush=True)

    call("/actions", {"goal_id": number, "title": "W" * 256, "minutes": 3})
    call("/today/budget", {"minutes": 75}, "PUT")
    visit(number)
    panel.locator(".review-outcomes summary").click()
    panel.locator(".review-proof summary").click()
    panel.get_by_role("radio").nth(1).check()
    layout("reuse")
    button(action, "新增一步").tap()
    title.fill("核对社区地图上的门牌号")
    minutes.fill("12")
    layout("new")
    shot("new-390", action)
    accept.tap()
    expect(panel).to_contain_text("今日已采纳建议")
    created = [r for r in call("/actions") if r["title"] == "核对社区地图上的门牌号"]
    assert len(created) == 1 and created[0]["minutes"] == 12
    page.reload()
    expect(panel.locator(".review-watch")).to_contain_text("核对社区地图上的门牌号")
    layout("monitoring")
    print("PASS custom estimate and observe after reload", flush=True)
    habit = call("/goals", {"title": "下班后步行", "tracking": "habit", "target": 7})["id"]
    walk = call("/actions", {"title": "河边散步", "minutes": 10, "goal_id": habit})
    call(f"/actions/{walk['id']}/complete", method="POST")
    call("/entries", {"goal_id": habit, "content": "散步路线", "categories": ["exercise"]})
    button(page, "菜单").tap()
    button(page, "切换到深色模式").tap()
    button(page, "关闭菜单").tap()
    visit(habit)
    expect(page.locator("html")).to_have_attribute("data-theme", "dark")
    expect(guide).to_contain_text("今天已打卡")
    expect(title).to_have_value("为下一次「下班后步行」打卡做准备")
    panel.locator(".review-scope summary").click()
    expect(panel.get_by_role("link", name="原文")).to_have_attribute("href", re.compile(r"/records\?entry=\d+&at="))
    resize(page, 844, 390)
    title.fill("给下一次散步选路线")
    resize(page, 390, 844)
    expect(title).to_have_value("给下一次散步选路线")
    shot("habit-390")
    print("PASS habit preparation, anchored source link, dark mode and rotation keep the draft", flush=True)
    assert not faults, faults
    page.context.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--screens", type=Path)
    args = parser.parse_args()
    if args.screens:
        args.screens.mkdir(parents=True, exist_ok=True)
    with browser_scratch(prefix="lifeos-review-") as tmp:
        work = Path(tmp).resolve()
        with isolated_server(work) as base, sync_playwright() as pw, pw.chromium.launch(channel="chrome") as chrome:
            exercise(chrome, work, base, args.screens)
