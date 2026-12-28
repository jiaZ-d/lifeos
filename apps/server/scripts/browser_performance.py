"""Real input to the first painted frame of results. Disposable synthetic data only."""
import argparse
from contextlib import closing
import datetime as dt
import json
from pathlib import Path
import sqlite3
import statistics

from playwright.sync_api import expect, sync_playwright

from browser_e2e import browser_scratch, isolated_server


def seed(root, count):
    first = dt.date.today().replace(month=1, day=1)
    days = (dt.date.today() - first).days + 1
    with closing(sqlite3.connect(root / "data/lifeos.db")) as db:
        uid, = db.execute("SELECT id FROM users WHERE username='paint-test'").fetchone()
        rows = ((uid, f"工作复盘 {i:05d}", "里程碑 " + "x" * 252,
                 f"{first + dt.timedelta(days=i % days)} 08:00:00.000000") for i in range(count))
        db.executemany("""
            INSERT INTO entries(user_id,title,content,categories,primary_category,is_private,ai_allowed,created_at,updated_at)
            VALUES (?1,?2,?3,'["work"]','work',0,1,?4,?4)
        """, rows)
        db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS entries_fts USING fts5(title,content,tags,tokenize='trigram')")
        db.execute("INSERT INTO entries_fts(rowid,title,content,tags) SELECT id,title,content,'' FROM entries")
        now = dt.datetime.now().isoformat(" ", timespec="microseconds")
        domain = db.execute("INSERT INTO knowledge_domains(user_id,name,created_at) VALUES (?,?,?)",
                            (uid, "学习", now)).lastrowid
        folder = db.execute("INSERT INTO knowledge_folders(user_id,domain_id,name,created_at) VALUES (?,?,?,?)",
                            (uid, domain, "归档", now)).lastrowid
        db.executemany("""
            INSERT INTO knowledge_notes(user_id,folder_id,title,content_md,created_at,updated_at)
            VALUES (?,?,?,'归档内容',?4,?4)
        """, ((uid, folder, f"笔记 {i:05d}", now) for i in range(count)))
        db.commit()


def paint(page, event, trigger, ready):
    """Start inside the DOM event, excluding driver IPC and locator wait time."""
    page.evaluate("""([event, ready]) => {
      window.paintResult = null
      if (ready === 'year') performance.clearResourceTimings()
      document.addEventListener(event, () => {
        const start = performance.now()
        const observer = new MutationObserver(() => {
          const complete = ready === 'palette' ? document.querySelectorAll('[id^=cmd-entry-]').length === 5
            : ready === 'records' ? Array.from(document.querySelectorAll('h2')).some(h => h.textContent === '搜索结果')
              && document.querySelector('.entry-item')?.textContent.includes('工作复盘 00000')
            : ready === 'library' ? document.querySelectorAll('.kb-note-row').length === 5
            : ready === 'notes' ? document.querySelector('.kb-list-heading h2')?.textContent === '全部笔记' && document.querySelectorAll('.kb-note-row').length >= 50
            : ready === 'article' ? document.querySelector('.kb-article p')?.textContent.includes('归档内容')
            : ready === 'editor' ? Array.from(document.querySelectorAll('.vditor [contenteditable=true]'))
              .some(e => e.getBoundingClientRect().height > 0 && e.textContent.includes('归档内容'))
            : document.querySelector('.summary-title')?.textContent === new Date().getFullYear() + ' 年'
              && document.querySelector('.tl-group .tl-item')
          if (!complete) return
          const readyMs = performance.now() - start
          observer.disconnect()
          requestAnimationFrame(() => {
            const firstFrame = performance.now() - start
            requestAnimationFrame(() => {
              const elapsed = performance.now() - start
              const result = {ms: elapsed, ready_ms: readyMs, elements: document.getElementsByTagName('*').length,
                js_heap_bytes: performance.memory?.usedJSHeapSize}
              if (ready === 'year') {
                // No API instrumentation in production. End at the same two frame
                // callbacks as other pages, including after the cross-page workflow.
                const requests = performance.getEntriesByType('resource').filter(r => {
                  const url = new URL(r.name)
                  return r.startTime >= start && url.pathname === '/api/timeline'
                    && url.searchParams.get('view') === 'year' && !url.searchParams.has('after_id')
                })
                const entry = requests[0]
                result.requests = requests.length
                if (entry) Object.assign(result, {
                  dispatch_ms: entry.startTime - start, http_ms: entry.duration,
                  ttfb_ms: entry.responseStart - entry.startTime, encoded_bytes: entry.encodedBodySize,
                  dom_ms: start + readyMs - entry.responseEnd, frames_ms: elapsed - readyMs,
                  frame1_ms: firstFrame - readyMs, frame2_ms: elapsed - firstFrame,
                })
              }
              window.paintResult = result
            })
          })
        })
        observer.observe(document.body, {childList: true, subtree: true, characterData: true})
      }, {capture: true, once: true})
    }""", [event, ready])
    trigger()
    page.wait_for_function("!!window.paintResult")
    return page.evaluate("window.paintResult")


