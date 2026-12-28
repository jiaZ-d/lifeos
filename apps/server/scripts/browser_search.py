"""Measure command palette cost with many goals and mixed local content.

Run against an isolated build. Optional --output keeps the raw samples.
"""
import argparse
from contextlib import closing
import datetime as dt
import json
from pathlib import Path
import sqlite3
import statistics

from playwright.sync_api import expect, sync_playwright

from browser_e2e import browser_scratch, isolated_server
from browser_performance import seed
from browser_ui import frame, register


def populate(root, rows, goals):
    seed(root, rows)
    with closing(sqlite3.connect(root / "data/lifeos.db")) as db:
        uid, = db.execute("SELECT id FROM users WHERE username='paint-test'").fetchone()
        now = dt.datetime.now().isoformat(" ", timespec="microseconds")
        db.executemany("""
            INSERT INTO goals(user_id,title,status,created_at,updated_at)
            VALUES (?,?,'active',?3,?3)
        """, ((uid, f"学习目标 {i:05d}", now) for i in range(goals)))
        db.execute("UPDATE knowledge_notes SET content_md = ?", ("创作日志 " + "案例参考 " * 40,))
        db.commit()


def sample(page, event, trigger, selector):
    # Measure from the actual DOM input, excluding Playwright waits and protocol traffic.
    page.evaluate("""([event, selector]) => {
      window.openResult = null
      document.addEventListener(event, () => {
        const start = performance.now()
        const observer = new MutationObserver(() => {
          if (!document.querySelector(selector)) return
          observer.disconnect()
          requestAnimationFrame(() => requestAnimationFrame(() => {
            const requests = performance.getEntriesByType('resource').filter(
              r => r.name.endsWith('/api/search/quick') && r.startTime >= start)
            window.openResult = {
              ms: Math.round((performance.now() - start) * 10) / 10,
              responseBytes: requests.reduce((n,r) => n + r.decodedBodySize, 0),
              nodes: document.querySelectorAll('.cmd-panel *').length,
              options: document.querySelectorAll('.cmd-item').length,
              requests: requests.length
            }
          }))
        })
        observer.observe(document.body, {childList: true, subtree: true})
      }, {capture: true, once: true})
    }""", [event, selector])
    trigger()
    page.wait_for_function("window.openResult !== null")
    result = page.evaluate("window.openResult")
    assert result["requests"] == 1 and result["responseBytes"] > 0, result
    return result


def measure(browser, base, root, options):
    page = browser.new_page(viewport={"width": 1366, "height": 768}, locale="zh-CN", service_workers="block")
    page.set_default_timeout(12000)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    register(page, base, "paint-test")
    populate(root, options.rows, options.goals)
    field = page.get_by_label("全局搜索关键词")
    cases = {"open": [], "entries": [], "goals": [], "body": []}
    for _ in range(options.repeats):
        frame(page)
        page.evaluate("performance.clearResourceTimings()")
        press = page.keyboard.press
        cases["open"].append(sample(page, "keydown", lambda: press("Control+k"), "[id^=cmd-goal-]"))
        cases["entries"].append(sample(page, "input", lambda: field.fill("里程碑"), "[id^=cmd-entry-]"))
        expect(page.locator("[id^=cmd-entry-]")).to_have_count(5)
        cases["goals"].append(sample(page, "input", lambda: field.fill("学习目标"), "[id^=cmd-goal-]"))
        cases["body"].append(sample(page, "input", lambda: field.fill("创作日志"), "[id^=cmd-note-]"))
        expect(page.locator("[id^=cmd-note-]")).to_have_count(5)
        press("Escape")
        expect(field).to_have_count(0)
    page.context.close()
    assert not errors, errors
    return {"browser": browser.version, "rows": options.rows, "goals": options.goals, "samples": cases,
            "median_ms": {k: statistics.median(row["ms"] for row in v) for k, v in cases.items()}}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--goals", type=int, default=2000)
    parser.add_argument("--rows", type=int, default=10000)
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if not 100 <= args.rows <= 10000 or not 1 <= args.goals <= 5000 or not 1 <= args.repeats <= 25:
        parser.error("Use 100..10000 rows, 1..5000 goals and 1..25 repetitions")
    with browser_scratch(prefix="lifeos-search-") as tmp:
        path = Path(tmp).resolve()
        with isolated_server(path) as url, sync_playwright() as pw, pw.chromium.launch(channel="chrome") as chrome:
            result = measure(chrome, url, path, args)
    if args.output:
        args.output.write_text(json.dumps(result, indent=2), encoding="utf8")
    print(json.dumps(result))
