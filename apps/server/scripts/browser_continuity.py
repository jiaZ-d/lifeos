"""Browser regression coverage for retries, interrupted work and keyboard input."""
import argparse
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import expect, sync_playwright

from browser_e2e import browser_scratch, isolated_server
from browser_ui import FILE, VIEWS, button, capture, draft, frame, item, register, resize, seed, visit


def lose_response(route):
    """Let the write commit, then conceal its success from the browser."""
    assert route.request.method in ("POST", "PUT")
    assert route.fetch().ok
    route.fulfill(status=503, json={"detail": "测试回执丢失"})


def check_notes(page, base, request, screens):
    def click(text):
        button(page, text).click()

    def lost(url, action="保存笔记"):
        page.route("**/api/" + url, lose_response, times=1)
        click(action)
        page.get_by_text("测试回执丢失", exact=False).first.wait_for()

    domain = request("knowledge/domains", {"name": "写作"})
    request(f"knowledge/domains/{domain['id']}/folders", {"name": "访谈"})
    visit(page, base, "notes")
    title = page.get_by_label("笔记标题", exact=True)
    editor = page.locator(".vditor [contenteditable=true]:visible").first
    article = page.locator(".kb-article")
    notes = "knowledge/notes"
    recent = "knowledge/recent"
    click("新建笔记")
    title.fill("初稿")
    editor.fill("正文第一段")
    lost(notes)
    [original] = request(recent)
    target = f"{notes}/{original['id']}"
    before = request(target)
    page.reload()
    expect(title).to_have_value("初稿")
    expect(editor).to_contain_text("正文第一段")
    click("保存笔记")
    article.wait_for()
    assert request(recent) == [original] and request(target) == before
    click("编辑笔记")
    editor.wait_for()
    title.fill("第二稿")
    lost(target)
    before = request(target)
    page.reload()
    editor.wait_for()
    page.keyboard.press("Control+s")
    article.wait_for()
    assert before["title"] == "第二稿" and request(target) == before
    assert len(request(recent)) == 1
    print("PASS new and edited note survive lost acknowledgement and reload without duplicate or extra update")

    click("新建笔记")
    editor.wait_for()
    title.fill("第一次下笔")
    lost(notes)
    title.fill("再次修改")
    page.reload()
    editor.wait_for()
    click("保存笔记")
    click("核对版本")
    compare = page.get_by_role("region", name="版本差异")
    expect(compare).to_contain_text("第一次下笔")
    expect(compare).to_contain_text("再次修改")
    capture(page, screens, "note-compare")
    click("继续编辑原笔记")
    [saved] = [row for row in request(recent) if row["title"] == "第一次下笔"]
    target = f"{notes}/{saved['id']}"
    expect(title).to_have_value("再次修改")
    assert request(target)["title"] == "第一次下笔"
    request(target, {"title": "另一窗口", "content_md": "修订意见"}, "PUT")
    click("保存笔记")
    click("核对版本")
    expect(compare).to_contain_text("修订意见")
    click("继续编辑原笔记")
    request(target, {"title": "另一窗口的新结论"}, "PUT")
    click("保存笔记")
    click("核对版本")
    expect(compare).to_contain_text("另一窗口的新结论")
    click("返回草稿")
    lost(notes, "另存为新笔记")
    page.reload()
    editor.wait_for()
    click("保存笔记")
    article.wait_for()
    rows = request(recent)
    assert len(rows) == 3 and {r["title"] for r in rows} == {"第二稿", "再次修改", "另一窗口的新结论"}
    assert request(target)["title"] == "另一窗口的新结论"
    print("PASS changed retry, explicit comparison, renewed conflict and lost save-as-copy acknowledgement")

    # A title change also makes the tab dirty. Change only the body here
    # so Markdown normalization cannot conceal the loss of an unsaved draft.
    saved_id = next(r["id"] for r in rows if r["title"] == "再次修改")
    target = f"{notes}/{saved_id}"
    click("编辑笔记")
    editor.fill("正文单独修改")
    expect(page.locator(".kb-compose")).to_contain_text("草稿已保存在本机")
    request(target, {"content_md": "另一份正文"}, "PUT")
    click("保存笔记")
    click("核对版本")
    expect(compare).to_contain_text("正文单独修改")
    click("继续编辑原笔记")
    for _ in range(2):
        page.reload()
        expect(editor).to_contain_text("正文单独修改")
        expect(page.locator(".kb-compose")).to_contain_text("草稿已保存在本机")
    assert request(target)["content_md"] == "另一份正文"
    click("保存笔记")
    article.wait_for()
    assert request(target)["content_md"].strip() == "正文单独修改" and len(request(recent)) == 3
    print("PASS body-only note edits survive version comparison and two reloads")
    check_first_undo(page, request, target)


