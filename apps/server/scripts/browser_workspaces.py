"""End-to-end navigation, weekly evidence and disk back-pressure on disposable local data."""
import argparse
from contextlib import closing
import datetime as dt
from pathlib import Path
import sqlite3

from playwright.sync_api import expect, sync_playwright

from browser_e2e import browser_scratch, isolated_server


def run(browser, root, url, screens):
    errors, requests = [], []
    page = browser.new_page(viewport={"width": 1280, "height": 850}, service_workers="block", locale="zh-CN")
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("request", lambda request: requests.append(request.url.removeprefix(url)))
    page.set_default_timeout(12000)

    def button(name):
        return page.get_by_role("button", name=name, exact=True)

    def follow(name):
        page.get_by_role("link", name=name, exact=True).click()

    def register(name):
        page.goto(url)
        button("注册新用户").click()
        page.locator("[autocomplete=username]").fill(name)
        page.locator("[type=password]").fill("Synthetic-123")
        button("注册并登录").click()
        page.get_by_label("待办名称", exact=True).wait_for()
        return {"Authorization": "Bearer " + page.evaluate("localStorage.getItem('lifeos_token')")}

    def screenshot(name):
        if screens:
            screens.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(screens / (name + ".png")), animations="disabled")

    def screen(width):
        page.set_viewport_size({"width": width, "height": 850})
        page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"), (page.url, width)

    owner = register("trial-owner")
    goal = page.request.post(url + "/api/goals", headers=owner, data={"title": "交付设计初稿"}).json()
    page.request.post(url + "/api/entries", headers=owner, data={
        "title": "草图说明", "content": "先整理本周工作", "categories": ["work"]})
    expect(page.get_by_role("navigation", name="主导航")).to_be_visible()
    button("试用四个工作区").click()
    spaces = page.get_by_role("navigation", name="工作区", exact=True)
    expect(spaces.get_by_role("link")).to_have_count(4)
    follow("计划")
    follow("目标")
    page.locator(".review-week summary").click()
    button("生成下周计划").click()
    date = page.get_by_label("交付设计初稿的日期")
    suggested = dt.date.fromisoformat(date.input_value())
    assert not suggested.weekday()
    screen(320)
    date.select_option(index=2)
    expect(page.locator(".week-plan")).to_contain_text("原建议 " + str(suggested))
    screen(390)
    button("确认加入下周 · 1 项").click()
    page.locator(".week-existing").wait_for()
    # Advance synthetic facts by calendar weeks without changing the machine clock.
    prior = suggested - dt.timedelta(weeks=2)
    with closing(sqlite3.connect(root / "data/lifeos.db")) as db:
        row = db.execute("SELECT id, week_suggested_date,original_date FROM actions WHERE goal_id=?", (goal["id"],)).fetchone()
        assert row[1:] == (str(suggested), str(suggested + dt.timedelta(days=2))), row
        db.execute("""UPDATE actions SET week_start=?1, week_suggested_date=?1, original_date=?2, date=?3,
                    status='done', done_at=?4 WHERE id=?5""", (
            str(prior), str(prior + dt.timedelta(days=2)), str(prior + dt.timedelta(days=3)),
            f"{prior + dt.timedelta(days=4)} 10:00:00.000000", row[0]))
        db.commit()
    requests.clear()
    follow("回顾")
    page.locator(".week-context").wait_for()
    assert not any("/api/stats/" in r or "weekly-patterns" in r or "/assets/echarts" in r for r in requests), requests
    button("前一周").click()
    week = page.locator(".week-results")
    expect(week).to_contain_text("确认时另选日期 1 / 1 项")
    week.locator("summary").click()
    expect(week).to_contain_text("现排 " + str(prior + dt.timedelta(days=3)))
    button("查看近四周").click()
    cards = page.locator(".four-weeks .week-result-row")
    expect(cards).to_have_count(4)
    expect(cards.last).to_contain_text("确认时改期 1 / 1 项")
    for width in (320, 360, 390):
        screen(width)
    page.evaluate("scrollTo(0,0)")
    screenshot("week-mobile")
    screen(1280)
    screenshot("week-desktop")
    print("PASS four tabs, separate dates, on-demand four weeks, no overview/chart traffic, 320/360/390/1280")

    page.reload()
    expect(spaces).to_be_visible()
    follow("资料")
    page.get_by_label("搜索关键词").wait_for()
    follow("知识库")
    page.get_by_placeholder("搜索笔记标题或正文").wait_for()
    page.keyboard.press("Control+k")
    search = page.get_by_label("全局搜索关键词")
    search.fill("草图")
    search.fill("设计初稿")
    page.get_by_role("option", name="目标 · 交付设计初稿").click()
    page.wait_for_url("**/goals?goal=*")
    expect(spaces).to_be_visible()
    screen(360)
    button("菜单").click()
    button("切回经典导航").click()
    expect(spaces).to_have_count(0)
    button("菜单").click()
    button("试用四个工作区").click()
    expect(spaces).to_be_visible()
    button("菜单").click()
    requests.clear()
    follow("设置")
    button("AI 配置").click()
    button("刷新模型").wait_for()
    page.wait_for_load_state("networkidle")
    assert "/api/llm/config" in requests and "/api/llm/models" not in requests
    button("刷新模型").click()
    page.wait_for_load_state("networkidle")
    assert requests.count("/api/llm/models") == 1
    print("PASS local AI settings without provider request until manual refresh")
    export = page.request.post(url + "/api/stats/export", headers=owner).json()
    selected = root / "data/backups" / export["file"]
    button("菜单").click()
    button("退出登录").click()
    button("注册新用户").wait_for()
    recipient = register("trial-recipient")
    expect(spaces).to_have_count(0)
    button("菜单").click()
    requests.clear()
    follow("设置")
    button("数据备份").click()
    page.wait_for_load_state("networkidle")
    assert not any("/api/llm/" in item or "/api/entries/privacy" in item for item in requests)
    assert page.locator(".settings-nav").evaluate("node => node.scrollWidth <= node.clientWidth + 1")
    print("PASS switch back, per-account choice, rapid search replacement and deep links")

    def short(route):
        response = route.fetch()
        assert response.ok and route.request.method == "PUT"
        data = response.json()
        data["space"]["state"] = "short"
        data["space"]["volumes"][0].update(free_bytes=0, short_bytes=data["space"]["volumes"][0]["required_bytes"])
        route.fulfill(response=response, json=data)

    page.route("**/api/stats/import/preview", short, times=1)
    page.get_by_label("备份文件").set_input_files(str(selected))
    page.get_by_text("本机空间不足", exact=True).wait_for()
    expect(button("确认恢复")).to_be_disabled()
    screen(320)
    button("重新检查空间").scroll_into_view_if_needed()
    screenshot("space-mobile")
    button("重新检查空间").click()
    expect(button("确认恢复")).to_be_enabled()

    def full(route):
        assert route.request.headers["x-lifeos-preview"] and route.request.method == "PUT"
        route.fulfill(status=507, json={"detail": "本机空间不足，请清理空间后重新检查"})
    page.route("**/api/stats/import?conflict=restore", full, times=1)
    button("确认恢复").click()
    page.get_by_text("请重新检查本机空间", exact=True).wait_for()
    expect(button("确认恢复")).to_be_disabled()
    assert page.request.get(url + "/api/entries", headers=recipient).json() == []
    button("重新检查空间").click()
    button("确认恢复").click()
    page.get_by_text("恢复完成。", exact=False).wait_for()
    assert len(page.request.get(url + "/api/entries", headers=recipient).json()) == 1
    assert not list(root.rglob(".incoming-*"))
    assert not errors, errors
    print("PASS short preview, late 507, retained file, retry, one restored account, no upload residue")
    page.wait_for_load_state("networkidle")
    screen(1280)
    with closing(sqlite3.connect(root / "data/lifeos.db")) as db:
        uid, = db.execute("SELECT id FROM users WHERE username='trial-recipient'").fetchone()
        stamp = "2025-01-02 12:34:56.000000"
        domain = db.execute("INSERT INTO knowledge_domains(user_id, name, created_at) VALUES (?,?,?)",
                            (uid, "历史", stamp)).lastrowid
        books = [db.execute("INSERT INTO knowledge_folders(user_id, domain_id, name, created_at) VALUES (?,?,?,?)",
                            (uid, domain, name, stamp)).lastrowid for name in ("旧册", "新册")]
        db.executemany("""INSERT INTO knowledge_notes(user_id,folder_id,title,content_md,created_at,updated_at)
                       VALUES (?1,?2,?3,'测试内容',?4,?4)""",
                       ((uid, books[i // 60], f"史料 {i:03}", stamp) for i in range(120)))
        oldest, = db.execute("SELECT min(id) FROM knowledge_notes WHERE user_id=?", (uid,)).fetchone()
        db.commit()
    requests.clear()
    page.goto(url + "/knowledge")
    items = page.locator(".kb-note-row")
    expect(items).to_have_count(5)
    expect(items.first).to_contain_text("史料 119")
    assert not any("/vditor" in r or "/assets/KnowledgeEditor-" in r or "/api/goals/options" in r
                   or "/assets/markdown-" in r for r in requests), requests
    page.get_by_title("旧册", exact=True).click()
    expect(items).to_have_count(50)
    expect(items.first).to_contain_text("史料 059")
    page.route("**/api/knowledge/notes?*before_id=*", lambda r: r.fulfill(status=503, json={"detail": "暂时无法翻页"}), times=1)
    page.get_by_role("button", name="加载更多笔记").click()
    page.get_by_text("暂时无法翻页").wait_for()
    expect(items).to_have_count(50)
    button("重试").click()
    expect(items).to_have_count(60)
    expect(items.last).to_contain_text("史料 000")
    page.get_by_title("新册", exact=True).click()
    expect(items).to_have_count(50)
    expect(items.last).to_contain_text("史料 070")
    page.goto(url + f"/knowledge?note={oldest}")
    page.locator(".kb-article p", has_text="测试内容").wait_for()
    assert not any("/vditor" in r or "/assets/KnowledgeEditor-" in r for r in requests), requests
    button("编辑笔记").click()
    page.locator(".vditor [contenteditable=true]:visible").first.wait_for()
    page.get_by_label("笔记标题").fill("跨页保存")
    page.once("dialog", lambda dialog: dialog.dismiss())
    button("保存笔记").click()
    page.locator(".kb-article").wait_for()
    saved = page.request.get(url + f"/api/knowledge/notes/{oldest}", headers=recipient).json()
    assert saved["title"] == "跨页保存"
    assert "/api/knowledge/tree" not in requests
    assert not errors, errors
    print("PASS loaded older notebook, recovered second page, changed folder and edited deep link without copying")
    page.goto(url + "/timeline")
    label = page.locator(".summary-title")
    label.wait_for()
    original = label.inner_text()
    button("上一期").click()
    expect(label).not_to_have_text(original)
    button("下一期").click()
    expect(label).to_have_text(original)
    print("PASS previous and next period navigation on paged timeline with no more rows")
    page.goto(url + f"/knowledge?note={oldest}")
    # Simulate missing editor chunks. Plain text must stay editable, escaped and saveable.
    page.route("**/assets/KnowledgeEditor-*.js", lambda route: route.abort())
    page.route("**/assets/markdown-*.js", lambda route: route.abort())
    page.reload()
    page.locator(".kb-article", has_text="测试内容").wait_for()
    button("编辑笔记").click()
    text = "仍可编辑 <b>原文</b>"
    page.get_by_label("笔记正文").fill(text)
    button("保存笔记").click()
    expect(page.locator(".kb-article")).to_have_text(text)
    expect(page.locator(".kb-article b")).to_have_count(0)
    assert page.request.get(url + f"/api/knowledge/notes/{oldest}", headers=recipient).json()["content_md"] == text
    assert not errors, errors
    print("PASS lazy editor and Markdown, escaped plain-text fallback and save with missing chunks")
    page.context.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--screens", type=Path)
    options = parser.parse_args()
    with browser_scratch(prefix="lifeos-spaces-") as tmp:
        root = Path(tmp).resolve()
        with isolated_server(root) as url, sync_playwright() as pw:
            with pw.chromium.launch(channel="chrome") as chrome:
                run(chrome, root, url, options.screens)
