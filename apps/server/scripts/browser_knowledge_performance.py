"""Time knowledge workflows from DOM input through two frames in disposable Chrome contexts."""
import argparse
import json
from pathlib import Path
import statistics

from playwright.sync_api import expect, sync_playwright

from browser_e2e import browser_scratch, isolated_server
from browser_ui import button, frame, link, register
from knowledge_performance import populate


def sample(page, event, trigger, step, endpoint=None):
    # Capture in the renderer so Playwright's auto-waits are outside the measurement.
    page.evaluate("""([event, step, endpoint]) => {
      window.stepResult = null
      performance.clearResourceTimings()
      document.addEventListener(event, () => {
        const start = performance.now()
        const offsets = [0]
        const markInput = () => offsets.push(Math.round((performance.now() - start) * 10) / 10)
        if (step === 'breakdown') document.addEventListener('input', markInput, true)
        let firstTitle, firstPaint, initialCount
        const observer = new MutationObserver(() => {
          const count = document.querySelectorAll('.kb-note-row').length
          if (step === 'folder' && !firstTitle && count > 0 &&
              document.querySelector('.kb-list-heading h2')?.textContent === '访谈 00' &&
              document.querySelector('.kb-note-open')?.textContent.includes('访谈 00')) {
            firstTitle = performance.now() - start
            initialCount = count
            requestAnimationFrame(() => requestAnimationFrame(() => {
              firstPaint = performance.now() - start
            }))
          }
          const visible = step === 'stage' ? !!document.querySelector('.inbox-item button')
            : step === 'open' ? !!document.querySelector('[role=dialog] option[value=note]')
            : step === 'pick' ? [...document.querySelectorAll('[role=dialog] select')]
                .some(el => !el.disabled && el.options.length === 9)
            : step === 'library' ? count === 5
            : step === 'folder' ? count === 50
            : step === 'titles' ? [...document.querySelectorAll('.kb-main button, .kb-workspace button')]
                .some(el => el.textContent.trim() === '同时搜索正文')
            : count === 40 && document.querySelector('.kb-snippet')?.textContent.includes('访谈正文')
          if (!visible) return
          observer.disconnect()
          const ready = performance.now() - start
          requestAnimationFrame(() => requestAnimationFrame(() => {
            const ms = performance.now() - start
            const resources = performance.getEntriesByType('resource')
            const calls = resources.filter(r => new URL(r.name).pathname === endpoint)
            const chunks = resources.filter(r => new URL(r.name).pathname.startsWith('/assets/'))
            window.stepResult = {
              ms: Math.round(ms * 10) / 10, ready_ms: Math.round(ready * 10) / 10,
              ...(step === 'folder' && firstPaint && {initial_rows: initialCount,
                first_ready_ms: Math.round(firstTitle * 10) / 10, first_paint_ms: Math.round(firstPaint * 10) / 10}),
              requests: calls.length, response_bytes: calls.reduce((n, r) => n + r.decodedBodySize, 0),
              assets_bytes: chunks.reduce((n, r) => n + r.encodedBodySize, 0)
            }
            if (step === 'breakdown') {
              document.removeEventListener('input', markInput, true)
              window.stepResult.input_offsets_ms = offsets
            }
            if (step === 'breakdown' && calls.length === 1) {
              const resource = calls[0]
              Object.assign(window.stepResult, {
                input_ms: resource.startTime - start,
                http_ms: resource.responseEnd - resource.startTime,
                update_ms: ready + start - resource.responseEnd,
                frames_ms: ms - ready
              })
            }
          }))
        })
        observer.observe(document.body, {childList: true, subtree: true, attributes: true, characterData: true})
      }, {capture: true, once: true})
    }""", [event, step, "/api/knowledge/" + endpoint if endpoint else None])
    trigger()
    page.wait_for_function("!!window.stepResult")
    result = page.evaluate("window.stepResult")
    if endpoint:
        assert result["requests"] == 1 and result["response_bytes"] > 0, (step, result)
    if step == "folder":
        assert 0 < result["initial_rows"] <= 50 and result["first_paint_ms"] <= result["ms"], result
    return result


