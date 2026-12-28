"""End-to-end coverage for reviewed deletion, stale notebook choices and scoped search."""
import argparse
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import expect, sync_playwright

from browser_e2e import browser_scratch, isolated_server
from browser_ui import button, capture, frame, item, register, resize, visit


class Library:
    def __init__(self, page, base, screens):
        self.page = page
        self.base = base
        self.screens = screens
        self.dialog = page.get_by_role("dialog")
        self.headers = register(page, base, "books-test")
        self.deletes = []
        self.searches = []
        self.tree_reads = []
        page.on("request", self.observe)

    def observe(self, request):
        if request.method == "DELETE":
            self.deletes.append(request)
        if "/api/knowledge/search" in request.url:
            self.searches.append(request)
        if "/api/knowledge/tree" in request.url:
            self.tree_reads.append(request.url)

    def call(self, path, data=None, method=None, headers=None):
        response = self.page.request.fetch(
            self.base + "/api/knowledge/" + path, method=method or ("POST" if data is not None else "GET"),
            data=data, headers={**self.headers, **(headers or {})})
        assert response.ok, (path, response.status)
        return response.json()

    def folder(self, domain, name):
        return self.call(f"domains/{domain['id']}/folders", {"name": name})

    def note(self, folder, title, body="整理访谈录音，核对原始资料。"):
        return self.call("notes", {"title": title, "content_md": body, "folder_id": folder["id"]})

    def remove_elsewhere(self, folder):
        path = f"folders/{folder['id']}"
        snapshot = self.call(path + "/delete-preview", {})
        self.call(path, method="DELETE", headers={"X-LifeOS-Preview": snapshot["revision"]})

    def menu(self, name):
        if not self.page.locator("#kb-collections").is_visible():
            button(self.page, "目录").click()
        trigger = button(self.page, f"「{name}」的更多操作")
        trigger.click()
        return trigger

    def review(self, name, kind="笔记本"):
        trigger = self.menu(name)
        self.page.get_by_text("删除" + kind, exact=True).click()
        expect(self.dialog).to_be_visible()
        return trigger

    def confirm(self, code):
        with self.page.expect_response(lambda r: r.request.method == "DELETE") as response:
            button(self.dialog, "永久删除").click()
        assert response.value.status == code, response.value.status
        if code == 200:
            expect(self.dialog).not_to_be_visible()
            self.page.wait_for_load_state("networkidle")
        assert len(self.deletes[-1].headers["x-lifeos-preview"]) == 64

    def shot(self, name):
        capture(self.page, self.screens, "collections-" + name)


def review_changes(app):
    page, dlg = app.page, app.dialog
    domain = app.call("domains", {"name": "城市观察"})
    first, second = [app.folder(domain, name) for name in ["实地采访", "日常资料"]]
    app.note(first, "长街上的修车铺")
    app.note(first, "街边咖啡馆的口述史")
    moved = app.note(second, "一张珍贵的老照片")
    visit(page, app.base, "notes")
    trigger = app.review(first["name"])
    expect(dlg).to_contain_text("2 篇笔记")
    expect(button(dlg, "取消")).to_be_focused()
    app.shot("folder")
    page.keyboard.press("Escape")
    expect(trigger).to_be_focused()
    assert not app.deletes
    app.review(first["name"])
    expect(dlg).to_contain_text("2 篇笔记")
    path = f"notes/{moved['id']}"
    app.call(path, {"folder_id": first["id"], "expected_updated_at": moved["updated_at"]}, "PUT")
    app.confirm(409)
    expect(dlg).to_contain_text("未删除任何内容")
    expect(button(dlg, "永久删除")).to_have_count(0)
    assert app.call(path)["folder_id"] == first["id"]
    app.shot("moved")
    button(dlg, "重新核对").click()
    expect(dlg).to_contain_text("多了 1 篇笔记")
    app.shot("review-folder")
    page.keyboard.press("Escape")
    page.wait_for_load_state("networkidle")
    assert len(app.deletes) == 1
    print("PASS folder move after opening, stale confirmation refused, retry only previews and Escape returns focus")

    note = app.note(second, "剧场工作手记")
    path = f"notes/{note['id']}"
    visit(page, app.base, "notes")
    app.review(domain["name"], "领域")
    expect(dlg).to_contain_text("4 篇笔记")
    app.shot("domain")
    app.call(path, {"content_md": "另一窗口刚刚保存的独家文字。", "expected_updated_at": note["updated_at"]}, "PUT")
    app.confirm(409)
    assert app.call(path)["content_md"] == "另一窗口刚刚保存的独家文字。"
    app.shot("modified")
    button(dlg, "重新核对").click()
    expect(dlg).to_contain_text("数量未变")
    expect(dlg.get_by_text("已更新", exact=True)).to_be_visible()
    app.shot("review-domain")
    button(dlg, "查看全部 4 篇").click()
    expect(dlg.locator("li")).to_have_count(4)
    expect(button(dlg, "永久删除")).to_have_count(0)
    app.shot("list")
    button(dlg, "返回概览").click()
    resize(page, 1366, 850)
    app.shot("desktop")
    resize(page, 320, 600)
    page.evaluate("document.documentElement.style.fontSize = '32px'")
    frame(page)
    assert dlg.evaluate("d=>d.scrollWidth<=d.clientWidth")
    expect(button(dlg, "永久删除")).to_be_in_viewport()
    app.shot("large")
    page.evaluate("document.documentElement.style.fontSize = ''")
    app.confirm(200)
    assert app.call("library")["total"] == 0
    assert len(app.deletes) == 3 and app.deletes[-1].headers["x-lifeos-preview"] != app.deletes[-2].headers["x-lifeos-preview"]
    resize(page)
    print("PASS same-count Markdown update protected, changed title marked, refreshed scope deletes once")