def check_first_undo(page, request, target):
    """The initial snapshot must exist before the editor's first debounced input."""
    original = request(target)["content_md"].strip()
    toolbar = page.locator(".vditor-toolbar")
    undo = toolbar.locator('[data-type="undo"]')
    redo = toolbar.locator('[data-type="redo"]:not(.vditor-menu--disabled)')
    for split in (False, True):
        button(page, "编辑笔记").click()
        if split:
            button(page, "分屏").click()
            editor = page.locator(".vditor textarea.vditor-sv:visible")
        else:
            editor = page.locator(".vditor [contenteditable=true]:visible").first
        # Replace the first line immediately, before any previous edit or idle pause.
        editor.press("Control+Home")
        editor.press("Shift+End")
        page.keyboard.insert_text("第一次替换")
        # Don't wait for the toolbar to enable: the first undo must work even
        # while the text is still part of a pending group of keystrokes.
        if split:
            undo.click()
        else:
            editor.press("Control+z")
        expect(redo).to_be_visible()
        if split:
            assert editor.input_value().strip() == original
        else:
            expect(editor).to_contain_text(original)
            expect(editor).not_to_contain_text("第一次替换")
        redo.click()
        expect(redo).to_have_count(0)
        if split:
            assert editor.input_value().strip() == "第一次替换"
        else:
            expect(editor).to_contain_text("第一次替换")
            undo.click()
            expect(editor).to_contain_text(original)
        button(page, "保存笔记").click()
        page.locator(".kb-article").wait_for()
        assert request(target)["content_md"].strip() == ("第一次替换" if split else original)
    print("PASS immediate first edit, keyboard undo, toolbar redo and undo, saved text in both editor modes")


def check_onboarding(page, screens):
    panel = page.locator(".onboarding-card")
    panel.locator(":scope > summary").click()
    card = panel.locator(".growth-card").first
    expect(card).to_be_visible()
    assert card.evaluate("el => getComputedStyle(el).display") == "grid"
    assert not page.evaluate("""performance.getEntriesByType('resource').some(
        r => /\\/assets\\/(Settings|Knowledge|Stats|page-controls)-/.test(r.name))""")
    card.scroll_into_view_if_needed()
    capture(page, screens, "onboarding")
    panel.locator(":scope > summary").click()
    print("PASS first account setup styled before visiting settings, no unrelated route imports")


