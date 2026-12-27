"""Diagnostic only. Measure retained heap while repeatedly editing one local note.

Run separately from latency or CPU tests. Only this diagnostic asks the
disposable Chrome session to collect garbage, never the application.
"""
import argparse
import json
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from browser_e2e import browser_scratch, isolated_server
from browser_performance import seed


def run(browser, base, root, count):
    page = browser.new_page(viewport={"width": 1280, "height": 820}, service_workers="block", locale="zh-CN")
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    session = page.context.new_cdp_session(page)

    def button(name):
        return page.get_by_role("button", name=name, exact=True)

    def snapshot(completed):
        # Compare the same screen after React and the editor have released it.
        page.evaluate("""() => new Promise(resolve =>
            requestAnimationFrame(() => requestAnimationFrame(() => resolve(true))))""")
        icons = page.locator("symbol#vditor-icon-bold").count()
        before = session.send("Runtime.getHeapUsage")["usedSize"]
        session.send("HeapProfiler.collectGarbage")
        retained = session.send("Runtime.getHeapUsage")
        counters = session.send("Memory.getDOMCounters")
        return {"edits": completed, "bold_symbols": icons, "before_gc_bytes": before,
                "after_gc_bytes": retained["usedSize"], "dom_nodes": counters["nodes"],
                "documents": counters["documents"], "js_listeners": counters["jsEventListeners"]}

    page.goto(base)
    button("注册新用户").click()
    page.locator("[autocomplete=username]").fill("paint-test")
    page.locator("[type=password]").fill("LifeOS-test123")
    button("注册并登录").click()
    page.get_by_label("待办名称", exact=True).wait_for()
    seed(root, 100)
    page.get_by_role("link", name="知识库", exact=True).click()
    expect(page.locator(".kb-note-row")).to_have_count(5)
    page.locator(".kb-note-open").first.click()
    article = page.locator(".kb-article p")
    expect(article).to_have_text("归档内容")
    readings = [snapshot(0)]
    for i in range(1, count + 1):
        button("编辑笔记").click()
        expect(page.locator(".vditor [contenteditable=true]:visible").first).to_contain_text("归档内容")
        button("放弃修改").click()
        expect(article).to_have_text("归档内容")
        if i in {1, 5, 10, 20, count}:
            expect(page.locator(".vditor")).to_have_count(0)
            readings.append(snapshot(i))
    # Measure again after pending editor timers can expire. This is a
    # controlled idle interval in a retention test, never a readiness check.
    page.wait_for_timeout(5000)
    settled = snapshot(count)
    assert not errors, errors
    session.detach()
    page.context.close()
    return {"browser": browser.version, "rows": 100, "edits": count, "snapshots": readings,
            "idle_seconds": 5, "settled": settled}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--edits", type=int, default=30)
    options = parser.parse_args()
    if not 2 <= options.edits <= 100:
        parser.error("Use 2..100 edits")
    with browser_scratch(prefix="lifeos-memory-") as tmp:
        root = Path(tmp).resolve()
        with isolated_server(root) as url, sync_playwright() as pw:
            with pw.chromium.launch(channel="chrome") as chrome:
                print(json.dumps(run(chrome, url, root, options.edits), indent=2))
