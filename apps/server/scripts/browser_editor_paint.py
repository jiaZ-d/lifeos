"""Observe Chrome Element Timing for the actual text inside the editor."""
import argparse
import json
import statistics
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from browser_e2e import browser_scratch, isolated_server
from browser_performance import paint, seed


# Mark only the visible text node after Vditor has inserted it. Element Timing
# timestamps come from Chrome, independent of the two-frame approximation.
WATCH = """() => {
  if (!PerformanceObserver.supportedEntryTypes.includes('element')) throw Error('Element Timing required')
  window.editorTimes = {}
  document.addEventListener('click', () => {
    const start = performance.now()
    const id = 'text-' + Date.now()
    const info = window.editorTimes
    const paint = new PerformanceObserver(list => {
      for (const entry of list.getEntries()) {
        if (entry.identifier === id && entry.renderTime > start && entry.intersectionRect.width > 0 && entry.intersectionRect.height > 0) {
          info.render_ms = entry.renderTime - start
          info.element = entry.element?.tagName
          paint.disconnect()
          break
        }
      }
    })
    paint.observe({type: 'element'})
    const inserted = new MutationObserver(() => {
      for (const root of document.querySelectorAll('.vditor [contenteditable=true]')) {
        if (!root.textContent.includes('归档内容') || !root.getBoundingClientRect().height) continue
        const node = document.createTreeWalker(root, NodeFilter.SHOW_TEXT)
        while (node.nextNode()) {
          if (node.currentNode.nodeValue.includes('归档内容')) {
            info.ready_ms = performance.now() - start
            inserted.disconnect()
            node.currentNode.parentElement.setAttribute('elementtiming', id)
            requestAnimationFrame(() => requestAnimationFrame(() => {
              info.frames_ms = performance.now() - start
            }))
            return
          }
        }
      }
    })
    inserted.observe(document.body, {childList:true, characterData:true, subtree:true})
  }, {once:true, capture:true})
}"""


def run(browser, base, root, args):
    errors = []

    def new_page(**options):
        tab = browser.new_page(viewport={"width": 1280, "height": 820}, service_workers="block",
                               locale="zh-CN", **options)
        tab.on("pageerror", lambda error: errors.append(str(error)))
        return tab

    page = new_page()

    def button(name):
        return page.get_by_role("button", name=name, exact=True)

    page.goto(base)
    button("注册新用户").click()
    page.locator("[autocomplete=username]").fill("paint-test")
    page.locator("[type=password]").fill("LifeOS-test123")
    button("注册并登录").click()
    page.get_by_label("待办名称", exact=True).wait_for()
    seed(root, args.rows)
    results = {"open": [], "reopen": []}
    navigation = []
    if args.fresh:
        state = page.context.storage_state()
    for _ in range(args.repeats):
        if args.fresh:
            # Keep just the synthetic login. Each context has its own HTTP cache.
            page.context.close()
            page = new_page(storage_state=state)
        page.goto(base)
        page.get_by_label("待办名称", exact=True).wait_for()
        library = page.get_by_role("link", name="知识库", exact=True)
        article = page.locator(".kb-note-open").first
        if args.fresh or args.all_notes:
            # Match the list size and pre-navigation wait used in the normal workflow.
            if args.all_notes:
                page.wait_for_load_state("networkidle")
            nav = {"library": paint(page, "click", library.click, "library")}
            expect(page.locator(".kb-note-row")).to_have_count(5)
            if args.all_notes:
                # The button label also includes the library count.
                all_notes = page.get_by_role("button", name="全部笔记")
                nav["notes"] = paint(page, "click", all_notes.click, "notes")
                expect(page.locator(".kb-note-row")).to_have_count(50)
            nav["article"] = paint(page, "click", article.click, "article")
            navigation.append(nav)
        else:
            library.click()
            expect(page.locator(".kb-note-row")).to_have_count(5)
            article.click()
        for key in results:
            expect(page.locator(".kb-article p")).to_have_text("归档内容")
            page.evaluate(WATCH)
            button("编辑笔记").click()
            page.wait_for_function("editorTimes.render_ms && editorTimes.frames_ms", timeout=15000)
            results[key].append(page.evaluate("editorTimes"))
            button("放弃修改").click()
    assert not errors, errors
    page.context.close()
    return {"browser": browser.version, "rows": args.rows, "repeats": args.repeats,
            "fresh": args.fresh, "all_notes": args.all_notes, "navigation": navigation,
            "samples": results, "median_ms": {
                key: statistics.median(row["render_ms"] for row in rows) for key, rows in results.items()}}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, default=100)
    parser.add_argument("--repeats", type=int, default=12)
    parser.add_argument("--fresh", action="store_true", help="New HTTP cache for each visit, also time library and article")
    parser.add_argument("--all-notes", action="store_true", help="Open via all 50 rows instead of the five recent notes")
    options = parser.parse_args()
    if not 100 <= options.rows <= 10000 or not 1 <= options.repeats <= 30:
        parser.error("Use 100..10000 rows and 1..30 repetitions")
    with browser_scratch(prefix="lifeos-text-") as tmp:
        root = Path(tmp).resolve()
        with isolated_server(root) as base, sync_playwright() as pw:
            chrome_flags = ["--enable-precise-memory-info"] if options.all_notes else []
            with pw.chromium.launch(channel="chrome", args=chrome_flags) as chrome:
                print(json.dumps(run(chrome, base, root, options), indent=2))