def check_failures(app):
    page, dlg = app.page, app.dialog
    start = len(app.deletes)
    domain = app.call("domains", {"name": "访谈底稿"})
    book = app.folder(domain, "原始笔录")
    for i in range(23):
        app.note(book, f"口述史第 {i + 1:02d} 篇")
    visit(page, app.base, "notes")
    preview_url = f"**/api/knowledge/folders/{book['id']}/delete-preview"
    page.route(preview_url, lambda route: route.fulfill(status=503), times=1)
    app.review(book["name"])
    expect(dlg).to_contain_text("读取删除范围失败")
    expect(dlg.locator(".danger")).to_have_count(0)
    button(dlg, "重新核对").click()
    button(dlg, "查看全部 23 篇").click()
    rows = dlg.locator("li")
    expect(rows).to_have_count(10)
    expect(rows.first).to_contain_text("口述史第 23 篇")
    expect(button(dlg, "上一页")).to_be_disabled()
    button(dlg, "下一页").click()
    expect(rows.first).to_contain_text("口述史第 13 篇")
    app.shot("page-two")
    button(dlg, "下一页").click()
    expect(rows).to_have_count(3)
    expect(rows.last).to_contain_text("口述史第 01 篇")
    expect(button(dlg, "下一页")).to_be_disabled()
    app.note(book, "刚刚移入")
    button(dlg, "上一页").click()
    expect(dlg).to_contain_text("查看清单时目录或笔记已变化")
    expect(dlg.locator(".danger")).to_have_count(0)
    assert len(app.deletes) == start
    button(dlg, "重新核对").click()
    expect(dlg).to_contain_text("多了 1 篇笔记")
    expect(dlg).to_contain_text("刚刚移入")
    print("PASS unavailable preview, three pages, membership changes invalidate all pages before deletion")

    def drop_ack(route):
        assert route.request.method == "DELETE"
        assert route.fetch().ok
        route.fulfill(status=503, json={"detail": "测试回执丢失"})

    page.route(f"**/api/knowledge/folders/{book['id']}", drop_ack, times=1)
    app.confirm(503)
    expect(dlg).to_contain_text("未收到删除确认")
    assert app.call("library")["total"] == 0
    replacement = app.folder(domain, book["name"])
    assert replacement["id"] == book["id"]
    survivor = app.note(replacement, "另一个笔记本中的新内容", "这篇文章来自新建笔记本")
    button(dlg, "重新核对").click()
    expect(dlg).to_contain_text("被替换")
    expect(dlg.locator(".danger")).to_have_count(0)
    app.shot("replaced")
    button(dlg, "返回目录").click()
    expect(page.locator(".kb-note-row")).to_have_count(1)
    expect(page.locator(".kb-note-row")).to_contain_text(survivor["title"])
    assert len(app.deletes) == start + 1
    assert app.call("library")["total"] == 1
    print("PASS lost delete response then same-name same-ID replacement never replays delete")


def check_drafts(app):
    page, dlg = app.page, app.dialog
    start = len(app.deletes)
    domain = app.call("domains", {"name": "未定稿"})
    book = app.folder(domain, "街区随笔")
    destination = app.folder(domain, "备用")
    original = app.note(book, "北门原稿")
    path = f"notes/{original['id']}"
    visit(page, app.base, "notes")
    page.locator(".kb-note-open", has_text=original["title"]).click()
    button(page, "编辑笔记").click()
    editor = page.locator(".vditor [contenteditable=true]:visible").first
    title = page.get_by_label("笔记标题", exact=True)
    title.fill("未提交的新标题")
    editor.fill("草稿里的现场记录")
    page.get_by_role("tab", name="笔记列表").click()
    button(page, f"「{original['title']}」的更多操作").click()
    item(page, "删除笔记").click()
    expect(dlg).to_contain_text("还有草稿")
    expect(dlg.locator(".danger")).to_have_count(0)
    button(dlg, "取消").click()
    app.review(domain["name"], "领域")
    expect(dlg).to_contain_text("1 篇相关草稿")
    expect(button(dlg, "永久删除")).to_have_count(0)
    app.shot("guarded")
    button(dlg, "查看草稿").click()
    expect(title).to_have_value("未提交的新标题")
    expect(editor).to_contain_text("草稿里的现场记录")
    assert app.call(path)["title"] == original["title"]
    assert len(app.deletes) == start
    print("PASS dirty background editor blocks single and domain removal, view restores active input")

    # The original was moved into another folder by a second writer, while this
    # editor still holds the old folder ID. The server must match the open note.
    app.call(path, {"folder_id": destination["id"]}, "PUT")
    app.review(destination["name"])
    expect(dlg).to_contain_text("1 篇相关草稿")
    button(dlg, "查看草稿").click()
    expect(editor).to_contain_text("草稿里的现场记录")
    assert len(app.deletes) == start
    button(page, "放弃修改").click()
    button(dlg, "放弃修改").click()
    expect(dlg).to_have_count(0)
    print("PASS a note moved into the target folder in another window still protects the local draft")

    visit(page, app.base, "notes")
    button(page, "目录").click()
    page.locator(".kb-folder-link", has_text=book["name"]).click()
    button(page, "新建笔记").click()
    title.fill("小巷里的故事")
    editor.fill("新建时的内容要保留")
    app.review(book["name"])
    expect(dlg).to_contain_text("1 篇相关草稿")
    button(dlg, "查看草稿").click()
    expect(title).to_have_value("小巷里的故事")
    app.remove_elsewhere(destination)
    app.remove_elsewhere(book)
    again = app.folder(domain, book["name"])
    assert again["id"] == book["id"]
    with page.expect_response(lambda r: r.url.endswith("/api/knowledge/notes") and r.request.method == "POST") as response:
        button(page, "保存笔记").click()
    assert response.value.status == 412
    picker = page.locator(".kb-compose-fields select").last
    expect(picker).to_have_value("")
    expect(button(page, "保存笔记")).to_be_disabled()
    expect(editor).to_contain_text("新建时的内容要保留")
    page.reload()
    expect(picker).to_have_value("")
    expect(editor).to_contain_text("新建时的内容要保留")
    expect(title).to_have_value("小巷里的故事")
    app.shot("reselect")
    picker.select_option(str(again["id"]))
    button(page, "保存笔记").click()
    expect(page.locator(".kb-article")).to_contain_text("新建时的内容要保留")
    assert [n["title"] for n in app.call("recent")].count("小巷里的故事") == 1
    print("PASS new draft blocks empty book removal and survives ID reuse, reload and explicit reselection")


