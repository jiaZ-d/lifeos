"""Mobile and desktop checks for explicit planning decisions. Only disposable account data."""
import argparse
import tempfile
import zipfile
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from browser_e2e import isolated_server


def exercise(page, base, screens):
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.set_default_timeout(10000)
    page.set_viewport_size({"width": 390, "height": 844})

    def btn(name):
        return page.get_by_role("button", name=name, exact=True)

    def nav(name):
        page.get_by_role("link", name=name, exact=True).click()

    def shot(name):
        overflow = page.evaluate("""() => [document.documentElement, ...document.querySelectorAll(
            '.modal-card,.plan-scroll,.form-stack,.review-columns,.weekly-focus,.receipt,.focus-edit'
        )].filter(e => e.clientWidth > 0 && e.scrollWidth > e.clientWidth+2).map(e=>[e.className,e.scrollWidth,e.clientWidth])""")
        assert not overflow, (name, overflow)
        if screens:
            page.screenshot(path=str(screens / (name + ".png")))

    page.goto(base)
    btn("注册新用户").click()
    page.locator("[autocomplete=username]").fill("decision-check")
    page.locator("[type=password]").fill("LifeOS-test123")
    btn("注册并登录").click()
    btn("选定本周成果").click()
    page.get_by_label("这周要交付什么？").fill("提交图书借阅统计报告")
    expect(page.get_by_label("今天先做哪一步？")).to_have_count(0)
    page.get_by_label("同时设为今日重点", exact=True).check()
    page.get_by_label("今天先做哪一步？").fill("核对表格中的重复书目")
    page.get_by_label("预计分钟", exact=True).fill("30")
    shot("focus-new")
    btn("设为今日重点").click()
    expect(page.locator(".action-item")).to_have_count(1)
    page.reload()
    expect(page.locator(".action-item")).to_contain_text("今日重点")
    shot("focus-mobile")
    page.locator(".action-item input").click()
    expect(page.locator(".action-item.done")).to_have_count(1)
    btn("记用时").click()
    page.get_by_label("实际用时（分钟）").fill("26")
    btn("保存用时").click()
    expect(btn("实际 26 分钟")).to_be_visible()
    expect(btn("确认本周成果")).to_be_visible()
    btn("确认本周成果").click()
    page.get_by_label("交付了什么？").fill("已提交借阅报告，清单存入资料库。")
    btn("确认交付").click()
    nav("查看本周回顾 →")
    expect(page.locator(".week-delivery")).to_contain_text("清单存入资料库")
    expect(page.locator(".week-delivery")).to_contain_text("原估 30 分钟，实际 26 分钟")
    shot("weekly-delivery")
    print("PASS 390px no-model setup, chosen action, independent weekly delivery and reload", flush=True)

    btn("菜单").click()
    nav("目标")
    goal = "完成借阅报告初稿"
    page.get_by_label("目标名称").fill(goal)
    btn("添加目标").click()
    btn(f"「{goal}」的更多操作").click()
    page.get_by_role("menuitem", name="AI 拆解计划").click()
    dialog = page.get_by_role("dialog")
    btn("使用本地模板").click()
    expect(btn("确认添加")).to_be_enabled()
    shot("preview-390")
    dialog.get_by_role("button", name="取消").click()
    expect(page.locator(".task-tree > .task-node")).to_have_count(0)
    btn(f"「{goal}」的更多操作").click()
    page.get_by_role("menuitem", name="AI 拆解计划").click()
    btn("使用本地模板").click()
    page.get_by_label("选择第 2 项").uncheck()
    page.get_by_label("第 1 项标题").fill("整理一份借阅明细")
    page.get_by_label("第 1 项小时").fill("0.5")
    page.set_viewport_size({"width": 320, "height": 640})
    shot("preview-320")
    btn("确认添加").click()
    expect(page.locator(".task-tree > .task-node")).to_have_count(2)
    expect(page.locator(".task-tree")).to_contain_text("整理一份借阅明细")
    btn("开始").first.click()
    expect(page.locator(".task-tree")).to_contain_text("进行中")
    page.reload()
    btn("拆解记录").click()
    page.locator(".receipt summary").first.click()
    expect(dialog).to_contain_text("原提案")
    expect(dialog).to_contain_text("未选")
    btn("撤销这次拆解").click()
    shot("history-320")
    btn("确认撤销").click()
    expect(dialog).to_contain_text("任务已开始或完成")
    expect(dialog).to_contain_text("撤销了 1 条")
    dialog.get_by_role("button", name="关闭").click()
    page.get_by_role("button", name=goal, exact=False).first.click()
    expect(page.locator(".task-tree > .task-node")).to_have_count(1)
    print("PASS preview cancel, mobile selection and edits, retained started task, receipt after reload", flush=True)

    token = page.evaluate("localStorage.getItem('lifeos_token')")
    headers = {"Authorization": "Bearer " + token}
    goal_id = page.request.get(base + "/api/goals", headers=headers).json()[0]["id"]
    for content, enabled in [("本次供复盘参考", True), ("允许但这次未选", True), ("不允许发送", False)]:
        response = page.request.post(base + "/api/entries", headers=headers, data={
            "categories": ["study"], "goal_id": goal_id, "ai_allowed": enabled, "content": content})
        assert response.ok, response.status
    btn("进度复盘").click()
    page.locator(".review-proof summary").click()
    expect(page.locator(".review-proof")).to_contain_text("缺少上周同日快照")
    page.locator(".review-scope summary").click()
    expect(page.locator(".review-scope")).not_to_contain_text("不允许发送")
    page.get_by_label("本次供复盘参考").check()
    shot("evidence-320")
    with page.expect_response("**/review?ai=true") as received:
        btn("AI 调整建议").click()
    assert received.value.ok
    expect(page.get_by_role("link", name="引用 1", exact=False)).to_be_visible()
    shot("citations-320")
    page.set_viewport_size({"width": 1280, "height": 900})
    shot("evidence-desktop")
    page.get_by_role("link", name="引用 1", exact=False).click()
    expect(page.locator(".page-content")).to_contain_text("本次供复盘参考")
    assert not errors, errors
    print("PASS selected sources, verified citation, open original, responsive widths 320/390/1280", flush=True)


