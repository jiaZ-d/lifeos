"""Measure normal draft persistence with identical visible data in the two builds."""
import argparse
import json
from pathlib import Path
import statistics

from playwright.sync_api import expect, sync_playwright

from browser_e2e import browser_scratch, isolated_server
from browser_performance import seed

PHRASE = "今天完成工作复盘，继续写下明天的安排。"


def type_and_check(page, size, count):
    items = page.locator(".entry-item")
    expect(items).to_have_count(size)
    field = page.get_by_placeholder("记录内容…", exact=True)
    field.fill("")
    field.focus()
    # Time the real synchronous write. Neither replace storage nor force a flush to disk.
    page.evaluate("""() => {
        window.typing = []
        const field = document.querySelector('.entry-form textarea')
        let start
        field.addEventListener('input', () => { start = performance.now() }, true)
        const original = Storage.prototype.setItem
        Storage.prototype.setItem = function(key, value) {
            original.call(this, key, value)
            if (start == null || !key.endsWith(':records')) return
            const time = start
            start = null
            const draft = performance.now() - time
            const saved = this.getItem(key)
            const same = JSON.parse(saved).form.content === field.value
            requestAnimationFrame(() => requestAnimationFrame(() => {
                window.typing.push({draft_ms: draft, painted_ms: performance.now() - time, same})
            }))
        }
        window.resetStorage = () => { Storage.prototype.setItem = original }
    }""")
    expected = ""
    for i in range(count):
        letter = PHRASE[i % len(PHRASE)]
        page.keyboard.insert_text(letter)
        expected += letter
        page.wait_for_function("n => window.typing.length >= n", arg=i + 1)
    readings = page.evaluate("() => {window.resetStorage(); return window.typing}")
    expect(field).to_have_value(expected)
    assert len(readings) == count and all(row["same"] for row in readings)
    expect(items).to_have_count(size)
    return {"visible": size, "samples": readings,
            "draft_p50_ms": round(statistics.median(r["draft_ms"] for r in readings), 3),
            "painted_p50_ms": round(statistics.median(r["painted_ms"] for r in readings), 3)}


def run(browser, url, root, args):
    page = browser.new_page(viewport={"width": 1280, "height": 820}, locale="zh-CN", service_workers="block")
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(url)
    page.get_by_role("button", name="注册新用户").click()
    page.locator("[autocomplete=username]").fill("paint-test")
    page.locator("[type=password]").fill("Typing-test123")
    page.get_by_role("button", name="注册并登录").click()
    page.get_by_label("待办名称", exact=True).wait_for()
    page.wait_for_load_state("networkidle")
    seed(root, args.rows)
    page.goto(url + "/records")
    page.wait_for_load_state("networkidle")
    first = type_and_check(page, 50, args.keys)
    page.get_by_placeholder("记录内容…", exact=True).fill("")
    page.get_by_label("搜索关键词", exact=True).fill("里程碑")
    page.get_by_role("button", name="搜索", exact=True).click()
    entries = page.locator(".entry-item")
    if not args.legacy:
        # Populate all pages before timing input. Both versions now show the same rows.
        for n in range(30, args.rows, 30):
            expect(entries).to_have_count(n)
            page.get_by_role("button", name="加载更多公开记录").evaluate("el => el.click()")
    expect(entries).to_have_count(args.rows)
    last = type_and_check(page, args.rows, args.keys)
    # The guard must still see today's latest unsaved value even if the list was reused.
    prompts = []

    def dismiss(dialog):
        prompts.append(dialog.message)
        dialog.dismiss()

    page.once("dialog", dismiss)
    entries.first.get_by_role("button", name="编辑这条记录").click()
    assert prompts and "当前草稿" in prompts[0]
    page.reload()
    expect(page.get_by_placeholder("记录内容…", exact=True)).to_have_value(
        (PHRASE * args.keys)[:args.keys])
    assert not errors, errors
    page.context.close()
    return {"legacy": args.legacy, "browser": browser.version, "keys": args.keys, "first": first, "long": last}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--legacy", action="store_true")
    parser.add_argument("--rows", type=int, default=240)
    parser.add_argument("--keys", type=int, default=24)
    options = parser.parse_args()
    if not (60 <= options.rows <= 2000 and 5 <= options.keys <= 100):
        parser.error("Use 60..2000 rows and 5..100 keys")
    with browser_scratch(prefix="lifeos-typing-") as tmp:
        root = Path(tmp).resolve()
        with isolated_server(root) as url, sync_playwright() as pw:
            with pw.chromium.launch(channel="chrome") as browser:
                print(json.dumps(run(browser, url, root, options), indent=2))