def repeated_queries(browser, base, root, args):
    """Separate input coalescing, HTTP, UI update and two frames on a warm page."""
    page = browser.new_page(viewport={"width": 1366, "height": 820}, locale="zh-CN", service_workers="block")
    page.set_default_timeout(15000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    # Resource Timing only sees completed transfers. Also count requests as
    # they start so an aborted, redundant search cannot disappear from the test.
    started = 0

    def observe(request):
        nonlocal started
        if not request.url.startswith((base + "/", "data:", "blob:")):
            errors.append("unexpected request")
        elif request.url.partition("?")[0] == base + "/api/knowledge/search":
            started += 1
            if request.method != ("GET" if args.legacy else "POST"):
                errors.append("unexpected search method")

    page.on("request", observe)
    try:
        register(page, base, "book-measure")
        populate(root, args.rows, args.length)
        link(page, "知识库").click()
        rows = page.locator(".kb-note-row")
        expect(rows).to_have_count(5)
        page.wait_for_load_state("networkidle")
        query = page.get_by_label("搜索笔记", exact=True)
        # Time whole-phrase insertion separately from a quick series of keys.
        # End-to-end cost starts with the first input event, including later keys.
        def enter_text(mode):
            if mode == "composition":
                query.dispatch_event("compositionend")
            elif mode == "phrase":
                query.fill("访谈正文")
            else:
                query.press_sequentially("访谈正文")
                if mode == "enter":
                    query.press("Enter")

        modes = ["phrase", "typing", "enter"]
        if not args.legacy:
            modes.append("composition")
        results = {kind: [] for kind in modes}
        fields = ("input_ms", "http_ms", "update_ms", "frames_ms")
        for repetition in range(1 + args.repeats):
            for mode in modes[::1 if repetition % 2 == 0 else -1]:
                before = started
                event = "input"
                if mode == "composition":
                    # Synthetic IME events, measured from commit. Do not count
                    # time spent choosing a candidate as application latency.
                    query.focus()
                    query.dispatch_event("compositionstart")
                    query.fill("fangtanzhengwen")
                    query.fill("访谈正文")
                    frame(page)
                    assert started == before
                    event = "compositionend"
                result = sample(page, event, lambda: enter_text(mode), "breakdown", "search")
                assert started == before + 1, (mode, started - before, result)
                assert len(result["input_offsets_ms"]) == (1 if mode in ("phrase", "composition") else 4), (mode, result)
                expect(rows).to_have_count(40)
                expect(query).to_have_value("访谈正文")
                assert result["http_ms"] > 0 and abs(result["ms"] - sum(result[k] for k in fields)) < 0.1
                results[mode].append(result)
                button(page, "清空").click()
                expect(rows).to_have_count(5)
                frame(page)
        assert not errors, errors
        assert started == (args.repeats + 1) * len(modes)
        warmup = {mode: group.pop(0) for mode, group in results.items()}
        medians = {mode: {k: statistics.median(row[k] for row in group) for k in (*fields, "ms")}
                   for mode, group in results.items()}
        return {"browser": browser.version, "rows": args.rows, "body_bytes": args.length,
                "legacy": args.legacy, "started": started, "warmup": warmup,
                "samples": results, "median_ms": medians}
    finally:
        page.context.close()


def run(browser, base, root, args):
    setup = browser.new_page(locale="zh-CN", service_workers="block")
    register(setup, base, "book-measure")
    account = setup.context.storage_state()
    setup.context.close()
    populate(root, args.rows, args.length)
    steps = ["stage", "open", "pick", "library", "snippets", "folder"]
    if not args.legacy:
        steps += ["scoped", "titles"]
    cases = {name: [] for name in steps}
    errors = []
    for _ in range(args.repeats):
        # Keep the test account only in memory. Each sample includes cold UI chunks.
        page = browser.new_page(viewport={"width": 1366, "height": 820}, locale="zh-CN",
                                service_workers="block", storage_state=account)
        page.set_default_timeout(15000)
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.on("request", lambda r: None if r.url.startswith((base + "/", "data:", "blob:"))
                else errors.append("unexpected request"))
        panel_requests = []
        page.on("request", lambda r: panel_requests.append(r) if "/assets/InboxFiling-" in r.url else None)
        try:
            page.goto(base, wait_until="networkidle")
            assert not panel_requests
            button(page, "收件箱").click()
            page.get_by_label("收件箱内容").fill("在本机整理访谈")
            assert not panel_requests
            cases["stage"].append(sample(page, "click", button(page, "暂存本机").click, "stage"))
            dlg = page.get_by_role("dialog")
            cases["open"].append(sample(page, "click", button(page, "整理").click, "open"))
            assert len(panel_requests) == (0 if args.legacy else 1)
            kind = dlg.get_by_label("保存为")
            cases["pick"].append(sample(page, "change", lambda: kind.select_option("note"),
                                        "pick", "tree" if args.legacy else "folders"))
            choices = dlg.locator("select").filter(has=page.locator('option', has_text="访谈 00"))
            expect(choices.locator("option")).to_have_count(9)
            button(dlg, "取消").click()
            frame(page)
            cases["library"].append(sample(page, "click", link(page, "知识库").click, "library", "library"))
            query = page.get_by_label("搜索笔记", exact=True)
            cases["snippets"].append(sample(page, "input", lambda: query.fill("访谈正文"), "snippets", "search"))
            button(page, "清空").click()
            expect(page.locator(".kb-note-row")).to_have_count(5)
            folder = page.locator(".kb-folder-link", has_text="访谈 00")
            cases["folder"].append(sample(page, "click", folder.click, "folder", "notes"))
            if not args.legacy:
                cases["scoped"].append(sample(page, "input", lambda: query.fill("访谈正文"), "scoped", "search"))
                assert all("访谈 00" in text for text in page.locator(".kb-note-open").all_inner_texts())
                field = page.get_by_role("checkbox", name="仅搜标题")
                cases["titles"].append(sample(page, "click", field.check, "titles", "search"))
                expect(page.locator(".kb-note-row")).to_have_count(0)
        finally:
            page.context.close()
    assert not errors, errors
    return {"browser": browser.version, "rows": args.rows, "body_bytes": args.length,
            "legacy": args.legacy, "repeats": args.repeats, "samples": cases,
            "median_ms": {k: statistics.median(v["ms"] for v in samples) for k, samples in cases.items()}}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, default=10000)
    parser.add_argument("--length", type=int, default=4096)
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--legacy", action="store_true")
    parser.add_argument("--query-series", action="store_true",
                        help="Time repeated whole-phrase, typed and Enter queries after one warm-up per case")
    options = parser.parse_args()
    if not 400 <= options.rows <= 10000 or not 16 <= options.length <= 16384 or not 1 <= options.repeats <= 20:
        parser.error("Use 400..10000 rows, 16..16384 bytes, 1..20 repetitions")
    with browser_scratch(prefix="lifeos-knowledge-ui-") as folder:
        root = Path(folder).resolve()
        with isolated_server(root) as base, sync_playwright() as pw, pw.chromium.launch(channel="chrome") as chrome:
            measure = repeated_queries if options.query_series else run
            print(json.dumps(measure(chrome, base, root, options), indent=2))