def check_library(page, base, request):
    button(page, "新建笔记").click()
    page.get_by_label("笔记标题", exact=True).fill("跨窗口的随笔")
    page.locator(".vditor [contenteditable=true]:visible").first.fill("先写在浏览器里")
    page.route("**/api/knowledge/notes", lose_response, times=1)
    button(page, "保存笔记").click()
    page.get_by_text("测试回执丢失", exact=False).first.wait_for()
    before = request("knowledge/recent")
    context = page.context
    page.close()
    page = context.new_page()
    visit(page, base, "notes")
    page.locator(".draft-shelf summary").click()
    with page.expect_navigation():
        button(page, "在此恢复").click()
    title = page.get_by_label("笔记标题", exact=True)
    expect(title).to_have_value("跨窗口的随笔")
    expect(page.locator(".vditor [contenteditable=true]:visible").first).to_contain_text("先写在浏览器里")
    button(page, "保存笔记").click()
    page.locator(".kb-article").wait_for()
    assert request("knowledge/recent") == before

    endpoint = "**/api/knowledge/library"
    page.route(endpoint, lambda r: r.fulfill(status=503, json={"detail": "目录服务异常"}), times=1)
    page.reload()
    page.get_by_text("目录服务异常", exact=False).first.wait_for()
    button(page, "重试").click()
    expect(page.locator(".kb-note-row")).to_have_count(4)
    button(page, "新建笔记").click()
    title.fill("慢加载时保护输入")
    held = []
    page.route(endpoint, lambda r: held.append(r), times=1)
    page.reload(wait_until="domcontentloaded")
    expect(title).to_have_value("慢加载时保护输入")
    title.fill("在等候中写完")
    assert len(held) == 1
    held.pop().continue_()
    page.wait_for_load_state("networkidle")
    button(page, "保存笔记").click()
    page.locator(".kb-article").wait_for()
    assert any(n["title"] == "在等候中写完" for n in request("knowledge/recent"))
    visit(page, base, "today")
    page.route(endpoint, lambda r: held.append(r), times=1)
    page.keyboard.press("Control+k")
    page.get_by_label("全局搜索关键词", exact=True).fill("跨窗口的随笔")
    page.locator("[id^=cmd-note-]").first.click()
    page.wait_for_url("**/knowledge?note=*")
    page.get_by_role("heading", name="知识库", exact=True).wait_for()
    assert len(held) == 1
    page.go_back(wait_until="domcontentloaded")
    expect(page.get_by_label("待办名称", exact=True)).to_be_visible()
    held.pop().fulfill(status=503, json={"detail": "已过期的目录"})
    frame(page)
    expect(page.get_by_text("已过期的目录")).to_have_count(0)
    print("PASS closed-window note replay and failed, delayed or obsolete library responses")
    return page


def check_transfer(page, base, request, screens):
    visit(page, base, "records")
    text = "闭窗之前留下的记录"
    page.locator(".entry-fields textarea").fill(text)
    page.route("**/api/entries", lose_response, times=1)
    button(page, "保存").click()
    page.get_by_text("测试回执丢失", exact=False).first.wait_for()
    [initial] = request("entries")
    submission = draft(page)["requestId"]
    # One malformed or private neighbor must not hide the recoverable draft.
    source = page.evaluate(r"""() => {
      const source = Object.keys(localStorage).find(k => k.endsWith(':records'))
      const other = ch => source.replace(/:[a-f0-9]{32}:records$/, ':' + ch.repeat(32) + ':records')
      const row = JSON.parse(localStorage[source])
      localStorage[other('a')] = JSON.stringify({...row, form: {...row.form, title: {bad: 'title'}}})
      localStorage[other('b')] = '{'
      localStorage[other('c')] = JSON.stringify({...row, is_private: true, form: {...row.form, title: '不应出现'}})
      return source
    }""")
    context = page.context
    page.close()
    page = context.new_page()
    visit(page, base, "records")
    page.locator(".draft-shelf summary").click()
    restore = button(page, "在此恢复")
    expect(restore).to_have_count(1)
    expect(page.locator(".draft-shelf")).not_to_contain_text("不应出现")
    # Simulate a concurrent update without waiting for a cross-window storage event.
    page.evaluate("""key => {
      const row = JSON.parse(localStorage[key])
      localStorage[key] = JSON.stringify({...row, savedAt: row.savedAt + 1})
    }""", source)
    restore.click()
    expect(page.get_by_role("alert")).to_contain_text("其他窗口已更新")
    assert draft(page) is None
    page.evaluate("""() => {
      const set = Storage.prototype.setItem
      Storage.prototype.setItem = function(key, value) {
        if (key.endsWith(':records')) throw new DOMException('Full', 'QuotaExceededError')
        set.call(this, key, value)
      }
    }""")
    restore.click()
    expect(page.get_by_role("alert")).to_contain_text("原草稿已保留")
    page.reload()
    page.locator(".draft-shelf summary").click()
    capture(page, screens, "restore-window")
    with page.expect_navigation():
        restore.click()
    expect(page.locator(".entry-fields textarea")).to_have_value(text)
    assert draft(page)["requestId"] == submission
    button(page, "保存").click()
    expect(page.locator(".save-feedback")).to_have_text("已保存。")
    assert request("entries") == [initial] and not draft(page)
    print("PASS cross-window stale draft, quota failure, original request id and single record after retry")
    return page


