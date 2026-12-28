"""Exercise an actual same-origin upgrade with an active service worker.

Usage: python same_origin.py <built v2.10 root> <built v2.11 root>
Use v2.11's Python environment, Playwright and Chrome. Read only trusted builds.
The test keeps a single temporary database, origin, browser, tab and login.
"""
import asyncio
import base64
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time

from playwright.sync_api import expect, sync_playwright


def host(build):
    scratch = build.parent.parent
    if (build.name not in ("v210", "v211") or build.parent.name != "seed"
            or not scratch.name.startswith("lifeos-reload-")
            or scratch.parent != Path(tempfile.gettempdir()).resolve()):
        raise RuntimeError("Expected a temporary upgrade build")
    import uvicorn
    sys.path.insert(0, str(build / "server"))
    from app.config import DATA_DIR

    if DATA_DIR.resolve() != build.parent / "data":
        raise RuntimeError("Unexpected database location")
    from app.main import app
    from app.db import engine

    handle = sys.stdin.readline().strip()
    sock = (socket.fromshare(base64.b64decode(handle)) if sys.platform == "win32"
            else socket.socket(fileno=int(handle)))
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))

    async def run():
        try:
            await server.serve(sockets=[sock])
        finally:
            await engine.dispose()

    factory = asyncio.SelectorEventLoop if sys.platform == "win32" else None
    thread = threading.Thread(target=lambda: asyncio.run(run(), loop_factory=factory), daemon=True)
    thread.start()
    deadline = time.monotonic() + 15
    while not server.started:
        if not thread.is_alive() or time.monotonic() > deadline:
            raise RuntimeError("Test server startup failed")
        time.sleep(0.05)
    print(json.dumps({"ready": app.version}), flush=True)
    sys.stdin.readline()
    server.should_exit = True
    thread.join(timeout=15)
    assert not thread.is_alive()


@contextmanager
def start(release, listener, version):
    win = sys.platform == "win32"
    options = {} if win else {"pass_fds": (listener.fileno(),)}
    with subprocess.Popen([sys.executable, "-B", Path(__file__).resolve(), "--serve", release],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, cwd=release, **options) as child:
        try:
            handle = base64.b64encode(listener.share(child.pid)).decode() if win else str(listener.fileno())
            child.stdin.write(handle + "\n")
            child.stdin.flush()
            assert json.loads(child.stdout.readline()) == {"ready": version}
            yield
        finally:
            child.stdin.close()
            child.wait(timeout=30)
            assert child.returncode == 0


