"""Time travel, original entry links and isolated return positions on a disposable site."""
import argparse
from contextlib import closing
import datetime as dt
import json
from pathlib import Path
import sqlite3

from playwright.sync_api import expect, sync_playwright

from browser_e2e import browser_scratch, isolated_server
from browser_ui import SIZES, button, frame, register, resize

DATE = "2024-02-29"


def seed(page, url, root):
    headers = register(page, url, "timeline-reader")
    pin = "572684"
    secret = "独立窗口里的私人日记"
    assert page.request.post(url + "/api/auth/pin/setup", data={"pin": pin}, headers=headers).ok
    private = page.request.post(url + "/api/entries", data={
        "categories": ["work"], "title": secret, "content": "只在解锁页可见",
        "is_private": True, "pin": pin, "ai_allowed": False,
    }, headers=headers)
    assert private.ok
    with closing(sqlite3.connect(root / "data/lifeos.db")) as db:
        uid, = db.execute("SELECT id FROM users WHERE username='timeline-reader'").fetchone()
        db.execute("UPDATE entries SET created_at=? WHERE id=?", ("2024-01-01 18:00:00.000000", private.json()["id"]))
        titles = ["整理城市访谈提纲，补上老街的变迁", "跑完河边的五公里", "定下下周走访时间", "给照片写上拍摄地点",
                  "对照两位受访者提到的线路", "读完《江南古镇》第一章"]
        categories = ["work", "exercise", "work", "routine", "study", "study"]

        def fixture(i):
            category = categories[i % 6]
            tags = [category, "study"] if i % 6 == 0 else [category]
            title = titles[i % 6] if i != 20 else "街角" * 128
            # Equal timestamps run across page boundaries, with several
            # hundred entries before and after the deep-linked day.
            day = dt.date(2024, 1, 1) + dt.timedelta(days=i // 3) if i < 174 else dt.date(2024, 2, 29)
            stamp = dt.datetime.combine(day, dt.time(8, 15) if i >= 174 else dt.time(8 + i % 3 * 3, 15 + i % 12))
            return uid, title, f"访谈手记 {i:03d}。带上路线图去现场复核。", json.dumps(tags), category, \
                i % 3 + 3, stamp.isoformat(" ", timespec="microseconds")

        db.executemany("""
            INSERT INTO entries(user_id,title,content,categories,primary_category,is_private,ai_allowed,mood,created_at,updated_at)
            VALUES (?1,?2,?3,?4,?5,0,1,?6,?7,?7)
        """, [fixture(i) for i in range(320)])
        db.commit()
    return secret, pin


def exercise(browser, url, root, screens):
    page = browser.new_page(viewport={"width": 1366, "height": 884}, has_touch=True, locale="zh-CN", service_workers="block")
    page.set_default_timeout(8500)
    errors, queries = [], []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("request", lambda r: queries.append(r.url.split("?")[1]) if "/api/timeline?" in r.url else None)
    secret, pin = seed(page, url, root)
    rows = page.locator(".tl-original")
    date = page.get_by_label("跳转到日期")
    summary = page.locator(".tl-summary")
    report = page.get_by_role("region", name="年报", exact=True)

    def btn(label):
        return button(page, label)

    def shot(name):
        if screens:
            frame(page)
            page.screenshot(path=screens / (name + ".png"), animations="disabled")

    def ids():
        return rows.evaluate_all("a => a.map(item => Number(new URL(item.href).searchParams.get('entry')))")

    def top(el):
        return el.evaluate("el => el.getBoundingClientRect().top")

    def check_layout():
        # Include enlarged default text and content inside clipping containers,
        # not just the document scroll width. Leave normal typography intact.
        try:
            for size in (16, 20, 24):
                page.evaluate("px => document.documentElement.style.fontSize = px + 'px'", size)
                for width, height in SIZES:
                    resize(page, width, height)
                    clipped = page.evaluate("""() => {
                      const selectors = [
                        'html','.page-heading','.record-original','.entry-item','.entry-copy','.record-details',
                        '.tl-summary','.tl-toolbar','.tl-card','.tl-original','.tl-scale','.tl-summary .stat',
                        '.report-head','.report-scope','.report .row','.report-sample','.report-sample ol',
                        '.report-scope button','.report-head button','.tl-toolbar button','.entry-copy .head'
                      ]
                      return [...document.querySelectorAll(selectors.join(','))]
                        .filter(el => el.scrollWidth > el.clientWidth + 2)
                        .map(el => el.className || el.nodeName)
                    }""")
                    assert not clipped, (width, size, clipped)
        finally:
            page.evaluate("document.documentElement.style.removeProperty('font-size')")
            resize(page, 1366, 884)

    def fail_once(pattern):
        page.route(pattern, lambda route: route.fulfill(status=503, json={"detail": "本次读取失败"}), times=1)

    fail_once("**/api/timeline?view=day*")
    page.goto(url + "/timeline")
    expect(page.get_by_role("alert")).to_contain_text("本次读取失败")
    btn("重试").press("Enter")
    summary.wait_for()
    date.fill(DATE)
    expect(rows).to_have_count(50)
    expect(summary).to_contain_text("146 条记录")
    for view in ("周", "月", "年"):
        btn(view).click()
        expect(date).to_have_value(DATE)
        expect(rows).to_have_count(50)
    expect(summary).to_contain_text("321 条记录")
    assert "320" in summary.inner_text()
    count = len(queries)
    page.locator(".tl-chip.current").click()
    frame(page)
    assert len(queries) == count
    btn("上一期").click()
    expect(date).to_have_value("2023-02-28")
    expect(rows).to_have_count(0)
    btn("下一期").click()
    expect(date).to_have_value("2024-02-28")
    expect(rows).to_have_count(50)
    date.fill(DATE)
    report.wait_for()
    page.wait_for_load_state("networkidle")
    print("PASS manual retry, day through year preserve the date, current chip is stable, leap day clamps")

    for width, height in SIZES:
        resize(page, width, height)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+1"), width
        assert page.evaluate("new Set([...document.querySelectorAll('.tl-summary .stat')].map(s=>s.offsetTop)).size") == 1
        assert rows.first.bounding_box()["height"] >= 44
        assert rows.nth(20).bounding_box()["width"] < width
        assert rows.nth(20).evaluate("e=>e.scrollWidth <= e.clientWidth+1"), width
        if width in (320, 390, 1366):
            shot(f"timeline-{width}")
    print(f"PASS long title, full stats row, touch targets and no viewport overflow at {len(SIZES)} widths")

    resize(page, 1366, 884)
    page.get_by_role("button", name="跳到年报").click()
    expect(report).to_be_in_viewport()
    sample = report.get_by_role("region", name="本次 AI 摘录")
    btn("查看 AI 摘录").click()
    expect(sample.get_by_role("listitem")).to_have_count(40)
    expect(sample).to_contain_text("获准 320 条")
    expect(btn("收起 AI 摘录")).to_be_focused()
    # A touch scroll can clear focus while a preview is still in use.
    page.evaluate("document.activeElement.blur()")
    assert secret not in sample.inner_text()
    for width in (320, 390, 900, 1366):
        resize(page, width, 844)
        report.evaluate("e => e.scrollIntoView({block:'start'})")
        frame(page)
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+1")
        assert sample.evaluate("e=>e.scrollWidth<=e.clientWidth+1")
        if width in (390, 1366):
            shot(f"report-sample-{width}")
    check_layout()
    assert not any("after_id=" in q for q in queries), queries
    # Changing an excerpt after preview prevents even the attempted prompt.
    with closing(sqlite3.connect(root / "data/lifeos.db")) as db:
        db.execute("UPDATE entries SET title='重新核对过的街区' WHERE id=2")
        db.commit()
    btn("收起 AI 摘录").click()
    with page.expect_response("**/api/timeline/reports/generate") as stopped:
        btn("AI 生成").click()
    assert stopped.value.status == 412 and stopped.value.request.post_data_json["expected_sample"]
    expect(report.get_by_role("alert")).to_contain_text("本次未发送")
    expect(btn("AI 生成")).to_be_disabled()
    shot("report-sample-changed")
    resize(page, 390, 844)
    report.evaluate("e => e.scrollIntoView({block:'start'})")
    shot("report-sample-paused")
    btn("重新核对摘录").click()
    expect(sample).to_contain_text("重新核对过的街区")
    with page.expect_response("**/api/timeline/reports/local") as local:
        btn("仅本机生成").click()
    payload = local.value.json()
    assert payload["source"] == "local" and not payload["degraded"] and "entries" not in payload["facts"]
    print("PASS read-only sample, authorization, stale send prevention, review and explicit local report")

    btn("AI 重新生成").click()
    btn("保留当前版").click()
    btn("编辑").click()
    editor = page.get_by_label("报告正文")
    expect(editor).to_be_focused()
    expect(editor).to_be_in_viewport()
    draft = "本期报告保留到下次编辑。"
    editor.fill(draft)
    fail_once("**/api/timeline?*edge=last*")
    btn("跳到最新").click()
    expect(page.get_by_role("alert")).to_contain_text("本次读取失败")
    assert ids() == list(range(2, 5)) + [1] + list(range(5, 51)), (len(ids()), ids()[:10], queries)
    queries.clear()
    btn("跳到最新").click()
    expect(rows.last).to_be_focused()
    assert ids() == list(range(272, 322)), ids()
    assert len(queries) == 1 and "edge=last" in queries[0]
    expect(editor).to_have_value(draft)
    expect(editor).to_be_visible()
    shot("timeline-end")
    print("PASS one-request last page, failed jump preserves rows, an active report edit stays open")

    fail_once("**/api/timeline?*before_at=*")
    btn("加载更早记录").press("Enter")
    expect(page.get_by_role("alert")).to_contain_text("本次读取失败")
    btn("重试").click()
    expect(rows).to_have_count(100)
    assert ids() == list(range(222, 322))
    expect(rows.nth(49)).to_be_focused()

    for width, native in ((1366, True), (390, False)):
        resize(page, width, 884)
        target = page.locator('[id^="tl-entry-247@"]')
        target.evaluate("e => e.scrollIntoView({block:'center'})")
        frame(page)
        offset = top(target)
        if native:
            target.press("Enter")
        else:
            target.tap()
        expect(page.locator("#linked-record")).to_be_focused()
        expect(page.locator(".entry-item")).to_contain_text("访谈手记 245")
        expect(page.locator(".entry-item")).to_have_count(1)
        expect(page.locator(".entry-form")).to_have_count(0)
        expect(page.locator(".record-details")).to_contain_text("心情")
        assert top(page.locator("#linked-record")) < 240
        shot(f"original-{width}")
        queries.clear()
        if native:
            check_layout()
            page.go_back()
        else:
            btn("返回时间轴").tap()
        expect(target).to_be_focused()
        frame(page)
        assert abs(top(target) - offset) <= 2, (width, top(target), offset)
        expect(date).to_have_value(DATE)
        expect(btn("年")).to_have_attribute("aria-pressed", "true")
        assert ids() == list(range(222, 272))
        assert len(queries) == 1 and "around_id=247" in queries[0], queries
        shot(f"returned-{width}")
    print(f"PASS report sample and record reader at {len(SIZES)} widths x 3 text sizes x 2 pages")
    print("PASS keyboard, browser Back and touch restore the exact row and pixel offset with only one request")

    target.tap()
    btn("编辑这条记录").tap()
    expect(page.get_by_placeholder("记录内容…")).to_have_value("访谈手记 245。带上路线图去现场复核。")
    page.get_by_label("标题（可空）").fill("核对过的走访路线")
    btn("保存修改").click()
    expect(page.locator(".entry-form")).to_have_count(0)
    expect(page.locator(".entry-copy")).to_contain_text("核对过的走访路线")
    btn("返回时间轴").tap()
    expect(target).to_be_focused()
    expect(target).to_contain_text("核对过的走访路线")
    print("PASS original first, edit on demand, save and return to fresh content")

    btn("继续编辑草稿").click()
    expect(editor).to_be_focused()
    expect(editor).to_be_in_viewport()
    expect(editor).to_have_value(draft)
    btn("稍后再写").click()
    page.get_by_role("button", name="加载更多记录").click()
    expect(rows).to_have_count(100)
    assert ids() == list(range(222, 322))
    btn("跳到最早").click()
    expect(rows.first).to_be_focused()
    assert ids() == list(range(2, 5)) + [1] + list(range(5, 51)), (len(ids()), ids()[:10], queries)
    print("PASS chronological forward paging after return, report draft retained, shortcut back to first")

    private_row = rows.filter(has_text="私密记录")
    expect(private_row).to_have_count(1)
    assert secret not in page.locator("body").inner_text()
    private_row.tap()
    expect(btn("解锁查看")).to_be_visible()
    assert secret not in page.locator("body").inner_text()
    btn("解锁查看").tap()
    page.get_by_label("输入 PIN").fill(pin)
    btn("解锁").tap()
    expect(page.locator(".entry-item")).to_contain_text(secret)
    btn("返回时间轴").tap()
    expect(private_row).to_be_focused()
    assert secret not in page.locator("body").inner_text()
    assert secret not in page.evaluate("JSON.stringify([history.state,localStorage,sessionStorage])")
    print("PASS locked link, PIN only on original, no decrypted text in history, timeline or draft storage")

    btn("跳到最新").click()
    expect(rows.last).to_be_focused()
    rows.last.tap()
    btn("删除这条记录").tap()
    page.get_by_role("dialog").get_by_role("button", name="删除", exact=True).tap()
    page.get_by_text("关联的记录不存在。").wait_for()
    btn("返回时间轴").tap()
    missing = page.get_by_text("原记录已不在本期", exact=False)
    expect(missing).to_be_focused()
    expect(summary).to_contain_text("320 条记录")
    assert 321 not in ids()
    shot("timeline-deleted")
    print("PASS deletion updates totals and restores to the neighboring entries without recycling the old link")

    delayed = []
    page.route("**/api/timeline?*edge=first*", lambda route: delayed.append(route), times=1)
    with page.expect_request("**/api/timeline?*edge=first*"):
        btn("跳到最早").click()
    btn("月").tap()
    expect(summary).to_contain_text("2024 年 2 月")
    delayed.pop().fulfill(json={"entries": []})
    page.wait_for_load_state("networkidle")
    expect(rows).to_have_count(50)
    expect(date).to_have_value(DATE)
    assert min(ids()) > 51
    btn("回到今天").tap()
    expect(date).to_have_value(dt.date.today().isoformat())
    expect(btn("月")).to_have_attribute("aria-pressed", "true")
    assert not errors, errors
    print("PASS late response ignored, return to today preserves the active period")
    page.goto(url + "/timeline?week=2024-02-31")
    expect(date).to_have_value(dt.date.today().isoformat())
    expect(btn("日")).to_have_attribute("aria-pressed", "true")
    page.goto(url + "/timeline?week=2024-02-29")
    expect(date).to_have_value(DATE)
    expect(btn("周")).to_have_attribute("aria-pressed", "true")
    expect(rows).to_have_count(50)
    assert not errors, errors
    print("PASS valid leap-day deep link and invalid calendar date fallback")
    page.context.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--screens", type=Path)
    args = parser.parse_args()
    if args.screens:
        args.screens.mkdir(parents=True, exist_ok=True)
    with browser_scratch(prefix="lifeos-timeline-") as temp:
        directory = Path(temp).resolve()
        with isolated_server(directory) as base, sync_playwright() as pw:
            with pw.chromium.launch(channel="chrome") as chrome:
                exercise(chrome, base, directory, args.screens)
