"""Goal choices, permission boundaries and a real 02:00 run on a disposable local site."""
import argparse
import datetime as dt
import sqlite3
from contextlib import closing
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from browser_e2e import browser_scratch, isolated_server, run_planning_job
from browser_ui import button, capture, frame, item, register, resize


def exercise(browser, root, base, screens):
    errors = []
    page = browser.new_page(viewport={"width": 1366, "height": 920}, has_touch=True,
                            locale="zh-CN", service_workers="block", reduced_motion="reduce")
    page.set_default_timeout(9000)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("request", lambda r: errors.append("external") if not r.url.startswith(
        (base + "/", "blob:", "data:")) else None)
    headers = register(page, base, "goal-choices")
    dialog = page.get_by_role("dialog")
    panel = page.get_by_role("region", name="目标优先建议")
    picks = panel.locator(".priority-item")
    today = dt.date.today()

    def api(path, data=None, method=None):
        response = page.request.fetch(base + "/api/" + path, headers=headers, data=data,
                                      method=method or ("POST" if data is not None else "GET"))
        assert response.ok, (path, response.status)
        return response.json() if response.body() else None

    def workspace():
        return api("goals/workspace?priorities=true")

    def actions():
        return api("actions/browse")["items"]

    def more(title, choice):
        button(page, f"「{title}」的更多操作").click()
        item(page, choice).click()

    def layout(name):
        frame(page)
        assert page.evaluate("""() => [document.documentElement, ...document.querySelectorAll(
            '.priority-item, [aria-label="目标优先建议"], [role=dialog]'
        )].every(el => el.scrollWidth <= el.clientWidth + 1)"""), name
        capture(page, screens, name)

    # An ordinary goal does not force a step. A numeric goal does not open its review.
    page.goto(base + "/goals")
    title = "整理作品集"
    page.get_by_label("目标名称", exact=True).fill(title)
    button(page, "添加目标").click()
    expect(page.locator(".goal-row", has_text=title)).to_be_visible()
    expect(page.get_by_label("第一步待办")).to_have_count(0)
    main = workspace()["goals"][0]["id"]
    metric = "完成阅读清单"
    page.get_by_label("目标名称", exact=True).fill(metric)
    page.get_by_label("进度计算方式").select_option("numeric")
    page.get_by_label("目标值").fill("100")
    page.get_by_label("目标单位").fill("页")
    page.get_by_label("截止日期（可空）").fill(today.isoformat())
    button(page, "添加目标").click()
    expect(page.locator(".goal-row", has_text=metric)).to_be_visible()
    expect(page.locator(".goal-review")).to_have_count(0)
    number = next(g["id"] for g in workspace()["goals"] if g["title"] == metric)
    for extra in ("学习摄影", "整理资料"):
        api("goals", {"title": extra})
    page.reload()
    expect(picks).to_have_count(2)
    expect(picks.first).to_contain_text(metric)
    expect(picks.first).to_contain_text("今天截止")
    button(panel, "本月").click()
    expect(picks).to_have_count(3)
    layout("priorities-month")
    button(panel, "本周").click()
    expect(picks).to_have_count(2)
    assert not workspace()["tasks"] and not actions()
    print("PASS no forced step or review, weekly top two and monthly top three leave work unchanged")

    resize(page, 390, 844)
    page.reload()
    expand = button(panel, "展开优先建议")
    expect(expand).to_have_attribute("aria-expanded", "false")
    expand.tap()
    expect(picks).to_have_count(2)
    button(picks.filter(has_text=title), "设为本周成果").tap()
    dialog.get_by_label("这周要交付什么？").fill("选出三件可展示的作品")
    expect(dialog.get_by_label("今天先做哪一步？")).to_have_count(0)
    button(dialog, "保存本周成果").tap()
    expect(dialog).to_have_count(0)
    expect(picks.first).to_contain_text(title)
    intention = api("today/focus")["intention"]
    assert intention["goal_id"] == main and not intention["steps"] and intention["action_id"] is None
    assert not workspace()["tasks"] and not actions()
    layout("priorities-week-390")
    resize(page, 320, 740)
    layout("priorities-week-320")
    page.goto(base)
    expect(page.locator(".weekly-focus")).to_contain_text("选出三件可展示的作品")
    expect(page.locator(".action-item")).to_have_count(0)
    button(page, "选择下一步").click()
    expect(dialog.get_by_label("今天先做哪一步？")).to_be_visible()
    button(dialog, "取消").click()
    page.get_by_role("link", name="月周优先建议 →", exact=True).click()
    expect(picks.first).to_be_visible()
    print("PASS mobile disclosure, weekly outcome only, priority changed without adding a task or action")

    # Pin a goal outside the three initial picks. The existing weekly choice
    # remains first for this week, even while the month has a different focus.
    monthly = "整理资料"
    month_id = next(g["id"] for g in workspace()["goals"] if g["title"] == monthly)
    month_row = page.locator(f"#goal-{month_id}")
    target = base + "/api/goals/priorities/month"
    button(panel, "本月").click()
    expect(picks.filter(has_text=monthly)).to_have_count(0)
    button(panel, "选择本月重点").click()
    select = dialog.get_by_label("优先推进的目标")
    select.select_option(str(month_id))
    with page.expect_response(target) as response:
        button(dialog, "保存本月重点").click()
    assert response.value.ok and response.value.json()["goal_id"] == month_id
    expect(picks.first).to_contain_text(monthly)
    expect(month_row).to_contain_text("本月重点")
    layout("priorities-pinned-320")
    page.reload()
    expect(month_row).to_contain_text("本月重点")
    button(panel, "本月").click()
    expect(picks.first).to_contain_text(monthly)
    button(panel, "本周").click()
    expect(picks.first).to_contain_text(title)
    button(panel, "本月").click()
    button(panel, "调整本月重点").click()
    expect(select).to_have_value(str(month_id))
    select.select_option("0")
    with page.expect_response(target) as response:
        button(dialog, "保存本月重点").click()
    assert response.value.ok and response.value.json()["goal_id"] is None
    expect(month_row).not_to_contain_text("本月重点")
    expect(picks.first).to_contain_text(metric)
    assert not workspace()["tasks"] and not actions() and not workspace()["auto_plan_goal_ids"]
    button(panel, "本周").click()
    print("PASS monthly pin outside shortlist, reload, separate weekly focus and reset without scheduling")

    panel.get_by_role("link", name="去今日查看 →").click()
    expect(page.locator("#week-focus")).to_be_focused()
    page.go_back()
    expect(picks).to_have_count(2)
    page.locator(".review-week summary").click()
    button(page, "生成下周计划").click()
    expect(page.locator(".week-item")).to_have_count(4)
    expect(page.locator(".week-item input[type=checkbox]:checked")).to_have_count(2)
    page.locator(".week-item input[type=checkbox]:not(:checked)").first.check()
    expect(button(page, "确认加入下周 · 3 项")).to_be_enabled()
    button(page.locator(".week-plan"), "取消").click()
    page.locator(".review-week summary").click()
    assert not actions()
    print("PASS weekly outcome jump, return, next-week preview initially selects two, more opt-in and cancellation")

    resize(page, 1366, 920)
    button(picks.filter(has_text=title), "按需拆解").click()
    button(dialog, "使用本地模板").click()
    expect(button(dialog, "确认添加")).to_be_enabled()
    button(dialog, "取消").click()
    assert not workspace()["tasks"] and not actions()
    more(title, "AI 拆解计划")
    button(dialog, "使用本地模板").click()
    choices = dialog.get_by_role("checkbox")
    expect(choices.first).to_be_checked()
    for i in range(1, choices.count()):
        choices.nth(i).uncheck()
    button(dialog, "确认添加").click()
    expect(dialog).to_have_count(0)
    tasks = workspace()["tasks"]
    assert len(tasks) == 1 and tasks[0]["goal_id"] == main and tasks[0]["granularity"] == "year"
    assert not actions() and not workspace()["auto_plan_goal_ids"]
    page.reload()
    button(picks.filter(has_text=title), "查看计划").click()
    expect(page.locator(".task-tree .task-node")).to_have_count(1)
    print("PASS cancelled preview adds nothing, explicit selection adds one level only")

    # A numeric goal with an existing action should reuse it; completing work
    # changes the evidence and advice, never the independently measured value.
    aid = api("actions", {"title": "精读示例章节", "goal_id": number, "minutes": 10})["id"]
    page.reload()
    pick = picks.filter(has_text=metric)
    button(panel, "本月").click()
    pick.get_by_text("查看待办", exact=True).click()
    expect(page.get_by_text("精读示例章节", exact=True).first).to_be_visible()
    assert len(actions()) == 1
    page.go_back()
    expect(button(panel, "本月")).to_have_attribute("aria-pressed", "true")
    expect(pick).to_be_visible()
    print("PASS returning from existing action preserves month selection and open report")
    api(f"actions/{aid}/complete", method="POST")
    page.goto(base + "/goals")
    fact = next(g for g in workspace()["priorities"]["week"]["items"] if g["goal_id"] == number)
    assert fact["evidence"]["current_done"] == 1 and fact["evidence"]["progress"] == 0
    expect(pick).to_contain_text(fact["adjustment"])
    button(pick, "查看复盘").click()
    expect(page.locator(".goal-row", has_text=metric).locator(".goal-review")).to_be_visible()
    assert len(actions()) == 1
    print("PASS existing action link, one completion changes review without inventing numeric progress")

    page.goto(base + "/projections")
    button(page, "生成 10 年推演").click()
    with page.expect_response(base + "/api/projections/apply-suggestion") as result:
        button(page, "采纳为目标").first.click()
    assert result.value.ok and result.value.json()["tasks_created"] == 0
    state = workspace()
    assert len(state["goals"]) == 5 and state["tasks"] == tasks and len(actions()) == 1
    print("PASS adopting a projection creates only the goal")

    name = "自主安排试验"
    gid = api("goals", {"title": name})["id"]
    for target, level, task in [(None, "week", "无目标"), (main, "week", "未授权"),
                                (gid, "month", "不可自动拆解"), (gid, "week", "核对清单"), (gid, "week", "提交")]:
        api("tasks", {"title": task, "goal_id": target, "granularity": level})
    page.goto(base + "/goals")
    more(name, "授权自动安排")
    button(dialog, "取消").click()
    assert not workspace()["auto_plan_goal_ids"]
    more(name, "授权自动安排")
    path = base + f"/api/goals/{gid}/auto-plan"
    with page.expect_response(path) as response:
        button(dialog, "确认授权").click()
    assert response.value.ok
    assert response.value.json()["starts_on"] == str(today + dt.timedelta(days=1))
    assert workspace()["auto_plan_goal_ids"] == [gid]
    assert not run_planning_job(root, today).get("auto_plan")
    assert len(actions()) == 1
    busy = [api("actions", {"title": f"已有安排{i}"})["id"] for i in range(3)]
    assert not run_planning_job(root, today, backdate_grant=gid).get("auto_plan")
    assert len(api("today")["actions"]) == 4
    api(f"actions/{busy[0]}/complete", method="POST")
    assert len(api("today")["actions"]) == 4
    assert run_planning_job(root, today).get("auto_plan")
    assert not run_planning_job(root, today).get("auto_plan")
    page.goto(base)
    expect(page.locator(".action-item")).to_have_count(5)
    auto = page.locator(".action-item", has_text="自动排程")
    expect(auto).to_have_count(1)
    expect(auto).to_contain_text(name)
    expect(auto).to_contain_text("核对清单")
    before = actions()
    page.get_by_role("link", name="管理授权 →", exact=True).click()
    permissions = page.get_by_role("region", name="自动安排授权")
    expect(permissions).to_contain_text(name)
    with page.expect_response(path) as response:
        button(permissions, "关闭自动安排").click()
    assert response.value.ok and not response.value.json()["enabled"]
    expect(permissions).not_to_contain_text(name)
    assert not workspace()["auto_plan_goal_ids"] and actions() == before
    print("PASS next-day permission, capacity, no lazy writes, single eligible weekly action and revocation")

    # A second window edits the goal while permission is being confirmed.
    resize(page, 390, 844)
    page.get_by_role("link", name="返回全部目标 →", exact=True).click()
    row = page.locator(f"#goal-{gid}")
    more(name, "授权自动安排")
    api(f"goals/{gid}", {"description": "范围已调整"}, "PUT")
    with page.expect_response(path) as stale:
        button(dialog, "确认授权").click()
    assert stale.value.status == 409
    expect(page.get_by_text("目标或授权已变化", exact=False)).to_be_visible()
    assert not workspace()["auto_plan_goal_ids"]
    page.reload()
    close = button(row, "关闭自动安排")
    for pause in (False, True):
        more(name, "授权自动安排")
        button(dialog, "确认授权").click()
        expect(close).to_be_visible()
        if pause:
            more(name, "暂停目标")
            expect(dialog).to_contain_text("需重新授权")
            button(dialog, "暂停目标").click()
            expect(row).to_contain_text("已暂停")
            more(name, "恢复目标")
            expect(row).not_to_contain_text("已暂停")
        else:
            close.tap()
        expect(close).to_have_count(0)
        assert not workspace()["auto_plan_goal_ids"] and actions() == before
    print("PASS stale permission refused, mobile switch off and resume never revive permission")
    # The recommendation must lead to the same decision, never to a duplicate action.
    waiting = "等待编辑确认"
    aid = api("actions", {"title": waiting, "goal_id": number, "minutes": 10})["id"]
    with closing(sqlite3.connect(root / "data/lifeos.db")) as db:
        db.execute("UPDATE actions SET status='debt', postpone_count=3 WHERE id=?", (aid,))
        db.commit()
    page.goto(base + "/goals?priority=week")
    pick.get_by_role("link", name="处理待决定").click()
    button(page, "等待 · " + waiting).click()
    dialog.get_by_label("在等什么？").fill("编辑审阅")
    button(dialog, "保存等待").click()
    expect(button(page, "恢复安排 · " + waiting)).to_be_visible()
    page.go_back()
    pick.get_by_role("link", name="查看等待事项").click()
    button(page, "恢复安排 · " + waiting).click()
    button(dialog, "确认安排").click()
    expect(button(page, "编辑待办 · " + waiting)).to_be_visible()
    page.go_back()
    expect(pick.get_by_role("link", name="查看待办")).to_have_attribute("href", f"/agenda?action={aid}")
    assert len(actions()) == len(before) + 1
    print("PASS decision to waiting to resumed step stays on one action across recommendation and agenda")
    assert not errors, errors
    page.context.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--screens", type=Path)
    args = parser.parse_args()
    if args.screens:
        args.screens.mkdir(parents=True, exist_ok=True)
    with browser_scratch(prefix="lifeos-priorities-") as tmp:
        work = Path(tmp).resolve()
        with isolated_server(work) as base, sync_playwright() as pw, pw.chromium.launch(channel="chrome") as chrome:
            exercise(chrome, work, base, args.screens)
