"""Run after a web build with Chrome and Playwright. Offline unless --live is given.

For --live set LIFEOS_TEST_LLM_CONFIG to the existing LLM JSON file. Only
synthetic inputs go to the model. No settings, data or browser profiles are reused.
"""
import argparse
import json
import multiprocessing
import os
import sys
from contextlib import chdir, contextmanager
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from browser_e2e import browser_scratch, isolated_server
from browser_ui import button, link, register

USER = "projection-check"
OUTCOME = "提交一页校对记录"


def reboot(root, channel):
    # Fresh interpreter, fresh app modules, same SQLite file. The shared
    # harness installs a new copy of the app and web build on every start.
    with channel, isolated_server(root) as base:
        channel.send(base)
        channel.poll(None)


@contextmanager
def restarted_server(root):
    # Avoid inheriting a stale import path while the app files are absent.
    sys.path.remove(str(root / "apps/server"))
    (root / "apps").rename(root / "previous-apps")
    ctx = multiprocessing.get_context("spawn")
    parent, child = ctx.Pipe()
    process = ctx.Process(target=reboot, args=(root, child))
    process.start()
    child.close()
    try:
        if not parent.poll(30):
            raise TimeoutError("Isolated server failed to restart")
        yield parent.recv()
    finally:
        parent.close()
        process.join(20)
        if process.is_alive():
            process.terminate()
            process.join()
            raise TimeoutError("Isolated server failed to stop")
        if process.exitcode:
            raise RuntimeError("Isolated server exited unexpectedly")


@contextmanager
def session(browser, base, *, fresh):
    faults = []
    page = browser.new_page(viewport={"width": 1366, "height": 920}, locale="zh-CN",
                            service_workers="block", reduced_motion="reduce")
    page.set_default_timeout(10000)
    page.on("pageerror", lambda e: faults.append(str(e)))
    page.on("request", lambda r: faults.append("external") if not r.url.startswith(
        (base + "/", "blob:", "data:")) else None)
    try:
        if fresh:
            headers = register(page, base, USER)
        else:
            page.goto(base)
            page.locator("[autocomplete=username]").fill(USER)
            page.locator("[type=password]").fill("Synthetic-2026")
            button(page, "登录").click()
            page.get_by_label("待办名称", exact=True).wait_for()
            headers = {"Authorization": "Bearer " + page.evaluate("localStorage.getItem('lifeos_token')")}

        def get(path):
            response = page.request.get(base + "/api/" + path, headers=headers)
            assert response.ok, (path, response.status)
            return response.json()

        yield page, get
        assert not faults, faults
    finally:
        page.close()


def project(page, base, get, config_path):
    from app.services import llm

    page.goto(base + "/projections")
    button(page, "3 年").click()
    page.get_by_label("所在行业", exact=True).fill("出版")
    page.get_by_label("岗位", exact=True).fill("图书编辑")
    expect(page.get_by_label("使用已授权的记录、健康摘要和目标")).not_to_be_checked()
    live = config_path is not None
    config = json.loads(config_path.read_text(encoding="utf-8-sig")) if live else {}
    if live and not config.get("api_key"):
        raise RuntimeError("Missing test model credentials")
    call, completed = llm._call_glm, 0

    async def checked(messages, force_json):
        nonlocal completed
        response = await call(messages, force_json)
        completed += 1
        return response

    timeout = 210000 if live else 15000
    with patch.object(llm, "load_llm_config", lambda: config), patch.object(llm, "_call_glm", checked), \
            page.expect_response(base + "/api/projections", timeout=timeout) as report, \
            page.expect_response("**/suggest-goals", timeout=timeout * 2) as suggested:
        button(page, "生成 3 年推演").click()
    assert report.value.ok and suggested.value.ok
    result, choices = report.value.json(), suggested.value.json()
    assert suggested.value.url == f"{base}/api/projections/{result['id']}/suggest-goals"
    assert result["degraded"] is (not live) and choices["degraded"] is (not live)
    assert completed >= 2 if live else completed == 0
    assert result["horizon_years"] == 3 and result["cold_start"]
    assert result["report"]["confidence"] == "low"
    assert result["report"]["maintained"] and result["report"]["improved"]
    options = choices["suggestions"]
    assert options and (not live or len(options) == 3)
    assert not get("goals")
    with page.expect_response(base + "/api/projections/apply-suggestion") as saved:
        button(page, "采纳为目标").first.click()
    assert saved.value.ok and not saved.value.request.post_data_json.get("with_tasks", False)
    adopted = saved.value.json()
    assert adopted["tasks_created"] == 0 and adopted["goal"]["title"] == options[0]["title"]
    print("PASS projection, automatic suggestions and explicit adoption of one goal, model responses:", completed)
    return result, options, adopted["goal"]["id"]