def check_legacy_and_filing(app):
    page, dlg = app.page, app.dialog
    domain = app.call("domains", {"name": "通讯"})
    book = app.folder(domain, "本地来信")
    visit(page, app.base, "notes")
    button(page, "目录").click()
    page.locator(".kb-folder-link", has_text=book["name"]).click()
    button(page, "新建笔记").click()
    title = page.get_by_label("笔记标题", exact=True)
    title.fill("旧版本留下的初稿")
    editor = page.locator(".vditor [contenteditable=true]:visible").first
    editor.fill("上次来不及保存的句子")
    # Reproduce a v2.9 local draft without a target creation timestamp. Use
    # a pagehide listener after the editor flushes its own current version.
    key = page.evaluate("""() => Object.keys(localStorage).find(k => k.endsWith(
        ':' + sessionStorage['lifeos:window'] + ':knowledge'))""")
    assert key
    page.wait_for_function("key => JSON.parse(localStorage[key]).tabs[0].draft.content_md.includes('上次来不及保存的句子')", arg=key)
    assert page.evaluate("key=>JSON.parse(localStorage[key]).tabs[0].draft.folder_created_at", key)
    page.evaluate("""key=>window.addEventListener("pagehide", () => {
        const saved = JSON.parse(localStorage[key])
        delete saved.tabs[0].draft.folder_created_at
        localStorage[key] = JSON.stringify(saved)
    }, {once:true})""", key)
    page.reload()
    page.wait_for_load_state("networkidle")
    expect(title).to_have_value("旧版本留下的初稿")
    picker = page.locator(".kb-compose-fields select").last
    expect(picker).to_have_value("")
    expect(button(page, "保存笔记")).to_be_disabled()
    expect(editor).to_contain_text("上次来不及保存的句子")
    app.shot("legacy")
    picker.select_option(str(book["id"]))
    button(page, "保存笔记").click()
    expect(page.locator(".kb-article")).to_contain_text("上次来不及保存的句子")
    print("PASS old unversioned browser draft requires an explicit notebook and keeps its original content")

    visit(page, app.base, "today")
    button(page, "收件箱").click()
    page.get_by_label("收件箱内容").fill("清晨车站的来信")
    button(page, "暂存本机").click()
    button(page, "整理").click()
    page.route("**/api/knowledge/folders", lambda route: route.fulfill(status=503), times=1)
    dlg.get_by_label("保存为").select_option("note")
    expect(button(dlg, "确认保存为笔记")).to_be_disabled()
    button(dlg, "重新读取笔记本").click()
    picker = dlg.get_by_role("combobox", name="笔记本", exact=True)
    picker.select_option(str(book["id"]))
    app.remove_elsewhere(book)
    again = app.folder(domain, book["name"])
    assert again["id"] == book["id"]
    button(dlg, "确认保存为笔记").click()
    expect(dlg).to_contain_text("被替换")
    expect(picker).to_have_value("")
    expect(picker).to_be_enabled()
    expect(button(dlg, "确认保存为笔记")).to_be_disabled()
    expect(page.locator(".inbox-item")).to_contain_text("清晨车站的来信")
    app.shot("inbox")
    assert not any(n["title"] == "清晨车站的来信" for n in app.call("recent"))
    picker.select_option(str(again["id"]))
    button(dlg, "确认保存为笔记").click()
    expect(page.locator(".inbox-item")).to_have_count(0)
    assert [n["title"] for n in app.call("recent")].count("清晨车站的来信") == 1
    print("PASS inbox reads folders only, retries unavailable picker and never files to a replacement silently")


