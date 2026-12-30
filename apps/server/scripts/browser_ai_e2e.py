"""Chrome → local API → model → SQLite. Offline by default, --live consumes model quota."""
import argparse
import json
import os
from pathlib import Path
from unittest.mock import patch

from browser_e2e import REPO, browser_scratch, isolated_server
from playwright.sync_api import Page, expect, sync_playwright

BLOCKED = "禁止发往模型的测试样本"
ALLOWED = "借阅表中已核对三处重复记录"


def exercise(page: Page, base: str, live: bool):
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.set_default_timeout(12000)
    timeout = 210000 if live else 15000

    def button(label):
        return page.get_by_role("button", name=label, exact=True)

    def nav(label):
        page.get_by_role("link", name=label, exact=True).click()

    def submit(label, path):
        with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith(path),
                                  timeout=timeout) as result:
            button(label).first.click()
        response = result.value
        assert response.ok, (path, response.status)
        data = response.json()
        if "degraded" in data:
            assert data["degraded"] is (not live), path
        return data

    page.goto(base)
    button("注册新用户").click()
    page.locator("[autocomplete=username]").fill("ai-loop")
    page.locator("[type=password]").fill("Synthetic-test-123")
    button("注册并登录").click()
    page.get_by_label("待办名称").wait_for()
    nav("记录")
    selected_id = None
    for title, allowed in [(BLOCKED, False), (ALLOWED, True)]:
        page.get_by_placeholder("记录内容…").fill(title)
        page.get_by_label("允许 AI 使用").set_checked(allowed)
        result = submit("保存", "/api/entries")
        assert result["ai_allowed"] is allowed
        if allowed:
            selected_id = result["id"]
        expect(page.get_by_placeholder("记录内容…")).to_have_value("")

    nav("目标")
    page.get_by_label("目标名称").fill("完成一份图书借阅统计练习报告")
    goal = submit("添加目标", "/api/goals")
    token = page.evaluate("localStorage.getItem('lifeos_token')")
    link = page.request.put(base + "/api/entries/" + str(selected_id),
                            headers={"Authorization": "Bearer " + token}, data={"goal_id": goal["id"]})
    assert link.ok

    def open_preview(label):
        if label == "AI 拆解计划":
            button(f"「{goal['title']}」的更多操作").click()
            page.get_by_role("menuitem", name=label, exact=True).click()
        else:
            button(label).first.click()

    def preview(label, kind, *, repeat=False):
        open_preview(label)
        data = submit("生成预览", "/api/plans/preview")
        expected = ("cached" if repeat else "ai") if live else "fallback"
        assert data["kind"] == kind and data["origin"] == expected, (kind, data["origin"])
        assert data["items"]
        if repeat:
            assert all(row["duplicate"] for row in data["items"])
            expect(button("确认添加")).to_be_disabled()
            page.get_by_role("dialog").get_by_role("button", name="取消", exact=True).click()
        else:
            expect(button("确认添加")).to_be_enabled()
        return data

    def confirm(draft):
        result = submit("确认添加", "/api/plans/confirm")
        assert result["batch_key"] == draft["batch_key"] and result["created"] == len(draft["items"])
        expect(page.get_by_role("dialog")).to_have_count(0)
        return result

    if not live:
        # A mismatched service returning a legacy draft must never cause an apply.
        page.route("**/api/plans/preview", lambda route: route.fulfill(
            json={"tasks": [{"title": "旧版草稿"}], "degraded": True, "cached": False}), times=1)
        open_preview("AI 拆解计划")
        button("生成预览").click()
        page.get_by_text("服务版本不匹配，未保存", exact=False).wait_for()
        page.get_by_role("dialog").get_by_role("button", name="取消", exact=True).click()
        expect(page.locator(".task-tree > .task-node")).to_have_count(0)

    # Lose a successful response, then send a different selection with the same ticket.
    committed = []

    def lose_response(route):
        response = route.fetch(timeout=timeout)
        assert response.ok
        committed.append(response.json())
        route.fulfill(status=503, json={"detail": "模拟保存后响应丢失"})

    draft = preview("AI 拆解计划", "year")
    page.route("**/api/plans/confirm", lose_response, times=1)
    button("确认添加").click()
    page.get_by_text("模拟保存后响应丢失", exact=False).wait_for(timeout=timeout)
    first = committed[0]
    assert first["created"] == len(draft["items"]) > 0
    page.get_by_label("第 1 项标题").fill("网络中断后改名的重试")
    retry = confirm(draft)
    assert retry["replayed"] and retry["selected"] == first["selected"]
    expect(page.locator(".task-tree > .task-node")).to_have_count(first["created"])
    page.get_by_text("本批已处理", exact=False).wait_for()
    preview("AI 拆解计划", "year", repeat=True)
    print("PASS lost response, edited retry and cache,", first["created"], "unique annual tasks", flush=True)

    monthly = confirm(preview("拆解为月度规划", "month"))
    assert monthly["created"] > 0
    preview("拆解为月度规划", "month", repeat=True)
    weekly = confirm(preview("拆解为周任务", "week"))
    nav("看板")
    expect(page.locator(".kcard")).to_have_count(weekly["created"])
    actions = preview("AI 拆解待办", "action")
    choices = page.get_by_role("dialog").get_by_role("checkbox")
    expect(choices).to_have_count(len(actions["items"]))
    expect(choices.first).to_be_checked()
    for i in range(1, len(actions["items"])):
        expect(choices.nth(i)).not_to_be_checked()
        choices.nth(i).check()
    first = confirm(actions)
    expect(page.locator(".notice")).to_contain_text(f'新增 {first["created"]} 条今日待办')
    preview("AI 拆解待办", "action", repeat=True)
    print("PASS monthly, weekly, board,", first["created"], "unique actions and retry feedback", flush=True)

    nav("今日")
    for item in actions["items"]:
        expect(page.locator(".action-item .title").get_by_text(item["title"], exact=True)).to_have_count(1)
    page.locator(".action-item .title").get_by_text(actions["items"][0]["title"], exact=True).click()
    expect(page.locator(".action-item.done")).to_have_count(1)
    button("记用时").click()
    page.get_by_label("实际用时（分钟）").fill("28")
    button("保存用时").click()
    button("实际 28 分钟").wait_for()
    daily = submit("AI 生成", "/api/llm/daily-summary")
    assert daily["ai_generated"] is live and BLOCKED not in daily["summary"] and "借阅" in daily["summary"]
    summary = page.locator(".today-aside .md").first
    expect(summary).to_contain_text("借阅")
    before = summary.inner_text()
    page.reload()
    expect(summary).to_have_text(before)
    button("实际 28 分钟").wait_for()
    print("PASS complete, actual time, summary, source and persisted reload", flush=True)

    nav("目标")
    button("进度复盘").click()
    expect(page.locator(".review-action")).to_be_visible()
    if page.get_by_role("button", name="沿用待办", exact=True).count():
        button("新增一步").click()
    page.locator(".review-scope summary").click()
    page.get_by_label(ALLOWED).check()
    review = submit("AI 调整建议", "/review?ai=true")
    assert review["selected_ids"] == [selected_id]
    assert set(review["cited_ids"]) <= {selected_id}
    assert review["evidence"]["facts"]["actual_minutes"] == 28
    assert review["source"] == ("ai" if live else "local")
    expect(page.get_by_label("复盘建议")).to_have_value(review["suggestion"])
    submit("采纳并加入今日", "/review/decision")
    page.get_by_role("link", name="查看今日待办 →").click()
    page.reload()
    origin = page.locator(".action-item", has=page.get_by_role("link", name="来自复盘"))
    expect(origin).to_have_count(1)
    expect(origin.locator(".title")).to_have_text(review["suggestion"])
    assert not errors, errors
    print("PASS review, consent, one accepted action and reload", flush=True)