def choose_priorities(page, gid):
    link(page, "已创建 · 查看目标 →").click()
    panel = page.get_by_role("region", name="目标优先建议")
    dialog = page.get_by_role("dialog")
    button(panel, "本月").click()
    button(panel, "选择本月重点").click()
    dialog.get_by_label("优先推进的目标").select_option(str(gid))
    button(dialog, "保存本月重点").click()
    expect(page.locator(f"#goal-{gid}")).to_contain_text("本月重点")
    button(panel, "本周").click()
    button(panel, "设为本周成果").click()
    dialog.get_by_label("这周要交付什么？").fill(OUTCOME)
    expect(dialog.get_by_label("今天先做哪一步？")).to_have_count(0)
    button(dialog, "保存本周成果").click()
    expect(dialog).to_have_count(0)
    expect(panel.locator(".priority-focus")).to_contain_text(OUTCOME)


def verify(get, result, options, gid):
    archive, = get("projections")
    assert archive["id"] == result["id"] and archive["report"] == result["report"]
    assert archive["suggestions"] == options and archive["input"]["use_personal_data"] is False
    state = get("goals/workspace?priorities=true")
    goal, = state["goals"]
    assert goal["id"] == gid and goal["title"] == options[0]["title"]
    assert goal["priority_month"] == state["priorities"]["month"]["start"]
    assert state["priorities"]["week"]["focus"] == {
        "goal_id": gid, "outcome": OUTCOME, "finished": False}
    assert not state["tasks"] and not state["auto_plan_goal_ids"]
    focus = get("today/focus")["intention"]
    assert focus["goal_id"] == gid and focus["action_id"] is None and not focus["steps"]
    assert not get("today")["actions"] and not get("actions/browse")["items"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true")
    live = parser.parse_args().live
    path = os.environ.pop("LIFEOS_TEST_LLM_CONFIG", None)
    if live and not path:
        parser.error("--live requires LIFEOS_TEST_LLM_CONFIG")
    config_path = Path(path).resolve() if live else None
    with browser_scratch(prefix="lifeos-projection-") as temp, sync_playwright() as pw, \
            pw.chromium.launch(channel="chrome") as browser:
        root = Path(temp).resolve()
        with chdir(root), isolated_server(root) as base, session(browser, base, fresh=True) as (page, get):
            result, options, gid = project(page, base, get, config_path)
            choose_priorities(page, gid)
            verify(get, result, options, gid)
            print("PASS monthly priority and weekly outcome without tasks, actions or auto-planning")
        with chdir(root), restarted_server(root) as base, session(browser, base, fresh=False) as (page, get):
            expect(page.locator(".weekly-focus")).to_contain_text(OUTCOME)
            expect(page.locator(".action-item")).to_have_count(0)
            page.goto(base + "/projections")
            link(page, "已创建 · 查看目标 →").click()
            expect(page.locator(f"#goal-{gid}")).to_contain_text("本月重点")
            expect(page.locator(".priority-focus")).to_contain_text(OUTCOME)
            verify(get, result, options, gid)
            print("PASS persisted choices and empty backlog after cold restart and new login")


if __name__ == "__main__":
    main()