def check_search(app):
    page = app.page
    domain = app.call("domains", {"name": "声音地图"})
    north, south = [app.folder(domain, name) for name in ("北城录音", "南城录音")]
    first = app.note(north, "清晨电车", "采访清单 · 录音前先试听")
    app.note(north, "录音器材", "现场清点")
    app.note(south, "录音备忘录", "只在另一笔记本出现")
    for n in range(46):
        app.note(north, f"音景样本 {n + 1:02d}", "生活街巷实地记录")
    visit(page, app.base, "notes")
    button(page, "目录").click()
    page.locator(".kb-folder-link", has_text=north["name"]).click()
    rows = page.locator(".kb-note-open")
    expect(rows).to_have_count(48)
    query = page.get_by_label("搜索笔记", exact=True)
    expect(query).to_have_attribute("placeholder", "在当前笔记本中搜索")
    # Two separate edits, then two Enter presses must consume just one timer.
    # Inserting a whole phrase in one edit does not touch the OS clipboard.
    before = len(app.searches)
    query.focus()
    page.keyboard.insert_text("录")
    page.keyboard.insert_text("音")
    query.press("Enter")
    query.press("Enter")
    expect(rows).to_have_count(2)
    page.wait_for_load_state("networkidle")
    assert [r.post_data_json["q"] for r in app.searches[before:]] == ["录音"]
    button(page, "清空").click()
    expect(rows).to_have_count(48)
    query.focus()
    page.keyboard.insert_text("录音器材")
    expect(rows).to_have_count(1)
    query.press("Enter")
    page.wait_for_load_state("networkidle")
    assert [r.post_data_json["q"] for r in app.searches[before:]] == ["录音", "录音器材"]
    button(page, "清空").click()
    expect(rows).to_have_count(48)
    print("PASS rapid text entry, repeated Enter and a whole phrase each issue just one matching search")

    before = len(app.searches)
    query.focus()
    query.dispatch_event("compositionstart")
    query.fill("luyin")
    query.press("Enter")
    page.wait_for_timeout(220)
    assert len(app.searches) == before
    query.fill("录音")
    query.dispatch_event("compositionend")
    expect(rows).to_have_count(2)
    assert len(app.searches) == before + 1
    assert app.searches[-1].post_data_json["folder_id"] == north["id"]
    expect(rows.first).to_contain_text("录音器材")
    expect(rows.last).to_contain_text("清晨电车")
    expect(rows.first.locator("strong mark")).to_have_text("录音")
    expect(rows.last.locator(".kb-snippet mark")).to_have_text("录音")
    expect(page.locator(".kb-list-heading")).to_contain_text("共 2 篇")
    assert all(b.bounding_box()["height"] >= 40 for b in page.locator(".kb-filters button").all())
    app.shot("scope")
    titles = page.get_by_role("checkbox", name="仅搜标题")
    titles.check()
    expect(rows).to_have_count(1)
    expect(rows.first).to_contain_text("录音器材")
    assert len(app.searches) == before + 2
    filtered = app.searches[-1].post_data_json
    assert filtered["title_only"] and filtered["folder_id"] == north["id"] and filtered["q"] == "录音"
    expect(page.locator(".kb-snippet")).to_have_count(0)
    app.shot("titles")
    button(page, "全部笔记").click()
    expect(rows).to_have_count(2)
    assert "folder_id" not in app.searches[-1].post_data_json
    expect(rows.first).to_contain_text("录音备忘录")
    assert len(app.searches) == before + 3
    assert app.searches[-1].post_data_json == {k: v for k, v in filtered.items()
                                              if k not in ("folder_id", "folder_created_at")}
    query.fill("采访清单")
    button(page, "同时搜索正文").click()
    expect(rows).to_have_count(1)
    expect(rows.first).to_contain_text(first["title"])
    query.fill("只在另一笔记本出现")
    button(page, "当前笔记本").click()
    expect(rows).to_have_count(0)
    button(page, "在全部笔记中查找").click()
    expect(rows).to_have_count(1)
    expect(rows.first).to_contain_text("南城录音")
    print("PASS IME commits one query, title and scope filters issue one request each, widen scope without retyping")

    button(page, "当前笔记本").click()
    query.fill("音景样本")
    expect(rows).to_have_count(40)
    expect(page.locator(".kb-list-heading")).to_contain_text("已显示 40 篇")
    button(page, "加载更多匹配笔记").click()
    expect(page.locator(".kb-list-heading")).to_contain_text("共 46 篇")
    expect(rows).to_have_count(46)
    assert len(set(rows.locator("strong").all_inner_texts())) == 46
    target = rows.nth(43)
    target.evaluate("el=>el.scrollIntoView({block:'center'})")
    count = len(app.searches)
    name = target.locator("strong").inner_text()
    target.click()
    expect(page.locator(".kb-document-heading h2")).to_have_text(name)
    page.get_by_role("tab", name="笔记列表").click()
    expect(target).to_be_focused()
    expect(rows).to_have_count(46)
    expect(query).to_have_value("音景样本")
    expect(button(page, "当前笔记本")).to_have_attribute("aria-pressed", "true")
    page.wait_for_load_state("networkidle")
    assert len(app.searches) == count
    print("PASS scoped search pagination, second-page focus and retained results without an extra request")

    page.route("**/api/knowledge/search", lambda route: route.fulfill(status=503, json={"detail": "暂时无法查询"}), times=1)
    query.fill("录音")
    expect(page.get_by_role("alert")).to_contain_text("暂时无法查询")
    button(page, "重试").click()
    expect(rows).to_have_count(2)
    delayed = []
    page.route("**/api/knowledge/search", lambda route: delayed.append(route), times=1)
    query.fill("生活街巷")
    with page.expect_request(lambda r: r.url.endswith("/api/knowledge/search") and "folder_id" not in r.post_data_json):
        page.wait_for_timeout(250)
        button(page, "全部笔记").click()
    assert len(delayed) == 1
    expect(rows).to_have_count(40)
    delayed[0].fulfill(json={"notes": [{"id": 999999, "title": "过期的结果"}], "next_cursor": None})
    page.wait_for_load_state("networkidle")
    expect(page.get_by_text("过期的结果")).to_have_count(0)
    assert all(r.method == "POST" and r.url.endswith("/api/knowledge/search") for r in app.searches)
    print("PASS scoped search retry, outdated responses ignored and terms absent from request URLs")

    query.fill("录音")
    expect(rows).to_have_count(3)
    page.evaluate("window.scrollTo(0,0)")
    for width, height, font in [(320, 740, 16), (390, 844, 24), (320, 740, 32), (844, 390, 16), (1366, 840, 16)]:
        page.evaluate("px=>document.documentElement.style.fontSize=px+'px'", font)
        resize(page, width, height)
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+1"), (width, font)
        assert page.locator(".kb-filters").evaluate("el=>el.scrollWidth<=el.clientWidth+1")
        assert all(b.evaluate("el=>el.scrollWidth<=el.clientWidth+1") for b in page.locator(".kb-filters button").all())
    app.shot("search-desktop")
    page.evaluate("document.documentElement.dataset.theme='dark'")
    resize(page)
    app.shot("search-dark")
    button(page, "清空").click()
    expect(rows).to_have_count(48)
    print("PASS responsive search filters, 320–1366 CSS pixels, enlarged text and return to notebook")

    app.note(north, "列表 <B>%_.*</B> 正文", "清单 <b>%_.*</b> 不应被当作标签")
    query.fill("<b>%_.*</b>")
    expect(rows).to_have_count(1)
    expect(rows.locator("strong mark")).to_have_text("<B>%_.*</B>")
    expect(rows.locator(".kb-snippet mark")).to_have_text("<b>%_.*</b>")
    expect(rows.locator("b")).to_have_count(0)
    print("PASS literal title and snippet highlights preserve punctuation, original case and markup as text")
    check_first_page(app, north, south)