def check_record_recovery(page, request, screens):
    body = page.locator(".entry-fields textarea")
    picker = page.locator(".entry-form input[type=file]")
    notice = page.locator(".save-feedback")

    def click(label):
        button(page, label).click()

    def lost(text):
        body.fill(text)
        page.route("**/api/entries", lose_response, times=1)
        click("保存")
        expect(notice).to_contain_text("测试回执丢失")
        return next(r for r in request("entries") if r["content"] == text)

    first = lost("声场笔记")
    click("学习")
    body.fill("另一条剪辑练习")
    click("保存")
    click("核对版本")
    dialog = page.get_by_role("dialog")
    expect(dialog).to_contain_text("分类不同")
    expect(button(dialog, "继续编辑原记录")).to_have_count(0)
    capture(page, screens, "category-conflict")
    old = draft(page)["requestId"]
    click("转为新草稿")
    expect(body).to_have_value("另一条剪辑练习")
    assert draft(page)["requestId"] != old and len(request("entries")) == 2
    page.reload()
    expect(body).to_have_value("另一条剪辑练习")
    click("保存")
    expect(notice).to_have_text("已保存。")
    rows = request("entries")
    assert len(rows) == 3 and first in rows
    assert next(r for r in rows if r["content"] == "另一条剪辑练习")["categories"] == ["study"]

    gone = lost("已删除的课堂笔记")
    request(f"entries/{gone['id']}", method="DELETE")
    click("重试保存")
    expect(notice).to_contain_text("已删除")
    assert len(request("entries")) == 3
    click("转为新草稿")
    expect(body).to_have_value("已删除的课堂笔记")
    assert len(request("entries")) == 3
    print("PASS changed category and deleted submission can only create a new record by explicit choice")

    body.fill("原记录的附件")
    picker.set_input_files(FILE)
    endpoint = "**/api/entries/*/attachments"
    page.route(endpoint, lambda r: r.fulfill(status=503, json={"detail": "附件暂未写入"}), times=1)
    click("保存")
    button(page, "重试上传附件").wait_for()
    pending = draft(page)
    assert pending["pendingVersion"] and FILE["name"] not in str(pending)
    request(f"entries/{pending['pendingId']}", method="DELETE")
    unrelated = request("entries", {"content": "不同的记录", "categories": ["work"], "ai_allowed": False})
    assert unrelated["id"] == pending["pendingId"]
    page.reload()
    picker.set_input_files(FILE)
    with page.expect_response(endpoint) as reply:
        click("重试上传附件")
    assert reply.value.status == 409
    expect(notice).to_contain_text("附件未写入")
    assert unrelated in request("entries") and not unrelated["attachments"]
    capture(page, screens, "attachment-blocked")
    page.once("dialog", lambda dialog: dialog.dismiss())
    click("结束上传")
    expect(body).to_have_value("原记录的附件")
    assert draft(page)["pendingId"] == pending["pendingId"]
    click("转为新草稿")
    expect(body).to_have_value("原记录的附件")
    expect(page.locator(".file-name")).to_contain_text(FILE["name"])
    click("保存")
    expect(notice).to_have_text("已保存。")
    rows = request("entries")
    assert unrelated in rows and len(rows) == 5
    assert len(next(r for r in rows if r["content"] == "原记录的附件")["attachments"]) == 1
    print("PASS stale file refused after row number reuse, original text and file recovered as a separate record")


