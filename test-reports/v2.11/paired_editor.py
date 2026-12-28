"""Compare two local LifeOS production builds with alternating, cold editor visits.

Run with the v2.11 Python environment, Chrome and Playwright. Each input is a
repository root with an apps/web/dist build. Real databases are never used.
"""
import argparse
import json
import os
from contextlib import ExitStack, contextmanager
from pathlib import Path
import subprocess
import sys
import tempfile

from playwright.sync_api import expect, sync_playwright


HOST = """
from pathlib import Path
import sys
sys.path.insert(0, sys.argv[1])
import browser_e2e
browser_e2e.REPO = Path(sys.argv[2])
with browser_e2e.isolated_server(Path(sys.argv[3])) as url:
    print(url, flush=True)
    sys.stdin.readline()
"""


@contextmanager
def serve(tests, repository, folder):
    with subprocess.Popen([sys.executable, "-B", "-c", HOST, tests, repository, folder],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as process:
        try:
            endpoint = process.stdout.readline().strip()
            if not endpoint.startswith("http://127.0.0.1:") or not endpoint[17:].isdigit():
                raise RuntimeError("No isolated test server")
            yield endpoint
        finally:
            process.stdin.close()
            process.wait(timeout=30)
            if process.returncode:
                raise RuntimeError("Failed to close isolated server")


def run(previous, current, pairs):
    if any(key.upper().startswith("LIFEOS_") for key in os.environ):
        raise RuntimeError("Remove LIFEOS_* overrides before running the isolated test")
    tests = current / "apps/server/scripts"
    sys.path.insert(0, str(tests))
    from browser_performance import paint, seed
    from browser_editor_paint import WATCH

    # The existing observer timestamps the first visible paragraph using Chrome
    # Element Timing. Also record when the largest runtime resource arrived.
    watch = WATCH.replace("const info = window.editorTimes", "const info = window.editorTimes\n    info.start = start")
    if watch == WATCH:
        raise RuntimeError("Unexpected editor observer")
    with ExitStack() as stack:
        contexts = {}
        for label, repo in (("v2.10", previous), ("v2.11", current)):
            folder = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="editor-ab-"))).resolve()
            url = stack.enter_context(serve(tests, repo, folder))
            contexts[label] = {"folder": folder, "url": url}
        pw = stack.enter_context(sync_playwright())
        browser = stack.enter_context(pw.chromium.launch(channel="chrome"))
        options = dict(viewport={"width": 1280, "height": 820}, service_workers="block", locale="zh-CN")
        errors = []
        samples = []
        for info in contexts.values():
            page = browser.new_page(**options)
            page.goto(info["url"])
            page.get_by_role("button", name="注册新用户", exact=True).click()
            page.locator("[autocomplete=username]").fill("paint-test")
            page.locator("[type=password]").fill("LifeOS-test123")
            page.get_by_role("button", name="注册并登录", exact=True).click()
            page.get_by_label("待办名称", exact=True).wait_for()
            seed(info["folder"], 10000)
            info["state"] = page.context.storage_state()
            page.context.close()

        for i in range(pairs):
            order = list(contexts)
            if i % 2:
                order.reverse()
            for position, label in enumerate(order):
                info = contexts[label]
                with browser.new_context(storage_state=info["state"], **options) as ctx:
                    page = ctx.new_page()
                    page.set_default_timeout(12000)
                    page.on("pageerror", lambda e: errors.append(str(e)))
                    page.on("request", lambda r: errors.append("External URL") if not r.url.startswith(
                        (info["url"] + "/", "data:", "blob:")) else None)
                    page.goto(info["url"])
                    page.get_by_label("待办名称", exact=True).wait_for()
                    paint(page, "click", page.get_by_role("link", name="知识库", exact=True).click, "library")
                    expect(page.locator(".kb-note-row")).to_have_count(5)
                    paint(page, "click", page.locator(".kb-note-open").first.click, "article")
                    expect(page.locator(".kb-article p")).to_have_text("归档内容")
                    page.evaluate(watch)
                    page.get_by_role("button", name="编辑笔记", exact=True).click()
                    page.wait_for_function("editorTimes.render_ms && editorTimes.frames_ms")
                    result = page.evaluate("""() => {
                      const {start, ready_ms, render_ms, frames_ms, element} = window.editorTimes
                      const scripts = performance.getEntriesByType('resource').filter(
                        r => r.name.endsWith('/vditor/dist/js/lute/lute.min.js'))
                      if (scripts.length !== 1) throw Error('Unexpected script count')
                      const file = scripts[0]
                      return {
                        element, render_ms, frames_ms, ready_ms, dispatch_ms:file.startTime-start,
                        fetch_ms:file.responseEnd-file.startTime, post_fetch_ms:ready_ms-(file.responseEnd-start),
                        paint_ms:render_ms-ready_ms, bytes:file.encodedBodySize,
                        decoded_bytes:file.decodedBodySize, transferred:file.transferSize,
                      }
                    }""")
                    assert not errors and result["bytes"] and result["transferred"]
                    samples.append(dict(version=label, pair=i+1, position=position+1, **result))
            print(f"Pair {i+1} / {pairs} complete", file=sys.stderr, flush=True)
        return {"browser": browser.version, "pairs": pairs, "rows": 10000, "samples": samples}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("previous", type=Path)
    parser.add_argument("current", type=Path)
    parser.add_argument("--pairs", type=int, default=24, choices=range(2, 61, 2))
    args = parser.parse_args()
    print(json.dumps(run(args.previous.resolve(), args.current.resolve(), args.pairs), indent=2))