def check_first_page(app, book, other):
    page = app.page
    for i in range(9):
        app.note(book, f"北站候车室 {i + 1}")
    app.note(other, "南城候车室")
    initial = [row for row in app.call("library")["notes"] if row["folder_id"] == book["id"]]
    assert 0 < len(initial) < 50
    visit(page, app.base, "notes")
    path = f"notes?folder_id={book['id']}"
    from urllib.parse import quote
    version = next(f["created_at"] for f in app.call("folders") if f["id"] == book["id"])
    url = app.base + "/api/knowledge/" + path + "&folder_created_at=" + quote(version, safe="")
    pending = []
    page.route(url, lambda route: pending.append(route), times=1)
    button(page, "目录").click()
    with page.expect_request(url):
        page.locator(".kb-folder-link", has_text=book["name"]).click()
    rows = page.locator(".kb-note-open")
    ids = lambda: rows.evaluate_all("items => items.map(el=>Number(el.dataset.noteId))")
    expect(rows).to_have_count(len(initial))
    expected = [item["id"] for item in initial]
    assert ids() == expected and len(pending) == 1
    assert "before" not in pending[0].request.url
    pending.pop().fulfill(status=503, json={"detail": "此页暂时不可用"})
    expect(page.get_by_role("alert")).to_contain_text("此页暂时不可用")
    assert ids() == expected

    # Make the retained titles stale before retry. The page must be replaced
    # from its first row. A cursor derived from the partial list would miss both changes.
    app.call(f"notes/{expected[0]}", {"folder_id": other["id"]}, "PUT")
    latest = app.note(book, "末班车出发")
    with page.expect_response(url) as response:
        button(page, "重试").evaluate("el => el.click()")
    assert response.value.status == 200
    expect(rows).to_have_count(50)
    assert ids() == [row["id"] for row in app.call(path)["notes"]]
    assert ids()[0] == latest["id"] and expected[0] not in ids()
    page.get_by_role("button", name="加载更多笔记").click()
    expect(rows).to_have_count(58)
    assert len(set(ids())) == 58

    visit(page, app.base, "notes")
    page.route(url, lambda route: pending.append(route), times=1)
    button(page, "目录").click()
    with page.expect_request(url):
        page.locator(".kb-folder-link", has_text=book["name"]).click()
    button(page, "目录").click()
    page.locator(".kb-folder-link", has_text=other["name"]).click()
    expect(page.locator(".kb-list-heading h2")).to_have_text(other["name"])
    fresh = [row["id"] for row in app.call(f"notes?folder_id={other['id']}")["notes"]]
    # A previous networkidle event says nothing about a client-side book
    # switch. Wait for its full page before delivering the obsolete one.
    expect(rows).to_have_count(len(fresh))
    assert ids() == fresh
    pending.pop().fulfill(json={"notes": initial, "has_more": True})
    frame(page)
    assert ids() == fresh
    print("PASS immediate current-book titles, failed refresh, retry from top, no duplicate or missing IDs and no late overwrite")


