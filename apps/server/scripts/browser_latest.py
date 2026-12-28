"""First 50 already available, advance through the UI until the latest entry is visible.

Only synthetic data on a temporary local site. Each action scrolls the actual
control into view and clicks it without human delays or driver round trips.
"""
import argparse
import json
from pathlib import Path
import statistics

from playwright.sync_api import expect, sync_playwright

from browser_e2e import browser_scratch, isolated_server
from browser_ui import button, frame, register
from timeline_performance import populate

ADVANCE = """async ([legacy, expected, steps]) => {
  const rows = document.getElementsByClassName('tl-item')
  const last = () => rows[rows.length - 1]
  const titles = () => [...document.querySelectorAll('.tl-item .tl-title')].slice(-50).map(n => n.textContent)
  const frame = () => new Promise(resolve => requestAnimationFrame(resolve))
  const reveal = el => el.scrollIntoView({block:'center', behavior:'instant'})
  performance.clearResourceTimings()
  const start = performance.now()
  for (let i = 0; i < steps; i++) {
    const button = legacy ? document.querySelector('.more-rows button')
      : [...document.querySelectorAll('.tl-edges button')].find(b => b.textContent === '跳到最新')
    if (!button || button.disabled) throw new Error('Unavailable control at step ' + i)
    const previous = last()
    const count = rows.length
    reveal(button)
    await new Promise((resolve, reject) => {
      const observer = new MutationObserver(() => {
        if (!rows.length || previous === last() || (legacy && rows.length <= count)) return
        observer.disconnect()
        clearTimeout(timeout)
        resolve()
      })
      const timeout = setTimeout(() => {
        observer.disconnect()
        reject(new Error('No progress at step ' + i))
      }, 10000)
      observer.observe(document.body, {childList:true, subtree:true})
      button.click()
    })
    if (i + 1 < steps) await frame()
  }
  reveal(last())
  const ready = performance.now() - start
  await frame()
  await frame()
  const ms = performance.now() - start
  const box = last().getBoundingClientRect()
  const requests = performance.getEntriesByType('resource').filter(r => new URL(r.name).pathname === '/api/timeline')
  if (box.top < 0 || box.bottom > innerHeight || JSON.stringify(titles()) !== JSON.stringify(expected)) {
    throw new Error('Latest 50 entries or final viewport position did not match')
  }
  return {ms, ready_ms:ready, requests:requests.length, bytes:requests.reduce((s,x) => s+x.encodedBodySize,0),
          rows:rows.length, elements:document.getElementsByTagName('*').length}
}"""


def measure(chrome, url, directory, args):
    page = chrome.new_page(viewport={"width": 1366, "height": 884}, service_workers="block", locale="zh-CN")
    page.set_default_timeout(15000)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("request", lambda r: None if r.url.startswith((url + "/", "data:", "blob:"))
            else errors.append("external request"))
    register(page, url, "timeline-bench")
    _, ids = populate(directory, args.rows, 256)
    expected = [f"核对 {i-1:05d}" for i in ids]
    steps = (args.rows - 1) // 50 if args.legacy else 1
    session = page.context.new_cdp_session(page)
    session.send("Performance.enable")

    def task_time():
        metrics = session.send("Performance.getMetrics")["metrics"]
        return next(item["value"] for item in metrics if item["name"] == "TaskDuration")

    def retained():
        session.send("HeapProfiler.collectGarbage")
        return session.send("Runtime.getHeapUsage")["usedSize"]

    samples = []
    for trial in range(args.repeats + 1):
        page.goto(url + "/timeline", wait_until="networkidle")
        button(page, "年").click()
        page.get_by_label("跳转到日期").fill("2024-06-01")
        expect(page.locator(".summary-title")).to_contain_text("2024 年")
        expect(page.locator(".tl-group .tl-item")).to_have_count(50)
        expect(page.get_by_role("region", name="年报", exact=True)).to_be_visible()
        page.wait_for_load_state("networkidle")
        frame(page)
        initial = retained()
        start = task_time()
        result = page.evaluate(ADVANCE, [args.legacy, expected, steps])
        result["task_ms"] = 1000 * (task_time() - start)
        result["initial_heap"] = initial
        result["final_heap"] = retained()
        result["heap_delta"] = result["final_heap"] - initial
        assert not errors, errors
        assert result["rows"] == (args.rows if args.legacy else 50)
        assert result["requests"] == steps and result["bytes"] > 0, result
        if trial:
            samples.append(result)
    page.context.close()
    return {"rows": args.rows, "legacy": args.legacy, "browser": chrome.version, "steps": steps,
            "samples": {"latest": samples}, "median_ms": {"latest": statistics.median(r["ms"] for r in samples)}}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, default=1000)
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--legacy", action="store_true", help="Use v2.10 manual pagination on an old build")
    options = parser.parse_args()
    if not 100 <= options.rows <= 10000 or not 1 <= options.repeats <= 10:
        parser.error("Use 100..10000 rows and 1..10 repeats")
    with browser_scratch(prefix="lifeos-latest-") as temp:
        root = Path(temp).resolve()
        with isolated_server(root) as base, sync_playwright() as pw, pw.chromium.launch(channel="chrome") as browser:
            print(json.dumps(measure(browser, base, root, options), indent=2))