def check_confirmation(page, base, request, screens):
    def confirm(expected):
        dialog = page.get_by_role("dialog")
        with page.expect_response(lambda r: r.request.method == "DELETE") as response:
            button(dialog, "删除").click()
        assert "expected_updated_at=" in response.value.url
        assert response.value.status == expected
        expect(dialog).not_to_be_visible()

    record = request("entries", {"content": "原始清单", "categories": ["work"], "ai_allowed": False})
    visit(page, base, "records")
    body = page.locator(".entry-fields textarea")
    body.fill("暂不提交的输入")
    button(page.locator(".entry-item", has_text="原始清单"), "删除这条记录").click()
    request(f"entries/{record['id']}", {"content": "已更改的清单"}, "PUT")
    confirm(409)
    expect(page.get_by_role("alert")).to_contain_text("已有新版本，未删除")
    current = page.locator(".entry-item", has_text="已更改的清单")
    expect(current).to_have_count(1)
    expect(body).to_have_value("暂不提交的输入")
    button(current, "删除这条记录").click()
    confirm(200)
    expect(current).to_have_count(0)
    assert not request(f"entries?entry_id={record['id']}")
    body.fill("")

    folder = request("knowledge/library")["notes"][0]["folder_id"]
    note = request("knowledge/notes", {"folder_id": folder, "title": "笔记原稿", "content_md": "最初"})
    visit(page, base, "notes")

    def remove(title):
        button(page, f"「{title}」的更多操作").click()
        item(page, "删除笔记").click()

    remove("笔记原稿")
    path = f"knowledge/notes/{note['id']}"
    request(path, {"title": "已审定的稿件"}, "PUT")
    confirm(409)
    expect(page.get_by_role("alert")).to_contain_text("已有新版本，未删除")
    expect(page.locator(".kb-note-row", has_text="已审定的稿件")).to_have_count(1)
    assert request(path)["title"] == "已审定的稿件"
    capture(page, screens, "stale-delete")
    remove("已审定的稿件")
    confirm(200)
    expect(page.locator(".kb-note-row", has_text="已审定的稿件")).to_have_count(0)
    assert note["id"] not in {row["id"] for row in request("knowledge/recent")}
    print("PASS stale entry and note delete blocked, draft retained, refreshed version explicitly deleted")


def check_reused_ids(page, base, request, screens):
    # An old editor may have a valid update token for a row that no longer
    # exists. SQLite can assign the same row number to a different document.
    button(page, "新建笔记").click()
    title = page.get_by_label("笔记标题", exact=True)
    title.fill("上一份稿件")
    editor = page.locator(".vditor [contenteditable=true]:visible").first
    editor.fill("旧稿的正文")
    button(page, "保存笔记").click()
    page.locator(".kb-article").wait_for()
    button(page, "编辑笔记").click()
    editor.wait_for()
    title.fill("旧窗口编辑的草稿")
    saved = request("knowledge/library")["notes"][0]
    assert saved["title"] == "上一份稿件"
    path = f"knowledge/notes/{saved['id']}"
    request(path, method="DELETE")
    replacement = request("knowledge/notes", {"title": "另一篇文章", "folder_id": saved["folder_id"]})
    assert replacement["id"] == saved["id"]
    page.reload()
    expect(title).to_have_value("旧窗口编辑的草稿")
    editor.wait_for()
    button(page, "保存笔记").click()
    expect(page.get_by_role("alert")).to_contain_text("原笔记已删除")
    expect(button(page, "核对版本")).to_have_count(0)
    capture(page, screens, "reused-note")
    button(page, "另存为新笔记").click()
    expect(page.locator(".kb-article")).to_contain_text("旧稿的正文")
    assert request(path)["title"] == "另一篇文章"
    assert request("knowledge/library")["notes"][0]["title"] == "旧窗口编辑的草稿"

    # Delete *after* the server returned the ID but before the compare dialog
    # loads it. The replacement even has the same category as the old record.
    visit(page, base, "records")
    body = page.locator(".entry-fields textarea")
    body.fill("等待核对的记录")
    page.route("**/api/entries", lose_response, times=1)
    button(page, "保存").click()
    expect(page.locator(".save-feedback")).to_contain_text("测试回执丢失")
    record = next(r for r in request("entries") if r["content"] == "等待核对的记录")
    body.fill("保留的输入")
    button(page, "保存").click()
    button(page, "核对版本").wait_for()
    request(f"entries/{record['id']}", method="DELETE")
    replacement = request("entries", {"content": "无关记录", "categories": ["work"], "ai_allowed": False})
    assert replacement["id"] == record["id"]
    button(page, "核对版本").click()
    dialog = page.get_by_role("dialog")
    expect(dialog).to_contain_text("原记录已删除")
    expect(dialog).not_to_contain_text("无关记录")
    expect(button(dialog, "继续编辑原记录")).to_have_count(0)
    button(dialog, "转为新草稿").click()
    expect(body).to_have_value("保留的输入")
    button(page, "保存").click()
    expect(page.locator(".save-feedback")).to_have_text("已保存。")
    rows = request("entries")
    assert replacement in rows and len([r for r in rows if r["content"] == "保留的输入"]) == 1
    print("PASS replacement note after reload and replacement entry during compare cannot be overwritten")