def check_versioned_reads(app):
    page = app.page
    area = app.call("domains", {"name": "原地核对"})
    book = app.folder(area, "夏天的访谈")
    latest = [app.note(book, f"傍晚的田野 {i:02d}") for i in range(54)][-1]
    pages = []

    def observe(request):
        if "/api/knowledge/notes?" in request.url:
            pages.append(request.url)

    page.on("request", observe)
    visit(page, app.base, "notes")
    button(page, "目录").click()
    page.locator(".kb-folder-link", has_text=book["name"]).click()
    rows = page.locator(".kb-note-open")
    expect(rows).to_have_count(50)
    expect(rows.first).to_contain_text(latest["title"])
    frame(page)
    assert not pages, pages
    print("PASS full 50-row notebook prefix reuses the existing library page without a second fetch")

    # A second writer replaces both the folder and the largest note id.
    app.remove_elsewhere(book)
    replacement = app.folder(area, "冬天的访谈")
    assert book["id"] == replacement["id"] and book["created_at"] != replacement["created_at"]
    for i in range(54):
        current = app.note(replacement, f"本机新版本 {i:02d}", "重新建立的材料")
    assert current["id"] == latest["id"]
    rows.first.tap()
    expect(page.get_by_role("alert")).to_contain_text("请刷新列表后重新选择")
    assert "重新建立的材料" not in page.locator("body").inner_text()
    expect(button(page, "编辑笔记")).to_have_count(0)
    app.shot("stale-note")
    page.route("**/api/knowledge/library", lambda r: r.fulfill(status=503, json={"detail": "刷新失败"}), times=1)
    button(page, "刷新列表").tap()
    expect(page.get_by_text("目录读取失败，请重新刷新。")).to_be_visible()
    expect(rows).to_have_count(0)
    button(page, "刷新列表").tap()
    expect(page.get_by_role("alert")).to_contain_text("原笔记本已删除或被替换")
    expect(rows).to_have_count(0)
    page.locator(".kb-folder-link", has_text=replacement["name"]).tap()
    expect(rows).to_have_count(50)
    expect(rows.first).to_contain_text(current["title"])
    print("PASS reused note id never opens replacement content and directory refresh requires explicit selection")

    # An old continuation must never append different-book rows on id reuse.
    app.remove_elsewhere(replacement)
    other = app.folder(area, "春天的访谈")
    assert other["id"] == replacement["id"]
    selected = app.note(other, "另一份材料")
    page.get_by_role("button", name="加载更多笔记").click()
    expect(page.get_by_role("alert")).to_contain_text("原笔记本已删除或被替换")
    expect(rows).to_have_count(0)
    assert len(pages) == 1 and "folder_created_at=" in pages[0] and "before_id=" in pages[0], pages
    app.shot("stale-page")
    button(page, "刷新目录").tap()
    page.locator(".kb-folder-link", has_text=other["name"]).tap()
    expect(rows).to_have_count(1)
    expect(rows.first).to_contain_text("另一份材料")
    rows.first.tap()
    expect(page.locator(".kb-article")).to_contain_text("整理访谈录音")
    page.remove_listener("request", observe)
    print("PASS stale continuation stops, no mixed pages, restored access after reselecting the book")

    # Re-opening a search result must check the version even if its id is
    # already present on a tab. A live editor is never replaced this way.
    path = f"notes/{selected['id']}"
    query = page.get_by_label("搜索笔记", exact=True)
    for step in (1, 2):
        revised = f"多窗口修订第{step}版"
        app.call(path, {"content_md": revised, "expected_updated_at": app.call(path)["updated_at"]}, "PUT")
        query.fill(revised)
        expect(rows).to_have_count(1)
        rows.first.tap()
        if step == 1:
            expect(page.locator(".kb-article")).to_contain_text(revised)
            expect(page.get_by_role("tab")).to_have_count(2)
            button(page, "编辑笔记").click()
            title = page.get_by_label("笔记标题", exact=True)
            title.fill("继续修改这篇笔记")
        else:
            expect(title).to_have_value("继续修改这篇笔记")
            expect(page.get_by_text("原笔记版本已变化", exact=False)).to_be_visible()
            assert app.call(path)["content_md"] == revised
    print("PASS fresh result replaces the old reader in place and leaves an active draft intact")


def check_transitions(app):
    page = app.page
    resize(page, 1366, 840)
    visit(page, app.base, "notes")
    button(page, "新建笔记").click()
    title = page.get_by_label("笔记标题", exact=True)
    title.fill("切换页面前的输入")
    editor = page.locator(".vditor [contenteditable=true]:visible").first
    editor.wait_for()

    def content():
        return page.evaluate("""() => {
            const suffix = ':' + sessionStorage['lifeos:window'] + ':knowledge'
            const key = Object.keys(localStorage).find(k => k.endsWith(suffix))
            return key && JSON.parse(localStorage[key]).tabs[0].draft.content_md
        }""")

    def verify(text):
        expect(editor).to_contain_text(text)
        assert text in content()
        expect(title).to_have_value("切换页面前的输入")

    records = page.get_by_role("link", name="记录", exact=True)
    library = page.get_by_role("link", name="知识库", exact=True)
    editor.fill("马上切换第0")
    page.reload()
    verify("马上切换第0")
    editor.fill("马上切换第1")
    records.evaluate("el => el.click()")
    page.wait_for_url("**/records")
    library.click()
    verify("马上切换第1")
    app.shot("fast-exit")
    editor.fill("马上切换第2")
    page.evaluate("history.back()")
    page.wait_for_url("**/records")
    page.evaluate("history.forward()")
    page.wait_for_url("**/knowledge")
    verify("马上切换第2")
    editor.fill("马上切换第3")
    page.get_by_label("搜索笔记", exact=True).fill("作品")
    button(page, "清空").click()
    verify("马上切换第3")
    print("PASS latest keystrokes survive immediate reload, route navigation, history back/forward and inline search")

    page.evaluate("""() => {
        const set = Storage.prototype.setItem
        window.allowDraftWrites = () => { Storage.prototype.setItem = set }
        Storage.prototype.setItem = function(key, value) {
            if (key.endsWith(':knowledge')) throw new DOMException('quota', 'QuotaExceededError')
            return set.call(this, key, value)
        }
    }""")
    editor.fill("存储已满时也不能丢的句子")
    records.evaluate("el => el.click()")
    expect(app.dialog).to_contain_text("浏览器未能保存最新草稿")
    assert page.url.endswith("/knowledge") and "马上切换第3" in content()
    app.shot("quota")
    button(app.dialog, "取消").click()
    expect(editor).to_contain_text("存储已满时也不能丢的句子")
    page.evaluate("allowDraftWrites()")
    records.click()
    page.wait_for_url("**/records")
    library.click()
    verify("存储已满时也不能丢的句子")
    button(page, "放弃修改").click()
    button(app.dialog, "放弃修改").click()
    expect(title).to_have_count(0)
    assert not content()
    resize(page)
    print("PASS quota failure blocks immediate navigation, preserves previous draft, recovers after retry and explicit discard")