def run(browser, base, root, args):
    page = browser.new_page(viewport={"width": 1280, "height": 820}, service_workers="block", locale="zh-CN")
    errors = []
    # Measure only the disposable Chrome instance launched by this script.
    # Surviving processes can be compared over a complete reading workflow.
    session = browser.new_browser_cdp_session()

    def cpu_snapshot():
        processes = session.send("SystemInfo.getProcessInfo")["processInfo"]
        return {p["id"]: p["cpuTime"] for p in processes}

    page.set_default_timeout(60000)
    page.on("pageerror", lambda error: errors.append(str(error)))

    def button(name):
        return page.get_by_role("button", name=name, exact=True)

    def label(name):
        return page.get_by_label(name, exact=True)

    page.goto(base)
    button("注册新用户").click()
    page.locator("[autocomplete=username]").fill("paint-test")
    page.locator("[type=password]").fill("LifeOS-test123")
    button("注册并登录").click()
    label("待办名称").wait_for()
    page.wait_for_load_state("networkidle")
    entry = page.evaluate("""() => performance.getEntriesByType('resource')
        .filter(r => r.name.startsWith(location.origin + '/assets/'))
        .reduce((a,r) => ({encoded: a.encoded + r.encodedBodySize,
                decoded: a.decoded + r.decodedBodySize}), {encoded:0, decoded:0})""")
    seed(root, args.rows)
    workflows = []
    readings = {k: [] for k in ("palette", "records", "year", "library", "notes", "article", "editor", "reopen")}
    for i in range(args.repeats):
        before = cpu_snapshot()
        page.keyboard.press("Control+k")
        field = label("全局搜索关键词")
        field.wait_for()
        page.locator(".cmd-empty").wait_for(state="hidden")
        readings["palette"].append(paint(page, "input", lambda: field.fill("里程碑"), "palette"))
        assert page.locator("[id^=cmd-entry-]").all_text_contents() == [
            f"记录 · 工作复盘 {n:05d}" for n in range(5)]
        page.keyboard.press("Escape")
        page.goto(base + "/records")
        label("搜索关键词").fill("里程碑")
        page.wait_for_load_state("networkidle")
        readings["records"].append(paint(page, "submit", button("搜索").click, "records"))
        items = page.locator(".entry-item")
        expect(items).to_have_count(args.rows if args.legacy else 30)
        expect(items.first).to_contain_text("工作复盘 00000")
        if not args.legacy and not args.first_only:
            button("加载更多公开记录").click()
            expect(items).to_have_count(60)
            expect(items.last).to_contain_text("工作复盘 00059")
            button("返回列表").click()
        page.goto(base + "/timeline")
        page.locator(".summary-title").wait_for()
        readings["year"].append(paint(page, "click", button("年").click, "year"))
        assert readings["year"][-1]["requests"] == 1, readings["year"][-1]
        expect(page.locator(".summary-main")).to_contain_text(f"共留下 {args.rows} 条记录")
        if not args.legacy and not args.first_only:
            expect(page.locator(".tl-item")).to_have_count(50)
            page.get_by_role("button", name="加载更多记录").click()
            expect(page.locator(".tl-item")).to_have_count(100)
        page.goto(base)
        label("待办名称").wait_for()
        page.wait_for_load_state("networkidle")
        nav = page.get_by_role("link", name="知识库", exact=True)
        readings["library"].append(paint(page, "click", nav.click, "library"))
        notes = page.locator(".kb-note-row")
        expect(notes).to_have_count(5)
        show = page.get_by_role("button", name="全部笔记")
        readings["notes"].append(paint(page, "click", show.click, "notes"))
        expect(notes).to_have_count(args.rows if args.legacy else 50)
        if not args.legacy and not args.first_only:
            page.get_by_role("button", name="加载更多笔记").click()
            expect(notes).to_have_count(100)
        # Opening and editing are timed separately, including any lazy module and editor startup.
        opener = page.locator(".kb-note-open").first
        readings["article"].append(paint(page, "click", opener.click, "article"))
        readings["editor"].append(paint(page, "click", button("编辑笔记").click, "editor"))
        # Reopening inside the SPA is distinct from an HTTP-cache hit after a reload.
        button("放弃修改").click()
        expect(page.locator(".kb-article p")).to_have_text("归档内容")
        readings["reopen"].append(paint(page, "click", button("编辑笔记").click, "editor"))
        page.goto(base)
        label("待办名称").wait_for()
        page.wait_for_load_state("networkidle")
        after = cpu_snapshot()
        workflows.append({"chrome_cpu_ms": round(1000 * sum(
            value - before.get(pid, 0) for pid, value in after.items()), 2),
            "exited": len(before.keys() - after.keys())})
    session.detach()
    assert not errors, errors
    page.context.close()
    return {"rows": args.rows, "legacy": args.legacy, "first_only": args.first_only, "repeats": args.repeats,
            "browser": browser.version, "samples": readings, "first_visit_assets_bytes": entry,
            "workflows": workflows,
            "median_ms": {k: round(statistics.median(r["ms"] for r in v), 2) for k, v in readings.items()}}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, default=10000)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--legacy", action="store_true")
    parser.add_argument("--first-only", action="store_true",
                        help="Compare identical inputs without the additional three next-page checks")
    options = parser.parse_args()
    if not 100 <= options.rows <= 10000 or not 1 <= options.repeats <= 20:
        parser.error("Use 100..10000 rows and 1..20 repetitions")
    with browser_scratch(prefix="lifeos-paint-") as tmp:
        root = Path(tmp).resolve()
        with isolated_server(root) as base, sync_playwright() as pw:
            with pw.chromium.launch(channel="chrome", args=["--enable-precise-memory-info"]) as chrome:
                print(json.dumps(run(chrome, base, root, options), indent=2))
