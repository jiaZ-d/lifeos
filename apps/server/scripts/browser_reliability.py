"""v2.5 and v2.6 regression journeys in disposable Chrome profiles. No production data or AI keys."""
import argparse
import datetime as dt
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from browser_e2e import browser_scratch, isolated_server


def run(browser, url, screens):
    errors = []
    today = dt.date.today()

    def button(name):
        return page.get_by_role("button", name=name, exact=True)

    def label(name):
        return page.get_by_label(name, exact=True)

    def api(method, path, data=None):
        result = page.request.fetch(url + "/api/" + path, method=method, headers=headers, data=data)
        assert result.ok, (path, result.status, result.text()[:160])
        return result.json() if result.body() else None

    def post(path, data=None):
        return api("POST", path, data)

    def actions():
        return api("GET", "actions/browse")["items"]

    def account(name):
        nonlocal page, dialog, headers
        if page:
            page.wait_for_load_state('networkidle')
            page.context.close()
        page = browser.new_page(viewport={"width": 360, "height": 740}, locale="zh-CN", service_workers="block")
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.set_default_timeout(8000)
        page.goto(url)
        button("注册新用户").click()
        page.locator("[autocomplete=username]").fill(name)
        page.locator("[type=password]").fill("LifeOS-test123")
        button("注册并登录").click()
        label("待办名称").wait_for()
        dialog = page.get_by_role("dialog")
        headers = {"Authorization": "Bearer " + page.evaluate("localStorage.getItem('lifeos_token')")}

    def check_widths():
        for width in (320, 390, 1280, 360):
            page.set_viewport_size({"width": width, "height": 740})
            page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
            overflow = page.evaluate("""() => [document.documentElement,
                ...document.querySelectorAll('[role=dialog], .plan-scroll, .cmd-list')].some(
                  e => e.scrollWidth > e.clientWidth + 1)""")
            assert not overflow, (page.url, width)

    def shot(name):
        if screens:
            screens.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(screens / (name + ".png")), animations="disabled")

    def lose_after_commit(route):
        saved = route.fetch()
        assert saved.ok
        route.fulfill(status=503, json={"detail": "响应中断，请再试一次"})

    def find(text):
        page.keyboard.press("Control+k")
        label("全局搜索关键词").fill(text)
        page.locator(".cmd-item", has_text="核对后添加").wait_for()

    page = dialog = headers = None
    account("timer-retry")
    aid = post("actions", {"title": "核对计时重试", "minutes": 15})["id"]
    page.reload()
    button("开始计时 · 核对计时重试").click()
    clock = page.get_by_role("region", name="专注计时")
    pause_url = url + "/api/today/timer/pause"
    today_url = url + "/api/today"
    # A failed refresh must keep the timer and retry action on screen.
    for fail_refresh in (False, True):
        page.route(pause_url, lambda r: r.fulfill(status=503, json={"detail": "暂停计时暂时失败"}), times=1)
        button("结束计时").click()
        expect(clock.get_by_role("alert")).to_contain_text("暂停计时暂时失败")
        if fail_refresh:
            page.route(today_url, lambda r: r.fulfill(status=503, json={"detail": "刷新计时暂时失败"}), times=1)
            button("刷新计时").click()
            expect(clock.get_by_role("alert")).to_contain_text("刷新计时暂时失败")
            expect(clock.get_by_role("alert")).not_to_contain_text("暂停计时暂时失败")
            expect(clock).to_contain_text("计时中")
        with page.expect_response(today_url) as refresh:
            button("刷新计时").click()
        assert refresh.value.request.method == "GET" and refresh.value.ok
        expect(clock).to_contain_text("计时中")
        expect(clock.get_by_role("alert")).to_have_count(0)
        expect(button("刷新计时")).to_have_count(0)
        assert not api("GET", f"actions/{aid}/sessions")["items"]
    button("结束计时").click()
    label("实际用时（分钟）").fill("7")
    button("记录用时并完成").click()
    expect(dialog).to_have_count(0)
    expect(clock).to_have_count(0)
    history = api("GET", f"actions/{aid}/sessions")
    assert [s["minutes"] for s in history["items"]] == [7] and history["total"] == 7
    assert api("GET", "today/timer") is None
    assert [(item["id"], item["status"]) for item in actions()] == [(aid, "done")]
    print("PASS timer retry clears stale alert, survives failed refresh and records exactly one session")

    account("retry-demo")
    page.route("**/api/llm/daily-summary", lambda r: r.fulfill(status=503, json={"detail": "模拟读取失败"}))
    page.reload()
    button("重试小结").wait_for()
    page.route("**/api/actions", lose_after_commit, times=1)
    label("待办名称").fill("核对会议纪要")
    button("添加待办").click()
    page.get_by_text("响应中断", exact=False).wait_for()
    assert len(actions()) == 1
    expect(label("待办名称")).to_have_value("核对会议纪要")
    button("添加待办").click()
    expect(page.locator(".action-item")).to_have_count(1)
    expect(label("待办名称")).to_have_value("")
    assert len(actions()) == 1
    page.unroute("**/api/llm/daily-summary")
    button("重试小结").click()
    expect(button("重试小结")).to_have_count(0)
    print("PASS isolated summary failure and lost response after real write, retry adds nothing")

    # Searching on the board must never open today's lazy-planning endpoint.
    page.goto(url + "/board")
    page.locator(".kanban").wait_for()
    goal = post("goals", {"title": "完成阅读报告"})
    post("tasks", {"granularity": "week", "title": "起草", "goal_id": goal["id"]})
    future = str(today + dt.timedelta(days=4))
    title = "复核附录中的三处引用"
    action = post("actions", {"date": future, "title": title, "minutes": 60})
    before = actions()
    find(title)
    expect(page.locator(".cmd-list")).to_contain_text(future)
    check_widths()
    shot("search")
    assert actions() == before
    page.keyboard.press("Enter")
    expect(page.locator(".agenda-item")).to_contain_text(title)
    assert actions() == before
    button("编辑待办 · " + title).click()
    label("待办名称").fill("复核附录引文")
    label("预计分钟数").fill("15")
    new_date = str(today + dt.timedelta(days=2))
    dialog.locator("input[type=date]").fill(new_date)
    button("保存修改").click()
    expect(page.locator(".agenda-item")).to_contain_text(new_date)
    expect(page.locator(".agenda-item")).to_contain_text("原计划 " + future)
    check_widths()
    updated = next(row for row in actions() if row["id"] == action["id"])
    assert (updated["title"], updated["minutes"], updated["date"], updated["original_minutes"]) == (
        "复核附录引文", 15, new_date, 60)
    button("查看全部安排").click()
    expect(page.locator(".agenda-item")).to_have_count(2)
    button("明起 7 天").click()
    expect(page.locator(".agenda-item")).to_have_count(1)
    check_widths()
    find("新建另一条特别的待办")
    page.keyboard.press("Enter")
    button("确认添加").wait_for()
    assert len(actions()) == 2
    button("取消").click()
    button("关闭").click()
    assert len(actions()) == 2
    print("PASS read-only keyboard search, future action edit and history, cancel before creation")

    find("完成阅读报告")
    expect(page.locator(".cmd-item.active")).to_contain_text("目标 · 完成阅读报告")
    page.keyboard.press("Enter")
    card = page.locator(".goal-selected")
    expect(card).to_contain_text("起草")
    card.get_by_role("button", name="AI 拆解待办", exact=True).wait_for()
    button("「完成阅读报告」的更多操作").click()
    page.get_by_role("menuitem", name="编辑目标").click()
    dialog.get_by_label("目标名称", exact=True).fill("提交阅读报告")
    label("修改目标截止日期").fill(future)
    button("保存目标").click()
    expect(card).to_contain_text(future)
    button("「提交阅读报告」的更多操作").click()
    page.get_by_role("menuitem", name="暂停目标").click()
    dialog.get_by_role("button", name="暂停目标").click()
    expect(card).to_contain_text("已暂停")
    assert not api("GET", "today/plan-preview")["items"]
    button("「提交阅读报告」的更多操作").click()
    page.get_by_role("menuitem", name="恢复目标").click()
    expect(card).not_to_contain_text("已暂停")
    check_widths()
    assert api("GET", "today/plan-preview")["items"] and len(actions()) == 2
    print("PASS goal search, leaf task, edit, pause excludes schedule and resume preserves bookings")

    parent = post("tasks", {"title": "梳理提纲", "granularity": "month", "goal_id": goal["id"]})
    page.get_by_role("link", name="在看板查看相关任务 →").click()
    expect(label("按目标筛选")).to_have_value(str(goal["id"]))
    button("新建周任务").click()
    expect(dialog.get_by_label("关联目标")).to_have_value(str(goal["id"]))
    dialog.get_by_label("标题", exact=True).fill("收集三条证据")
    label("上级任务").select_option(str(parent["id"]))
    button("添加").click()
    expect(page.locator(".kcard", has_text="收集三条证据")).to_contain_text("梳理提纲")
    check_widths()
    print("PASS board goal filter and create under an existing monthly plan")

    account("plan-demo")
    goal = post("goals", {"title": "提交本月读书报告"})
    for name in ("写出初稿", "核对引文"):
        post("tasks", {"granularity": "week", "title": name, "goal_id": goal["id"]})
    page.reload()
    button("从计划挑选").click()
    label("第 1 项标题").fill("写出开头两段")
    label("第 1 项分钟").fill("15")
    choices = dialog.get_by_role("checkbox")
    expect(choices.first).to_be_checked()
    expect(choices.nth(1)).not_to_be_checked()
    choices.nth(1).check()
    expect(label("第 2 项标题")).to_be_enabled()
    choices.nth(1).uncheck()
    assert not actions()
    check_widths()
    shot("schedule")
    page.route("**/api/today/plan-preview/confirm", lose_after_commit, times=1)
    button("确认加入今日").click()
    button("重试本批").wait_for()
    expect(label("第 1 项分钟")).to_be_disabled()
    button("重试本批").click()
    expect(page.locator(".action-item")).to_have_count(1)
    page.reload()
    expect(page.locator(".action-item")).to_have_count(1)
    expect(page.locator(".action-item")).to_contain_text("写出开头两段")
    assert len(actions()) == 1 and actions()[0]["minutes"] == 15
    button("调整记录").click()
    dialog.locator("summary").first.click()
    expect(dialog).to_contain_text("未选")
    button("撤销这次添加").click()
    button("确认撤销").click()
    expect(dialog).to_contain_text("撤销了 1 条")
    button("关闭").click()
    page.reload()
    label("待办名称").wait_for()
    assert not actions()
    button("从计划挑选").click()
    label("第 1 项标题").wait_for()
    api("PUT", "today/budget", {"minutes": 30})
    button("确认加入今日").click()
    expect(dialog).to_contain_text("可用时间已变化")
    button("重新预览并重置编辑").click()
    expect(dialog.locator(".proposal-row")).to_have_count(1)
    expect(dialog).to_contain_text("1 项超出剩余预算")
    button("取消").click()
    assert not actions()
    print("PASS daily proposal, selection survives reload and ambiguous retry, undo and changed capacity")

    account("focus-demo")
    button("选定本周成果").click()
    label("这周要交付什么？").fill("提交阅读报告")
    label("同时设为今日重点").check()
    label("今天先做哪一步？").fill("核对表格")
    label("预计分钟").fill("60")
    button("设为今日重点").click()
    expect(page.locator(".action-item")).to_contain_text("今日重点")
    page.reload()
    button("开始专注").wait_for()
    check_widths()
    box = button("开始专注").bounding_box()
    assert 0 <= box["y"] and box["y"] + box["height"] <= 740, box
    print("PASS focus start on first screen at 360 x 740, y =", round(box["y"]))
    shot("today")
    button("开始专注").click()
    button("暂停").click()
    button("继续计时").wait_for()
    button("放弃计时").click()
    button("确认放弃").click()
    button("开始专注").wait_for()
    for cancel in (True, False):
        button("重新安排").click()
        label("明天共可用几分钟？").fill("75")
        button("15 分").click()
        button("修改「核对表格」的时长或日期").click()
        expect(label("预计分钟数")).to_have_value("60")
        label("预计分钟数").fill("15")
        button("取消" if cancel else "保存修改").click()
        expect(dialog).to_have_count(0)
        if cancel:
            assert actions()[0]["minutes"] == 60
    expect(page.locator(".action-item")).to_contain_text("15 分钟")
    assert len(actions()) == 1 and actions()[0]["original_minutes"] == 60
    print("PASS direct timer, adjustment from 60 to 15, cancel does not change estimate")

    account("reports-demo")
    page.goto(url + "/records")
    allow = label("允许 AI 使用")
    expect(allow).not_to_be_checked()
    allow.check()
    label("私密").check()
    expect(allow).to_have_count(0)
    page.get_by_text("私密记录不参与 AI").wait_for()
    label("私密").uncheck()
    expect(allow).not_to_be_checked()
    post("entries", {"categories": ["study"], "content": "本周核对原文三处", "ai_allowed": False})
    page.goto(url + "/timeline")
    button("周").click()
    report = page.locator(".report")
    expect(report).to_contain_text("本期共 1 条记录，当前可用于摘要的有 0 条")
    button("AI 生成").click()
    button("编辑").click()
    content = "本周完成初稿，周一核对引文。"
    label("报告正文").fill(content)
    button("上一期").click()
    expect(report).to_contain_text("本期共 0 条记录")
    button("下一期").click()
    button("继续编辑草稿").click()
    expect(label("报告正文")).to_have_value(content)
    button("保存修改").click()
    expect(report.locator(".report-body")).to_contain_text(content)
    button("AI 重新生成").click()
    button("保留当前版").click()
    page.reload()
    button("周").click()
    expect(report.locator(".report-body")).to_contain_text(content)
    button("AI 重新生成").click()
    button("采用新版本").wait_for()
    check_widths()
    report.locator(".report-candidate").scroll_into_view_if_needed()
    shot("review")
    button("采用新版本").click()
    expect(report.locator(".report-body")).not_to_contain_text(content)
    button("恢复上一版").click()
    button("确认恢复").click()
    expect(report.locator(".report-body")).to_contain_text(content)
    print("PASS opt-in only, period counts, report draft, compare, keep, adopt and restore")
    account("continue-demo")
    button("选定本周成果").click()
    label("这周要交付什么？").fill("提交阅读报告")
    label("同时设为今日重点").check()
    label("今天先做哪一步？").fill("核对附录")
    label("预计分钟").fill("60")
    button("设为今日重点").click()
    button("开始专注").click()
    button("结束计时").click()
    label("实际用时（分钟）").fill("20")
    label("稍后继续，保留未完成状态").check()
    label("下次从哪里继续？").fill("从第 3 页继续核对")
    expect(label("还需几分钟？")).to_have_value("40")
    label("还需几分钟？").fill("15")
    check_widths()
    shot("partial")
    page.route("**/api/actions/*/sessions", lose_after_commit, times=1)
    button("保存这段用时").click()
    expect(dialog).to_contain_text("响应中断")
    button("保存这段用时").click()
    button("继续专注").wait_for()
    page.reload()
    expect(page.locator(".weekly-focus")).to_contain_text("从第 3 页继续核对")
    expect(page.locator(".action-item")).to_contain_text("已记 20 分钟")
    assert len(actions()) == 1 and actions()[0]["status"] == "open"
    label("待办名称").fill("等确认出版日期")
    button("添加待办").click()
    button("开始计时 · 等确认出版日期").click()
    button("放弃计时").click()
    button("确认放弃").click()
    button("「等确认出版日期」的更多操作").click()
    page.get_by_role("menuitem", name="等待", exact=True).click()
    label("在等什么？").fill("等编辑回信")
    label("下次查看日期（可选）").fill(str(today))
    button("保存等待").click()
    expect(page.locator(".waiting-due")).to_contain_text("等编辑回信")
    page.get_by_role("link", name="查看等待中 →").click()
    expect(page.locator(".agenda-item")).to_have_count(1)
    check_widths()
    button("恢复安排 · 等确认出版日期").click()
    label("安排日期").fill(str(today + dt.timedelta(days=2)))
    button("确认安排").click()
    expect(page.locator(".agenda-item")).to_have_count(0)
    button("明起 7 天").click()
    expect(page.locator(".agenda-item")).to_contain_text("等确认出版日期")
    print("PASS partial effort, lost response, interrupt with another timer, wait, reminder and resume")

    page.get_by_role("link", name="返回今日").click()
    button("继续专注").click()
    button("结束计时").click()
    label("实际用时（分钟）").fill("15")
    button("记录用时并完成").click()
    button("实际 35 分钟").click()
    expect(dialog).to_contain_text("累计 35 分钟，共 2 段")
    dialog.get_by_role("button", name="修改", exact=True).last.click()
    label("本段分钟数").fill("16")
    button("保存本段").click()
    button("实际 36 分钟").wait_for()
    page.locator(".action-item.done input").first.click()
    expect(dialog).to_contain_text("保留已记录的 36 分钟")
    button("撤销完成").click()
    button("已记 36 分钟").wait_for()
    page.locator(".action-item input").first.click()
    button("实际 36 分钟").wait_for()
    button("选择下一步").click()
    label("今天先做哪一步？").fill("交付报告")
    button("设为今日重点").click()
    button("完成这一步").click()
    button("记用时").click()
    label("实际用时（分钟）").fill("10")
    button("保存用时").click()
    button("实际 10 分钟").wait_for()
    button("确认本周成果").click()
    label("交付了什么？在哪里可以核对？").fill("已提交，保存在本机资料库。")
    button("确认交付").click()
    page.get_by_role("link", name="查看本周回顾 →").click()
    delivery = page.locator(".week-delivery")
    expect(delivery).to_contain_text("已完成 2 / 2 步 · 已记 46 分钟")
    expect(delivery).to_contain_text("核对附录")
    expect(delivery).to_contain_text("交付报告")
    check_widths()
    delivery.scroll_into_view_if_needed()
    shot("delivery")
    print("PASS continued effort, segment correction, reopen preserves effort, two-step weekly outcome")

    monday = today - dt.timedelta(days=today.weekday())
    next_week = str(monday + dt.timedelta(days=7))
    page.get_by_role("link", name="查看这周记录与周报 →").click()
    expect(label("跳转到日期")).to_have_value(str(monday))
    page.get_by_role("link", name="核对这周的成果和投入 →").click()
    expect(page.locator(".week-context")).to_contain_text(str(monday))
    expect(page.locator(".week-context")).to_contain_text("已记 46 分钟")
    button("新增下周一步").click()
    expect(dialog.get_by_label("安排日期")).to_have_value(next_week)
    dialog.get_by_label("待办名称").fill("阅读报告后续核对")
    check_widths()
    page.route("**/api/actions", lose_after_commit, times=1)
    button("确认加入下周").click()
    expect(dialog).to_contain_text("响应中断")
    button("确认加入下周").click()
    page.get_by_role("link", name="查看下周待办 →").click()
    expect(page.locator(".agenda-item")).to_contain_text("阅读报告后续核对")
    assert sum(x["title"] == "阅读报告后续核对" for x in actions()) == 1
    print("PASS week links preserve dates and new next step is idempotent on lost response")

    account("pending-demo")
    active = api("PUT", "today/focus", {"date": str(today), "title": "继续修改",
                                         "minutes": 30, "outcome": "交付报告"})["action_id"]
    api("PUT", "today/budget", {"minutes": 45})
    page.goto(url + "/stats?view=week&current=1")
    button("继续到下周 · 继续修改").click()
    expect(dialog).to_contain_text("可用 45 分钟")
    expect(dialog.get_by_label("待办名称")).to_have_value("继续修改")
    post("actions", {"title": "同日新增会议", "minutes": 20, "date": next_week})
    button("确认改到下周").click()
    expect(dialog).to_contain_text("仅余 25 分钟")
    label("预计分钟数").fill("25")
    button("确认改到下周").click()
    expect(page.locator(".week-delivery")).to_contain_text("已安排至 " + next_week)
    assert len(actions()) == 2
    same = next(a for a in actions() if a["id"] == active)
    assert same["minutes"] == 25 and same["date"] == next_week
    print("PASS move the original unfinished step, recheck capacity and correct estimate")

    account("split-demo")
    tomorrow = str(today + dt.timedelta(days=1))
    aid = api("PUT", "today/focus", {"date": str(today), "title": "核对清单", "minutes": 60,
                                      "outcome": "交付阅读报告"})["action_id"]
    page.reload()
    button("开始专注").wait_for()
    for undo in (True, False):
        button("重新安排").click()
        label("明天共可用几分钟？").fill("75")
        button("15 分").click()
        button("确认分两天做").wait_for()
        expect(dialog).to_contain_text("今天先做 15 分钟，明天预留 45 分钟")
        check_widths()
        shot("split")
        button("确认分两天做").click()
        expect(page.locator(".action-item")).to_contain_text("明天预留 45 分钟")
        assert len(actions()) == 1 and actions()[0]["id"] == aid
        if undo:
            button("查看与撤销").click()
            dialog.locator(".receipt summary").first.click()
            expect(dialog).to_contain_text(tomorrow + " 预留 45 分钟")
            button("撤销分段安排").click()
            button("确认撤销").click()
            expect(dialog).to_contain_text("撤销了 1 条")
            button("关闭").click()
            expect(page.locator(".action-item")).to_contain_text("60 分钟")
    button("开始专注").click()
    button("结束计时").click()
    expect(label("稍后继续，保留未完成状态")).to_be_checked()
    expect(label("还需几分钟？")).to_have_value("45")
    expect(label("继续日期")).to_have_value(tomorrow)
    button("取消").click()
    button("放弃计时").click()
    button("确认放弃").click()
    button("开始专注").wait_for()
    button("确认本段进展").click()
    label("今天实际用时（分钟）").fill("12")
    label("下次从哪里继续？").fill("核对清单第 4 行")
    check_widths()
    button("保留明天的安排").click()
    page.get_by_role("link", name="查看安排", exact=True).click()
    expect(page.locator(".agenda-item")).to_contain_text("核对清单第 4 行")
    check_widths()
    assert len(actions()) == 1
    next_item = actions()[0]
    assert next_item["id"] == aid and next_item["minutes"] == 45 and next_item["date"] == tomorrow
    assert next_item["recorded_minutes"] == 12 and next_item["status"] == "open"
    print("PASS two-day split, undo, timer defaults, same pending action and 12 minutes logged today")

    page.wait_for_load_state('networkidle')
    assert not errors, errors
    page.context.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--screens", type=Path, help="Optional screenshots of synthetic data only")
    options = parser.parse_args()
    with browser_scratch(prefix="lifeos-reliability-") as tmp:
        with isolated_server(Path(tmp).resolve()) as base, sync_playwright() as pw:
            with pw.chromium.launch(channel="chrome") as chrome:
                run(chrome, base, options.screens)