def check_notebooks(app):
    page, dlg = app.page, app.dialog
    start = len(app.deletes)
    area = app.call("domains", {"name": "环城纪事"})
    names = ["城北", "城南", "城西", "城东", "小街", "桥面", "桥下", "商铺", "巷子", "店招", "风景", "留白"]
    books = [app.folder(area, title) for title in names]
    app.note(books[0], "步行路线")
    app.note(books[-2], "步行路线")
    visit(page, app.base, "notes")
    app.review(area["name"], "领域")
    expect(dlg).to_contain_text("12 个笔记本")
    rows = dlg.locator("li")
    expect(rows).to_have_count(2)
    expect(rows.first).to_contain_text("风景 / 步行路线")
    expect(rows.last).to_contain_text("城北 / 步行路线")
    app.shot("books-overview")
    button(dlg, "查看全部 12 个笔记本").click()
    expect(rows).to_have_count(10)
    expect(rows.last).to_contain_text("店招")
    expect(button(dlg, "永久删除")).to_have_count(0)
    button(dlg, "下一页").click()
    expect(rows).to_have_count(2)
    expect(rows.first).to_contain_text("1 篇")
    expect(rows.last).to_contain_text("留白")
    expect(rows.last).to_contain_text("0 篇")
    app.shot("books-list")
    button(dlg, "返回概览").click()
    button(dlg, "查看全部 12 个笔记本").click()
    expect(rows).to_have_count(10)
    app.folder(area, "夜晚")
    button(dlg, "下一页").click()
    expect(dlg).to_contain_text("查看清单时目录或笔记已变化")
    expect(button(dlg, "永久删除")).to_have_count(0)
    button(dlg, "重新核对").click()
    expect(dlg).to_contain_text("多了 1 个笔记本")
    button(dlg, "取消").click()
    assert len(app.deletes) == start
    print("PASS complete notebook list includes empty books, duplicate titles have paths, a new book invalidates both pages")


def check_other_window(app):
    page, dlg = app.page, app.dialog
    start = len(app.deletes)
    area = app.call("domains", {"name": "双城"})
    book = app.folder(area, "河对岸")
    safe = app.folder(area, "已核对")
    original = app.note(book, "旧渡口")
    visit(page, app.base, "notes")
    other = page.context.new_page()
    try:
        visit(other, app.base, "notes")
        other.locator(".kb-note-open", has_text=original["title"]).click()
        button(other, "编辑笔记").click()
        editor = other.locator(".vditor [contenteditable=true]:visible").first
        editor.wait_for()
        frame(other)
        assert not other.evaluate("""() => Object.keys(localStorage).some(
            key => key.startsWith('lifeos:draft:') && key.endsWith(':knowledge'))""")
        title = other.get_by_label("笔记标题", exact=True)
        app.review(book["name"])
        expect(button(dlg, "永久删除")).to_be_visible()
        title.fill("仅在另一窗口出现的标题")
        editor.fill("刚输入的一段本机草稿")
        expect(other.get_by_text("草稿已保存在本机浏览器", exact=True)).to_be_visible()
        button(dlg, "永久删除").click()
        expect(dlg).to_contain_text("其他窗口的草稿已变化")
        assert len(app.deletes) == start
        with page.expect_request("**/delete-preview") as request:
            button(dlg, "重新核对").click()
        expect(dlg).to_contain_text("其他窗口有 1 篇相关草稿")
        assert request.value.post_data_json == {"note_ids": [original["id"]], "folder_ids": [book["id"]]}
        expect(dlg).not_to_contain_text("仅在另一窗口")
        expect(button(dlg, "永久删除")).to_have_count(0)
        app.shot("other")
        button(dlg, "取消").click()
        if page.locator("#kb-collections").is_visible():
            button(page, "收起目录").click()
        button(page, f"「{original['title']}」的更多操作").click()
        item(page, "删除笔记").click()
        expect(button(dlg, "保留草稿并删除原文")).to_be_visible()
        button(dlg, "取消").click()
        app.review(safe["name"])
        expect(button(dlg, "永久删除")).to_be_visible()
        expect(dlg).not_to_contain_text("相关草稿")
        button(dlg, "取消").click()
        app.review(book["name"])
        button(dlg, "保留草稿并删除目录").click()
        expect(dlg).to_have_count(0)
        assert len(app.deletes) == start + 1

        other.reload()
        expect(title).to_have_value("仅在另一窗口出现的标题")
        expect(editor).to_contain_text("刚输入的一段本机草稿")
        picker = other.locator(".kb-compose-fields select").last
        expect(picker).to_have_value("")
        picker.select_option(str(safe["id"]))
        button(other, "保存笔记").click()
        expect(other.get_by_role("alert")).to_contain_text("原笔记已删除")
        button(other, "另存为新笔记").click()
        expect(other.locator(".kb-article")).to_contain_text("刚输入的一段本机草稿")
        found = [n for n in app.call("recent") if n["title"] == "仅在另一窗口出现的标题"]
        assert len(found) == 1
        copy = app.call(f"notes/{found[0]['id']}")
        assert copy["folder_id"] == safe["id"] and "刚输入的一段本机草稿" in copy["content_md"]
    finally:
        other.close()
    print("PASS two independent windows, late unsaved draft cancels delete, scoped IDs only, explicit removal and save as copy")