def adjust_and_time(page, base, screens):
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.set_default_timeout(10000)
    page.set_viewport_size({"width": 390, "height": 844})

    def button(name):
        return page.get_by_role("button", name=name, exact=True)

    def shot(name):
        assert page.evaluate("""() => [document.documentElement, ...document.querySelectorAll(
            '.modal-card,.plan-scroll,.focus-clock,.today-controls,.adjust-row'
        )].every(e => e.scrollWidth <= e.clientWidth + 2)"""), name
        if screens:
            page.screenshot(path=str(screens / (name + ".png")))

    page.goto(base)
    button("注册新用户").click()
    page.locator("[autocomplete=username]").fill("adjustment-check")
    page.locator("[type=password]").fill("LifeOS-test123")
    button("注册并登录").click()
    page.get_by_label("待办名称").wait_for()
    token = page.evaluate("localStorage.getItem('lifeos_token')")
    headers = {"Authorization": "Bearer " + token}
    for title, minutes in [("整理借阅表", 15), ("查重", 30), ("提交清单", 15), ("归档笔记", 30)]:
        r = page.request.post(base + "/api/actions", headers=headers, data={"title": title, "minutes": minutes})
        assert r.ok, r.status
    page.reload()
    expect(page.locator(".action-item")).to_have_count(4)
    button("重新安排").click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_label("明天共可用几分钟？").fill("30")
    button("45 分").click()
    expect(dialog).to_contain_text("明天还差 15 分钟")
    expect(button("确认调整")).to_be_disabled()
    dialog.get_by_label("明天共可用几分钟？").fill("75")
    expect(dialog).to_contain_text("把 2 条待办移到")
    expect(button("确认调整")).to_be_enabled()
    shot("schedule-45")
    page.locator(".adjust-row summary", has_text="归档笔记").click()
    priority = dialog.locator(".adjust-row[open]").get_by_label("优先保留")
    priority.check()
    expect(page.locator(".adjust-row summary", has_text="归档笔记")).to_contain_text("保留 · 30 分")
    priority.uncheck()
    expect(page.locator(".adjust-row summary", has_text="归档笔记")).to_contain_text("顺延 · 30 分")
    page.set_viewport_size({"width": 320, "height": 640})
    shot("schedule-options")
    button("确认调整").click()
    expect(page.locator(".action-item")).to_have_count(2)
    expect(page.locator(".action-item").nth(1)).to_contain_text("查重")
    page.reload()
    button("调整记录").click()
    page.locator(".receipt summary").first.click()
    expect(dialog).to_contain_text("共 4 条，顺延 2 条")
    button("撤销这次调整").click()
    button("确认撤销").click()
    expect(dialog).to_contain_text("撤销了 2 条")
    dialog.get_by_role("button", name="关闭").click()
    expect(page.locator(".action-item")).to_have_count(4)
    print("PASS 90 to 45, insufficient capacity, priority, commit, history and undo after reload", flush=True)

    page.set_viewport_size({"width": 390, "height": 844})
    button("开始计时 · 查重").click()
    button("暂停").click()
    expect(button("继续计时")).to_be_visible()
    page.reload()
    button("继续计时").click()
    expect(button("暂停")).to_be_visible()
    shot("timer-390")
    button("结束计时").click()
    dialog.get_by_label("实际用时（分钟）").fill("28")
    button("取消").click()
    expect(button("继续计时")).to_be_visible()
    button("结束计时").click()
    dialog.get_by_label("实际用时（分钟）").fill("28")
    button("记录用时并完成").click()
    expect(button("实际 28 分钟")).to_be_visible()
    expect(page.locator(".focus-clock")).to_have_count(0)
    button("开始计时 · 归档笔记").click()
    button("放弃计时").click()
    button("确认放弃").click()
    expect(page.locator(".focus-clock")).to_have_count(0)
    page.reload()
    expect(button("实际 28 分钟")).to_be_visible()
    expect(page.locator(".action-item.done")).to_have_count(1)
    assert not errors, errors
    print("PASS timer pause, reload, resume, cancel finish, edit actual time, discard and persist", flush=True)