def check_search(page, base, request, screens):
    for i in range(15):
        request("entries", {"title": f"第 {i + 1} 期录音 · 周末计划", "content": "拍摄试验", "categories": ["work"]})
        request("goals", {"title": f"录音目标 {i + 1}"})
    visit(page, base, "today")
    trigger = button(page, "全局搜索")
    dialog = page.get_by_role("dialog", name="命令面板")
    field = page.get_by_label("全局搜索关键词", exact=True)
    scope = dialog.get_by_role("group", name="搜索范围")
    options = dialog.get_by_role("option")
    endpoint = "**/api/search/quick"
    trigger.focus()
    page.keyboard.press("Control+k")
    expect(field).to_be_focused()
    field.press("Shift+Tab")
    expect(button(dialog, "关闭")).to_be_focused()
    page.keyboard.press("Tab")
    expect(field).to_be_focused()
    expect(page.locator("[id^=cmd-goal-]")).to_have_count(5)

    # Composition is not a search or an implicit choice, even for Enter.
    queries = []

    def observe(req):
        if req.url.endswith("/api/search/quick"):
            queries.append(req.post_data_json)

    page.on("request", observe)
    field.dispatch_event("compositionstart", {})
    field.fill("录音")
    field.press("Enter")
    expect(dialog).to_be_visible()
    frame(page)
    assert not queries, queries
    field.dispatch_event("compositionend", {"data": "录音"})
    expect(page.locator("[id^=cmd-entry-]")).to_have_count(5)
    assert len(queries) == 1 and queries[0]["scope"] == "all"
    capture(page, screens, "search-groups")
    button(scope, "记录").click()
    expect(options).to_have_count(12)
    original = options.all_text_contents()
    assert len(set(original)) == 12 and all(item.startswith("记录 · ") for item in original)
    assert queries[-1]["scope"] == "entries"
    page.route(endpoint, lambda r: r.fulfill(status=503, json={"detail": "模拟故障"}), times=1)
    field.press("PageDown")
    expect(dialog.get_by_role("alert")).to_contain_text("暂不可用")
    field.press("Enter")
    expect(dialog).to_be_visible()
    expect(dialog.locator("#cmd-add-todo")).to_have_count(0)
    button(dialog, "重试").click()
    expect(options).to_have_count(4)
    assert not set(original).intersection(options.all_text_contents())
    expect(button(dialog, "下一页")).to_be_disabled()
    capture(page, screens, "search-page-two")
    field.press("PageUp")
    expect(options).to_have_count(12)
    assert options.all_text_contents() == original
    button(dialog, "下一页").click()
    expect(options).to_have_count(4)
    field.press("ArrowDown")
    selected = options.nth(1)
    expect(selected).to_have_attribute("aria-selected", "true")
    selected_id = selected.get_attribute("id").removeprefix("cmd-entry-")
    field.press("Enter")
    page.wait_for_url("**/records?entry=" + selected_id)
    print("PASS search focus trap, IME, limited preview, failed page retry, keyboard pagination and deep link")

    page.keyboard.press("Control+k")
    expect(field).to_be_focused()
    dialog.locator(".cmd-empty").wait_for(state="hidden")
    paused = []

    def hold(route):
        paused.append(route)

    page.route(endpoint, hold, times=1)
    with page.expect_request(endpoint):
        field.fill("第一次下笔")
    field.press("Enter")
    expect(dialog).to_be_visible()
    field.fill("录音目标")
    expect(page.locator("[id^=cmd-goal-]")).to_have_count(5)
    assert len(paused) == 1
    paused[0].fulfill(status=503, json={"detail": "过期响应"})
    frame(page)
    expect(dialog.get_by_role("alert")).to_have_count(0)
    expect(page.locator("[id^=cmd-goal-]")).to_have_count(5)
    button(scope, "目标").click()
    expect(options).to_have_count(12)
    button(dialog, "下一页").click()
    expect(options).to_have_count(3)
    button(dialog, "清空搜索").click()
    expect(field).to_have_value("")
    expect(options).to_have_count(12)
    expect(button(dialog, "上一页")).to_be_disabled()
    button(scope, "记录").click()
    expect(dialog).to_contain_text("输入关键词搜索公开记录")
    field.fill("很" * 121)
    expect(dialog).to_contain_text("120 字以内")
    field.fill("没有这段内容")
    expect(dialog).to_contain_text("没有匹配的记录")
    expect(options).to_have_count(0)
    field.press("Escape")
    expect(dialog).to_have_count(0)
    page.remove_listener("request", observe)
    print("PASS stale responses ignored, scoped goals, cleared cursor, input limits and empty records")