def check_panels(app):
    page, dlg = app.page, app.dialog
    before = len(app.deletes)
    domain = app.call("domains", {"name": "城市速写"})
    book = app.folder(domain, "候车室")
    app.note(book, "没有整理完的笔记")
    pending, writes = [], []
    page.on("request", lambda r: writes.append(r) if r.url.endswith("/api/inbox/confirm") else None)

    page.route("**/assets/CollectionDelete-*.js", lambda route: pending.append(route), times=1)
    visit(page, app.base, "notes")
    assert not pending
    trigger = app.review(book["name"])
    expect(dlg).to_contain_text("正在打开")
    expect(button(dlg, "取消")).to_be_focused()
    page.keyboard.press("Escape")
    expect(trigger).to_be_focused()
    assert len(pending) == 1
    pending.pop().continue_()
    page.wait_for_load_state("networkidle")
    expect(dlg).to_have_count(0)
    assert len(app.deletes) == before

    # Vite can preload and then request a failed module again. Keep both offline.
    page.route("**/assets/CollectionDelete-*.js", lambda route: route.abort())
    visit(page, app.base, "notes")
    trigger = app.review(book["name"])
    expect(dlg.get_by_role("alert")).to_contain_text("内容已保留")
    expect(button(dlg, "永久删除")).to_have_count(0)
    button(dlg, "关闭").click()
    expect(trigger).to_be_focused()
    page.unroute("**/assets/CollectionDelete-*.js")
    visit(page, app.base, "notes")
    app.review(book["name"])
    expect(dlg).to_contain_text("没有整理完的笔记")
    button(dlg, "取消").click()
    assert len(app.deletes) == before
    print("PASS delayed and unavailable delete panel, cancel, focus, reload and zero unintended deletes")

    page.route("**/assets/InboxFiling-*.js", lambda route: route.abort())
    visit(page, app.base, "today")
    button(page, "收件箱").click()
    page.get_by_label("收件箱内容").fill("候车室里听到的故事")
    button(page, "暂存本机").click()
    button(page, "整理").click()
    expect(dlg.get_by_role("alert")).to_contain_text("内容已保留")
    button(dlg, "关闭").click()
    expect(button(page, "整理")).to_be_focused()
    page.unroute("**/assets/InboxFiling-*.js")
    visit(page, app.base, "today")
    button(page, "收件箱").click()
    expect(page.locator(".inbox-item")).to_contain_text("候车室里听到的故事")
    button(page, "整理").click()
    expect(dlg.get_by_label("保存为")).to_be_visible()
    assert not writes
    print("PASS offline inbox staging, filing panel unavailable, reload and recovery without replay")


def run(browser, base, screens):
    errors, external = [], []
    context = browser.new_context(viewport={"width": 390, "height": 844}, locale="zh-CN", has_touch=True,
                                  is_mobile=True, device_scale_factor=1, color_scheme="light", service_workers="block")
    context.set_default_timeout(8000)
    context.on("weberror", lambda event: errors.append(str(event.error)))

    def local(route):
        if route.request.url.startswith((base + "/", "data:", "blob:")):
            route.continue_()
        else:
            external.append(urlparse(route.request.url).hostname)
            route.abort()

    context.route("**/*", local)
    app = Library(context.new_page(), base, screens)
    try:
        review_changes(app)
        check_failures(app)
        check_drafts(app)
        check_legacy_and_filing(app)
        check_search(app)
        check_transitions(app)
        check_notebooks(app)
        check_other_window(app)
        check_panels(app)
        check_versioned_reads(app)
    except Exception:
        app.shot("error")
        raise
    finally:
        context.close()
    assert not errors and not external and not app.tree_reads, (errors, external, app.tree_reads)
    print("PASS no full-tree request, external connection or page error, Chrome", browser.version)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--screens", type=Path)
    options = parser.parse_args()
    if options.screens:
        options.screens.mkdir(parents=True, exist_ok=True)
    with browser_scratch(prefix="lifeos-collections-") as directory:
        with isolated_server(Path(directory).resolve()) as server, sync_playwright() as pw:
            with pw.chromium.launch(channel="chrome") as chrome:
                run(chrome, server, options.screens)