def portable_and_offline(page, base, screens):
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.set_default_timeout(10000)
    page.set_viewport_size({"width": 390, "height": 844})

    def button(name):
        return page.get_by_role("button", name=name, exact=True)

    def sign_in(user, register=True):
        if register:
            button("注册新用户").click()
        page.locator("[autocomplete=username]").fill(user)
        page.locator("[type=password]").fill("LifeOS-test123")
        button("注册并登录" if register else "登录").click()
        page.get_by_label("待办名称").wait_for()

    def shot(name):
        assert page.evaluate("""() => [document.documentElement, ...document.querySelectorAll(
            '.modal-card,.inbox-items,.inbox-item,.form-stack'
        )].every(e => e.scrollWidth <= e.clientWidth + 2)"""), name
        if screens:
            page.screenshot(path=str(screens / (name + ".png")))

    page.goto(base)
    sign_in("offline-check")
    page.wait_for_function("!!navigator.serviceWorker.controller")
    account = {"Authorization": "Bearer " + page.evaluate("localStorage.getItem('lifeos_token')")}
    text = "报告请补上馆藏总数"
    page.context.set_offline(True)
    try:
        page.reload(wait_until="domcontentloaded")
        page.get_by_label("离线暂存内容").fill(text)
        button("暂存本机").click()
        expect(page.get_by_text("已暂存。", exact=False)).to_be_visible()
        page.reload(wait_until="domcontentloaded")
        expect(page.get_by_label("离线暂存内容")).to_have_value("")
        expect(page.locator("body")).not_to_contain_text(text)
        shot("offline-390")
    finally:
        page.context.set_offline(False)
    button("重试").click()
    expect(page.locator(".inbox-items summary")).to_contain_text("1 条待整理")
    assert not page.request.get(base + "/api/entries", headers=account).json()
    assert not page.request.get(base + "/api/actions", headers=account).json()
    print("PASS first offline reload, write-only inbox, reconnect without automatic writes", flush=True)

    goal = page.request.post(base + "/api/goals", headers=account, data={"title": "完成清单"}).json()
    domain = page.request.post(base + "/api/knowledge/domains", headers=account, data={"name": "图书"}).json()
    folder = page.request.post(base + f"/api/knowledge/domains/{domain['id']}/folders",
                               headers=account, data={"name": "统计"}).json()
    page.reload()
    button("收件箱").click()
    expect(page.locator(".inbox-items")).to_contain_text(text)
    button("整理").click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_label("关联目标").select_option(str(goal["id"]))
    shot("inbox-390")

    def lose_response(route):
        response = route.fetch()
        assert response.ok
        route.fulfill(status=503, json={"detail": "模拟响应丢失"})

    page.route("**/api/inbox/confirm", lose_response, times=1)
    button("确认保存为记录").click()
    expect(dialog.get_by_role("alert")).to_contain_text("模拟响应丢失")
    expect(page.locator(".inbox-items summary")).to_contain_text("1 条待整理")
    button("确认保存为记录").click()
    expect(page.get_by_text("上次已保存为记录。")).to_be_visible()
    expect(page.locator(".inbox-items")).to_have_count(0)
    records = page.request.get(base + "/api/entries", headers=account).json()
    assert len(records) == 1 and not records[0]["ai_allowed"] and records[0]["goal_id"] == goal["id"]
    print("PASS response lost after commit, same confirmation saved one ordinary record with AI off", flush=True)

    for kind, title, label in [("note", "解读借阅清单", "笔记"), ("action", "补录馆藏", "待办")]:
        button("收件箱").click()
        page.get_by_label("收件箱内容").fill(title)
        button("暂存本机").click()
        button("整理").click()
        dialog.get_by_label("保存为").select_option(kind)
        dialog.get_by_label("关联目标").select_option(str(goal["id"]))
        if kind == "note":
            dialog.get_by_label("笔记本").select_option(str(folder["id"]))
        else:
            dialog.get_by_label("预计分钟").fill("35")
        button(f"确认保存为{label}").click()
        expect(page.get_by_text(f"已保存为{label}。", exact=True)).to_be_visible()
        expect(page.locator(".inbox-items")).to_have_count(0)
    expect(page.locator(".action-item")).to_contain_text("补录馆藏")
    page.set_viewport_size({"width": 1280, "height": 900})
    page.get_by_role("link", name="目标", exact=True).click()
    button("关联资料").click()
    with page.expect_download() as received:
        button("导出目标资料").click()
    assert received.value.suggested_filename == f"LifeOS-goal-{goal['id']}.zip"
    with zipfile.ZipFile(received.value.path()) as package:
        assert package.testzip() is None
        files = {name: package.read(name).decode("utf-8-sig") for name in package.namelist()}
        assert "完成清单" in files["目标.md"] and "补录馆藏" in files["待办.csv"]
        assert any(name.startswith("记录/") and text in doc for name, doc in files.items())
        assert any(name.startswith("笔记/") and "解读借阅清单" in doc for name, doc in files.items())
    assert page.evaluate(r"""async () => {
      const keys = await Promise.all((await caches.keys()).map(async key => (await caches.open(key)).keys()))
      return keys.flat().every(req => /^\/(?:$|assets\/|vditor\/)/.test(new URL(req.url).pathname))
    }""")
    print("PASS file to note and action, browser export and unzip, no API payload in caches", flush=True)

    page.get_by_role("link", name="今日", exact=True).click()
    button("收件箱").click()
    page.get_by_label("收件箱内容").fill("仅原账户待整理")
    button("暂存本机").click()
    expect(page.locator(".inbox-items summary")).to_contain_text("1 条待整理")
    other_tab = page.context.new_page()
    other_tab.goto(base)
    expect(other_tab.locator(".inbox-items summary")).to_contain_text("1 条待整理")
    button("退出登录").click()
    other_tab.wait_for_url(base + "/login")
    assert not other_tab.evaluate("sessionStorage.getItem('lifeos:verified-tab')")
    other_tab.close()
    sign_in("offline-other")
    button("收件箱").click()
    expect(page.locator(".inbox-items")).to_have_count(0)
    expect(page.locator("body")).not_to_contain_text("仅原账户待整理")
    button("退出登录").click()
    sign_in("offline-check", register=False)
    button("收件箱").click()
    expect(page.locator(".inbox-items")).to_contain_text("仅原账户待整理")
    page.once("dialog", lambda confirmation: confirmation.accept())
    button("删除暂存").click()
    expect(page.locator(".inbox-items")).to_have_count(0)
    assert not errors, errors
    print("PASS tab logout clears session, account-scoped staged item, return and discard", flush=True)


def run(screens):
    with tempfile.TemporaryDirectory(prefix="lifeos-decisions-") as temp:
        with isolated_server(Path(temp).resolve()) as base, sync_playwright() as pw:
            from app.services import llm
            calls = []

            async def respond(messages, force_json):
                calls.append(messages[1]["content"])
                return '{"action":"整理清单","references":["R1"]}'

            with patch.object(llm, "_call_glm", respond):
                browser = pw.chromium.launch(channel="chrome")
                try:
                    exercise(browser.new_page(), base, screens)
                    adjust_and_time(browser.new_page(), base, screens)
                    portable_and_offline(browser.new_context().new_page(), base, screens)
                finally:
                    browser.close()
            assert len(calls) == 1 and "本次供复盘参考" in calls[0]
            assert not any(word in calls[0] for word in ["不允许发送", "允许但这次未选"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--screens", type=Path, help="Optional directory for synthetic screenshots")
    args = parser.parse_args()
    if args.screens:
        args.screens.mkdir(parents=True, exist_ok=True)
    run(args.screens)