def run(previous, current):
    from browser_e2e import browser_scratch
    from browser_ui import button, register
    from timeline_upgrade import ACCOUNT, DRAFT, REPORTS, SECRET, seed, check_original
    with browser_scratch(prefix="lifeos-reload-") as temp, socket.socket() as listener:
        folder = Path(temp).resolve()
        directory = folder / "seed"
        for name, origin in (("v210", previous), ("v211", current)):
            build = directory / name
            shutil.copytree(origin / "apps/server/app", build / "server/app",
                            ignore=shutil.ignore_patterns("__pycache__"))
            shutil.copytree(origin / "apps/web/dist", build / "web/dist")
        listener.bind(("127.0.0.1", 0))
        address = f"http://127.0.0.1:{listener.getsockname()[1]}"
        outcomes = []
        with sync_playwright() as pw, pw.chromium.launch(channel="chrome") as browser:
            context = browser.new_context(viewport={"width": 390, "height": 844}, has_touch=True,
                                          is_mobile=True, locale="zh-CN", service_workers="allow")
            page = context.new_page()
            page.set_default_timeout(13000)
            headers, faults, logins = {}, [], []
            context.on("request", lambda r: faults.append("External request")
                       if not r.url.startswith((address + "/", "data:", "blob:")) else None)
            page.on("pageerror", lambda err: faults.append(str(err)))
            page.on("request", lambda r: logins.append(r.method) if r.url.endswith("/auth/login") else None)

            def call(url, data=None):
                resp = page.request.fetch(address + url, method="GET" if data is None else "POST",
                                          headers=headers, data=data)
                assert resp.ok, (url, resp.status)
                return resp.json()

            def entry():
                return page.locator('script[type="module"][src^="/assets/index-"]').get_attribute("src")

            def cache_state(asset):
                page.wait_for_function("""async asset => {
                    const root = await caches.match('/')
                    return root && (await root.text()).includes(asset) && !!(await caches.match(asset,{ignoreVary:true}))
                }""", arg=asset)
                paths = page.evaluate("""async () => {
                    const items = []
                    for (const name of await caches.keys()) {
                      for (const r of await (await caches.open(name)).keys()) {
                        const u = new URL(r.url)
                        items.push(u.pathname + u.search)
                      }
                    }
                    return items
                }""")
                assert "/" in paths and all(p == "/" or p.startswith(("/assets/", "/vditor/")) for p in paths)
                assert not any("?" in p for p in paths)

            with start(directory / "v210", listener, "2.10.0"):
                headers.update(register(page, address, ACCOUNT))
                page.wait_for_function("!!navigator.serviceWorker.controller")
                seed(page, address, call, folder)
                data = json.loads((folder / "draft.json").read_text(encoding="utf8"))
                old = entry()
                cache_state(old)
                expect(page.get_by_label("报告正文")).to_have_value(DRAFT)
                outcomes.append("v2.10 worker controls the tab, caches the shell and retains an active local draft")
            with start(directory / "v211", listener, "2.11.0"):
                assert call("/api/health")["version"] == "2.11.0"
                check_original(call, data["year"], data["content"])
                # Existing v2.10 tab is still using the same credential and database.
                expect(page.get_by_label("报告正文")).to_have_value(DRAFT)
                outcomes.append("same database, goal, original report, eligibility, PIN and session after server restart")
                page.reload()
                page.wait_for_function("!!navigator.serviceWorker.controller")
                new = entry()
                assert old != new
                cache_state(new)
                assert page.evaluate("sessionStorage.getItem('lifeos:window')") == data["draft"]["windowId"]
                assert not logins
                button(page, "年").click()
                report = page.get_by_role("region", name="年报", exact=True)
                button(report, "继续编辑草稿").click()
                editor = report.get_by_label("报告正文")
                expect(editor).to_be_focused()
                expect(editor).to_be_in_viewport()
                expect(editor).to_have_value(DRAFT)
                outcomes.append("v2.11 refresh uses the new bundle without relogin, cache clearing or copying browser storage")
                changed = DRAFT + " 已完成核对。"
                editor.fill(changed)
                path = REPORTS + "/year/" + data["year"]
                with page.expect_response(lambda r: r.url == address + path and r.request.method == "PUT") as saved:
                    button(report, "保存修改").click()
                assert saved.value.ok and saved.value.json()["content_md"] == changed
                expect(editor).to_have_count(0)
                assert not page.evaluate("key => !!localStorage.getItem(key)", data["draft"]["key"])
                expect(report.locator(".report-body")).to_contain_text(changed)
                assert call(REPORTS + "/year/" + data["year"])["content_md"] == changed
                button(report, "查看 AI 摘录").click()
                expect(report.locator(".report-sample li")).to_have_count(1)
                expect(report.locator(".report-sample li")).to_contain_text("公开的口述史")
                assert SECRET not in page.locator("body").inner_text()
                button(report, "收起 AI 摘录").click()
                with page.expect_response(lambda r: r.url == address + REPORTS + "/local") as local:
                    button(report, "仅本机生成").click()
                assert local.value.ok and local.value.json()["source"] == "local"
                assert call(REPORTS + "/year/" + data["year"])["content_md"] == changed
                outcomes.append("new edits saved, only authorized excerpt visible, local preview leaves saved report intact")
                cache_state(new)
                assert not faults and not logins
                outcomes.append("Cache Storage has only the public shell and assets, with no API responses or query keys")
                # An offline navigation must get the latest public shell, not cached private report data.
                context.set_offline(True)
                nav = page.goto(address + "/", wait_until="domcontentloaded")
                assert nav.ok and nav.from_service_worker and entry() == new
                scratch = "下次访谈要带上旧照片。"
                page.get_by_label("离线暂存内容").fill(scratch)
                button(page, "暂存本机").click()
                expect(page.get_by_text("已暂存。", exact=False)).to_be_visible()
                nav = page.reload(wait_until="domcontentloaded")
                assert nav.ok and nav.from_service_worker and entry() == new
                expect(page.get_by_label("离线暂存内容")).to_have_value("")
                assert all(text not in page.locator("body").inner_text() for text in (changed, SECRET, scratch))
                outcomes.append("offline reload uses the current public shell, write-only capture and no report text")
                context.set_offline(False)
                button(page, "重试").click()
                expect(page.locator(".inbox-items summary")).to_contain_text("1 条待整理")
                assert len(call("/api/entries")) == 3 and not call("/api/actions")
                assert call(path)["content_md"] == changed
                assert not faults and not logins
                cache_state(new)
                outcomes.append("reconnected, one item pending, no automatic writes or lost edits")
                context.close()
        with closing(sqlite3.connect(directory / "data/lifeos.db")) as db:
            assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
            assert not db.execute("PRAGMA foreign_key_check").fetchall()
        return {"old_entry": old, "new_entry": new, "checks": outcomes, "sqlite": "ok"}


if __name__ == "__main__":
    if any(key.upper().startswith("LIFEOS_") for key in os.environ):
        raise RuntimeError("Remove LIFEOS_* overrides before testing")
    if len(sys.argv) != 3:
        raise SystemExit("Usage: python same_origin.py <v2.10 repo> <v2.11 repo>")
    if sys.argv[1] == "--serve":
        host(Path(sys.argv[2]).resolve(strict=True))
    else:
        old, new = [Path(s).resolve(strict=True) for s in sys.argv[1:]]
        sys.path.insert(0, str(new / "apps/server/scripts"))
        print(json.dumps(run(old, new)))