def run(live):
    cfg = {}
    config_path = os.environ.pop("LIFEOS_TEST_LLM_CONFIG", None)
    if live:
        config_path = Path(config_path or REPO / "config/llm_config.json")
        cfg = json.loads(config_path.read_text(encoding="utf-8"))
        if not cfg.get("api_key"):
            raise RuntimeError("Configure a model key before running --live.")
    with browser_scratch(prefix="lifeos-browser-") as temp:
        with isolated_server(Path(temp).resolve()) as base, sync_playwright() as pw:
            from app.services import llm

            call = llm._call_glm
            inputs = []

            async def checked(messages, force_json):
                prompt = messages[1]["content"]
                inputs.append(prompt)
                if BLOCKED in prompt:
                    raise llm.LLMUnavailable("Denied test content blocked before network access.")
                return await call(messages, force_json)

            # Only the provider adapter sees the in-memory configuration. No key in the test server's settings.
            with patch.object(llm, "load_llm_config", lambda: cfg), patch.object(llm, "_call_glm", checked):
                browser = pw.chromium.launch(channel="chrome")
                try:
                    exercise(browser.new_page(), base, live)
                finally:
                    browser.close()
            assert not any(BLOCKED in p for p in inputs)
            assert any(ALLOWED in p and '"records":' in p for p in inputs)
            assert not any(ALLOWED in p for p in inputs[:4])
            print("PASS authorized scope,", "real model" if live else "offline templates",
                  "adapter calls:", len(inputs))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Read the configured provider in memory and consume quota.")
    run(parser.parse_args().live)