def check_keyboard(page, base, screens):
    # Chrome headless cannot raise a phone keyboard. Supply the same viewport
    # changes that the dialog listens for, without changing the layout viewport.
    def show(height=None, top=0):
        page.evaluate("""([height,top]) => {
            const v = window.visualViewport
            for (const k of ['height','offsetTop']) delete v[k]
            if (height !== null) Object.defineProperties(v, {
                height: {value: height, configurable: true},
                offsetTop: {value: top, configurable: true}
            })
            v.dispatchEvent(new Event('resize'))
            v.dispatchEvent(new Event('scroll'))
        }""", [height, top])
        frame(page)
        frame(page)

    def visible(selector):
        overflow = page.locator(selector).evaluate_all("""elements => elements.map(e => {
          const v = visualViewport, b = e.getBoundingClientRect()
          return Math.max(b.bottom - v.offsetTop - v.height, v.offsetTop - b.top,
                          b.right - v.width, -b.left, e.scrollWidth - e.clientWidth)
        })""")
        assert overflow and max(overflow) <= 1, (selector, overflow)

    visit(page, base, "today")
    trigger = button(page, "全局搜索")
    trigger.focus()
    page.keyboard.press("Control+k")
    field = page.get_by_label("全局搜索关键词", exact=True)
    field.fill("录音")
    dialog = page.get_by_role("dialog")
    button(dialog.get_by_role("group", name="搜索范围"), "记录").click()
    expect(dialog.get_by_role("option")).to_have_count(12)
    show(352, 10)
    visible(".cmd-panel,.cmd-foot,.cmd-list")
    capture(page, screens, "search-with-keyboard")
    for size in (16, 20, 24, 32):
        page.evaluate("s => document.documentElement.style.fontSize = s + 'px'", size)
        resize(page, 320, 740)
        show(300, 40)
        visible(".cmd-panel,.cmd-input,.cmd-foot,.cmd-scopes,.cmd-scopes button")
        assert page.locator(".cmd-list").bounding_box()["height"] >= 90
    capture(page, screens, "large-search")
    page.evaluate("document.documentElement.style.fontSize = ''")
    resize(page)
    show()
    field.press("Escape")
    expect(trigger).to_be_focused()

    page.keyboard.press("Control+k")
    field.fill("下周梳理街区采访")
    page.locator("#cmd-add-todo").wait_for()
    field.press("Enter")
    submit = button(dialog, "确认添加")
    submit.wait_for()
    name = dialog.get_by_label("待办名称", exact=True)
    expect(name).to_be_focused()
    show(345, 12)
    visible(".modal-card,.prompt-fields,.modal-actions")
    capture(page, screens, "todo-with-keyboard")
    minutes = dialog.get_by_label("预计分钟数", exact=True)
    minutes.focus()
    minutes.fill("35")
    show(320, 26)
    visible(".modal-card,.prompt-fields,.modal-actions")
    inputs = minutes.bounding_box()
    actions = submit.bounding_box()
    assert inputs["y"] + inputs["height"] <= actions["y"], (inputs, actions)
    show()
    expect(minutes).to_have_value("35")
    visible(".modal-card,.modal-actions")
    button(dialog, "取消").click()
    expect(field).to_be_focused()
    field.press("Escape")
    expect(trigger).to_be_focused()
    print("PASS simulated keyboard viewport, 100–200% text, field visibility and focus restoration")


