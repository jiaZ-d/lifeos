"""Scrolling should stay continuous and offer a keyboard path and recovery."""
from pathlib import Path
import re

from playwright.sync_api import expect, sync_playwright

from browser_e2e import browser_scratch, isolated_server
from browser_performance import seed


def exercise(browser, url, root):
    page = browser.new_page(viewport={"width": 1280, "height": 820}, locale="zh-CN", service_workers="block")
    page.set_default_timeout(10000)
    errors, requests = [], []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("request", lambda request: requests.append(request.url.removeprefix(url)))

    def button(name):
        return page.get_by_role("button", name=name, exact=True)

    def position(element):
        return element.evaluate("el => el.getBoundingClientRect().top")

    def approach(element):
        # Scroll to within 140px of the next page without moving focus or clicking.
        change = element.evaluate("el => el.getBoundingClientRect().top - innerHeight - 140")
        page.mouse.move(260, 300)
        page.mouse.wheel(0, change)

    page.goto(url)
    button("注册新用户").click()
    page.locator("[autocomplete=username]").fill("paint-test")
    page.locator("[type=password]").fill("Reader-1234567")
    button("注册并登录").click()
    page.get_by_label("待办名称", exact=True).wait_for()
    page.wait_for_load_state("networkidle")
    seed(root, 240)

    page.goto(url + "/records")
    page.get_by_label("搜索关键词").fill("里程碑")
    button("搜索").click()
    records = page.locator(".entry-item")
    expect(records).to_have_count(30)
    page.route("**/api/entries/search", lambda r: r.fulfill(status=503, json={"detail": "暂时无法继续读取"}), times=1)
    approach(button("加载更多公开记录"))
    expect(page.get_by_role("alert")).to_contain_text("暂时无法继续读取")
    page.wait_for_load_state("networkidle")
    expect(records).to_have_count(30)
    assert requests.count("/api/entries/search") == 2
    button("重试").press("Enter")
    expect(records).to_have_count(60)
    approach(button("加载更多公开记录"))
    expect(records).to_have_count(90)
    expect(records.last).to_contain_text("工作复盘 00089")
    assert requests.count("/api/entries/search") == 4
    button("返回列表").click()
    expect(records).to_have_count(50)
    print("PASS records scroll, no retry loop, keyboard retry, no missing row or duplicate request")

    page.goto(url + "/timeline")
    button("年").click()
    rows = page.locator(".tl-item")
    expect(rows).to_have_count(50)
    requests.clear()
    page.get_by_role("button", name="跳到年报").click()
    report = page.get_by_role("region", name="年报", exact=True)
    expect(report).to_be_in_viewport()
    page.wait_for_load_state("networkidle")
    assert not any("after_id=" in item for item in requests), requests
    page.get_by_role("button", name="回到本期概览").click()
    expect(page.get_by_role("region", name="本期概览")).to_be_in_viewport()
    approach(page.get_by_role("button", name="加载更多记录"))
    expect(rows).to_have_count(100)
    assert sum("after_id=" in item for item in requests) == 1
    page.get_by_role("button", name="跳到年报").click()
    expect(report).to_be_in_viewport()
    page.get_by_role("button", name="回到本期概览").click()
    button("上一期").click()
    expect(rows).to_have_count(0)
    button("下一期").click()
    expect(rows).to_have_count(50)
    print("PASS report and overview shortcuts, scrolling a full year, switching periods resets the cursor")

    page.goto(url + "/records")
    expect(records).to_have_count(50)
    more_records = button("加载更多工作记录")
    waiting = []
    page.route("**/api/entries?*before_id=*", lambda r: waiting.append(r), times=1)
    with page.expect_request("**/api/entries?*before_id=*"):
        approach(more_records)
    expect(button("正在加载…")).to_be_disabled()
    category = page.get_by_role("group", name="记录分类")
    category.get_by_role("button", name="学习").click()
    expect(page.get_by_text("还没有学习记录，从上面写下第一条。")).to_be_visible()
    waiting[0].fulfill(json=[{"id": 9999, "title": "晚到的记录", "categories": ["work"]}])
    page.wait_for_load_state("networkidle")
    expect(records).to_have_count(0)
    category.get_by_role("button", name="工作").click()
    expect(records).to_have_count(50)
    approach(more_records)
    expect(records).to_have_count(100)
    titles = records.locator(".head b")
    removed = titles.nth(53).inner_text()
    records.nth(53).get_by_role("button", name="删除这条记录").click()
    page.get_by_role("dialog").get_by_role("button", name="删除", exact=True).click()
    expect(records).to_have_count(99)
    for count in (149, 199, 239):
        approach(more_records)
        expect(records).to_have_count(count)
    expect(more_records).to_have_count(0)
    assert sorted(titles.all_inner_texts()) == [
        f"工作复盘 {n:05d}" for n in range(240) if f"工作复盘 {n:05d}" != removed]
    print("PASS late category response ignored, deletion keeps place, all remaining rows reachable exactly once")

    page.goto(url + "/knowledge")
    notes = page.locator(".kb-note-open")
    expect(notes).to_have_count(5)
    page.get_by_role("button", name="全部笔记").click()
    expect(notes).to_have_count(50)
    approach(page.get_by_role("button", name="加载更多笔记"))
    expect(notes).to_have_count(100)
    target = notes.nth(68)
    target.evaluate("el => el.scrollIntoView({block: 'center'})")
    y = position(target)
    title = target.locator("strong").inner_text()
    target.click()
    expect(page.locator(".kb-document-heading h2")).to_have_text(title)
    listing = page.get_by_role("tab", name="笔记列表", exact=True)
    listing.click()
    expect(notes).to_have_count(100)
    expect(target).to_be_focused()
    assert abs(position(target) - y) <= 2, (position(target), y)
    print("PASS opening a note on the second page restores the same row, keyboard focus and viewport")

    page.set_viewport_size({"width": 360, "height": 780})
    search = page.get_by_label("搜索笔记", exact=True)
    search.fill("00023")
    expect(notes).to_have_count(1)
    notes.first.press("Enter")
    expect(page.locator(".kb-document-heading h2")).to_have_text("笔记 00023")
    expect(page.locator(".kb-article")).to_contain_text("归档内容")
    listing.click()
    expect(search).to_have_value("00023")
    expect(notes).to_have_count(1)
    expect(notes.first).to_be_in_viewport()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+1")
    button("清空").click()
    expect(notes).to_have_count(100)
    assert not errors, errors
    print("PASS mobile search, keyboard open, return to query and recover the original list")
    page.set_viewport_size({"width": 1280, "height": 820})
    requests.clear()
    search.fill("归档内容")
    expect(notes).to_have_count(40)
    matches = button("加载更多匹配笔记")
    approach(matches)
    expect(notes).to_have_count(80)
    target = notes.nth(64)
    target.evaluate("el => el.scrollIntoView({block: 'center'})")
    y = position(target)
    target.click()
    expect(page.locator(".kb-article p")).to_contain_text("归档内容")
    listing.click()
    expect(search).to_have_value("归档内容")
    expect(notes).to_have_count(80)
    expect(target).to_be_focused()
    assert abs(position(target) - y) <= 2, (position(target), y)
    page.wait_for_load_state("networkidle")
    assert requests.count("/api/knowledge/search") == 2, requests
    assert not any(path.startswith("/api/knowledge/search?") for path in requests), requests
    for count in (120, 160, 200, 240):
        approach(matches)
        expect(notes).to_have_count(count)
    expect(matches).to_have_count(0)
    assert notes.locator("strong").all_inner_texts() == [f"笔记 {i:05d}" for i in reversed(range(240))]
    button("清空").click()
    expect(notes).to_have_count(100)
    print("PASS ranked search reaches every result, no duplicate request on return, keeps listing intact")

    requests.clear()
    scripts = []
    page.route("**/vditor/dist/js/lute/lute.min.js", lambda r: scripts.append(r), times=1)
    notes.first.click()
    expect(page.locator(".kb-article p")).to_contain_text("归档内容")
    assert not any(path.startswith("/vditor/") for path in requests)
    with page.expect_request("**/vditor/dist/js/lute/lute.min.js"):
        button("编辑笔记").click()
    title = page.get_by_label("笔记标题")
    title.fill("排版尚未完成时输入标题")
    expect(page.get_by_text("正在打开编辑器…")).to_be_visible()
    scripts[0].continue_()
    editor = page.locator(".vditor [contenteditable=true]:visible").first
    expect(editor).to_contain_text("归档内容")
    expect(title).to_have_value("排版尚未完成时输入标题")
    editor.click()
    page.keyboard.press("End")
    page.keyboard.insert_text(" 继续编辑")
    button("保存笔记").click()
    expect(page.locator(".kb-article")).to_contain_text("继续编辑")
    expect(page.locator(".kb-document-heading h2")).to_have_text("排版尚未完成时输入标题")
    # Re-entry and split view destroy the previous editor. Vditor must
    # neither issue a synchronous second load nor duplicate its SVG symbols.
    button("编辑笔记").click()
    for mode in (None, "分屏", "编辑"):
        if mode:
            page.get_by_role("group", name="编辑模式").get_by_role("button", name=mode, exact=True).click()
        if mode == "分屏":
            expect(page.locator("textarea.vditor-sv:visible")).to_have_value(re.compile("继续编辑"))
        else:
            expect(editor).to_contain_text("继续编辑")
        expect(page.locator("symbol#vditor-icon-bold")).to_have_count(1)
        page.wait_for_function("""() => Array.from(document.querySelectorAll('.vditor-toolbar use')).some(icon =>
          icon.href.baseVal === '#vditor-icon-bold' && icon.getBBox().width > 0 && icon.getBBox().height > 0)""")
    button("放弃修改").click()
    expect(page.locator(".kb-article")).to_contain_text("继续编辑")
    for script in ("lute/lute.min.js", "icons/ant.js", "i18n/zh_CN.js"):
        assert requests.count("/vditor/dist/js/" + script) == 1, requests
    assert not errors, errors
    print("PASS delayed editor keeps edits, split view and reopening use a single script and visible icon sprite")

    page.route("**/vditor/dist/js/lute/lute.min.js", lambda r: r.abort(), times=1)
    page.goto(url + "/knowledge")
    notes.first.click()
    expect(page.locator(".kb-article")).to_contain_text("继续编辑")
    button("编辑笔记").click()
    plain = page.get_by_label("笔记正文")
    expect(plain).to_have_value(re.compile("继续编辑"))
    plain.fill("脚本丢失时也能写作")
    button("保存笔记").click()
    expect(page.locator(".kb-article")).to_contain_text("脚本丢失时也能写作")
    assert not errors, errors
    button("编辑笔记").click()
    expect(editor).to_contain_text("脚本丢失时也能写作")
    expect(page.locator("symbol#vditor-icon-bold")).to_have_count(1)
    button("放弃修改").click()
    expect(page.locator(".kb-article")).to_contain_text("脚本丢失时也能写作")
    assert requests.count("/vditor/dist/js/lute/lute.min.js") == 3, requests
    assert requests.count("/vditor/dist/js/icons/ant.js") == 2, requests
    assert not errors, errors
    print("PASS missing typesetter falls back to Markdown, saves, and reopens in the full editor without reload")

    # The typesetter may fail before React has even received the component.
    # A single click must still make exactly one attempt and preserve fields
    # typed while the editor module is in flight.
    pending_editor = []
    engine = "/vditor/dist/js/lute/lute.min.js"
    before = requests.count(engine)
    module = "**/assets/KnowledgeEditor-*.js"
    # Keep the interception active while the one-shot script failure expires.
    # Removing the final route would release the outstanding module request.
    page.route(module, lambda route: pending_editor.append(route))
    page.route("**" + engine, lambda route: route.abort(), times=1)
    page.goto(url + "/knowledge")
    notes.first.click()
    expect(page.locator(".kb-article")).to_contain_text("脚本丢失时也能写作")
    with page.expect_event("requestfailed", predicate=lambda req: req.url.endswith(engine)):
        button("编辑笔记").click()
    title.fill("编辑组件仍在加载")
    expect(page.locator(f'script[src="{engine}"]')).to_have_count(0)
    assert len(pending_editor) == 1
    pending_editor[0].continue_()
    page.unroute(module)
    expect(plain).to_have_value(re.compile("脚本丢失时也能写作"))
    expect(title).to_have_value("编辑组件仍在加载")
    assert requests.count(engine) == before + 1, requests
    button("保存笔记").click()
    expect(page.locator(".kb-document-heading h2")).to_have_text("编辑组件仍在加载")
    button("编辑笔记").click()
    expect(editor).to_contain_text("脚本丢失时也能写作")
    assert requests.count(engine) == before + 2 and not errors, (requests, errors)
    button("放弃修改").click()
    expect(page.locator(".kb-article")).to_contain_text("脚本丢失时也能写作")
    print("PASS early typesetter failure before editor mount, one request per edit, input retained and retry works")

    # An unresolved or failed initial GET must not present editable fake defaults.
    pending = []
    page.route("**/api/llm/config", lambda route: pending.append(route), times=1)
    with page.expect_request("**/api/llm/config"):
        page.goto(url + "/settings#ai", wait_until="domcontentloaded")
    expect(page.get_by_text("正在加载设置…")).to_be_visible()
    expect(button("保存配置")).to_have_count(0)
    pending[0].fulfill(status=503, json={"detail": "本机配置暂不可用"})
    expect(page.get_by_role("alert")).to_contain_text("本机配置暂不可用")
    expect(button("保存配置")).to_have_count(0)
    page.route("**/api/llm/config", lambda r: r.fulfill(json={
        "base_url": "http://127.0.0.1:1234", "model": "my-local-model",
        "preset_models": ["example"], "thinking": "default", "has_api_key": False,
    }))
    button("重新加载设置").click()
    model = page.get_by_placeholder("如 glm-5.3-flash")
    expect(model).to_have_value("my-local-model")
    model.fill("unsaved-local-model")
    button("改用列表选择").click()
    choice = page.locator("#ai select").first
    expect(choice).to_have_value("unsaved-local-model")
    assert "/api/llm/models" not in requests
    page.route("**/api/llm/models", lambda r: r.fulfill(json={"models": ["example"], "source": "provider"}))
    button("刷新模型").click()
    expect(page.get_by_text("已从服务商获取 1 个模型")).to_be_visible()
    expect(choice).to_have_value("unsaved-local-model")
    page.route("**/api/entries/privacy", lambda r: r.fulfill(status=503, json={"detail": "暂时无法读取分类"}), times=1)
    button("分类隐私").click()
    expect(page.get_by_role("alert")).to_contain_text("暂时无法读取分类")
    expect(page.locator("#privacy input")).to_have_count(0)
    button("重新加载设置").click()
    expect(page.locator("#privacy input").first).to_be_attached()
    button("AI 配置").click()
    expect(choice).to_have_value("unsaved-local-model")
    assert requests.count("/api/llm/config") == 2
    assert not errors, errors
    print("PASS settings wait for real values, recover from errors and keep custom unsaved models")
    page.context.close()


if __name__ == "__main__":
    with browser_scratch(prefix="lifeos-reading-") as tmp:
        root = Path(tmp).resolve()
        with isolated_server(root) as url, sync_playwright() as pw:
            with pw.chromium.launch(channel="chrome") as browser:
                exercise(browser, url, root)