def check_text_sizes(page, base, screens):
    total = 0
    for view in VIEWS:
        visit(page, base, view)
        for size in (16, 24, 32):
            page.evaluate("n => document.documentElement.style.fontSize = n + 'px'", size)
            for width in (320, 390, 621, 901, 1366):
                resize(page, width, 844)
                # A mobile browser can expand innerWidth to a broken layout.
                # Compare to the requested viewport and inspect individual cards.
                problems = page.evaluate("""expected => {
                  const doc = document.documentElement
                  const issues = doc.scrollWidth > expected + 1 ? ['document'] : []
                  for (const el of document.querySelectorAll(
                    '.kb-note-open,.kb-note-copy,.growth-card,.goal-sub,.kcard,.sidebar-top,' +
                    '.goal-head,.column-jumps,.settings-nav button,.period-select,.cmd-foot'
                  )) {
                    if (el.clientWidth && el.scrollWidth > el.clientWidth + 2) issues.push(el.className)
                  }
                  return issues
                }""", width)
                assert not problems, (view, size, width, problems)
                if view == "notes" and size == 24 and width == 320:
                    capture(page, screens, "large-notes")
                total += 1
        page.evaluate("document.documentElement.style.fontSize = ''")
        resize(page)
    print("PASS", total, "page, width and text size combinations with no document or control overflow")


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
    page = context.new_page()
    headers = register(page, base, "browser-continuity")

    def request(path, data=None, method=None):
        response = context.request.fetch(base + "/api/" + path, method=method or ("POST" if data else "GET"),
                                         data=data, headers=headers)
        assert response.ok, (path, response.status)
        return response.json()

    check_onboarding(page, screens)
    check_notes(page, base, request, screens)
    page = check_library(page, base, request)
    page = check_transfer(page, base, request, screens)
    check_record_recovery(page, request, screens)
    check_confirmation(page, base, request, screens)
    check_reused_ids(page, base, request, screens)
    seed(page, base, headers)
    check_search(page, base, request, screens)
    check_keyboard(page, base, screens)
    check_text_sizes(page, base, screens)
    context.close()
    assert not errors and not external, (errors, external)
    print("PASS no external browser request or page error, Chrome", browser.version)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--screens", type=Path, help="Optional synthetic screenshots")
    options = parser.parse_args()
    if options.screens:
        options.screens.mkdir(parents=True, exist_ok=True)
    with browser_scratch(prefix="lifeos-continuity-") as temp, isolated_server(Path(temp).resolve()) as url:
        with sync_playwright() as playwright, playwright.chromium.launch(channel="chrome") as chrome:
            run(chrome, url, options.screens)
