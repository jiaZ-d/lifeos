"""LifeOS UI regression tests. Run after building the web app, with Chrome and Playwright.

A temporary app, database, profiles and synthetic inputs are used. Never opens the
running LifeOS instance. Optional screenshots contain only the fixtures below.
"""
import argparse
import datetime as dt
import json
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import Page, expect, sync_playwright

from browser_e2e import browser_scratch, isolated_server

CATEGORIES = {
    "工作": {"耗时（分钟）": "45"},
    "生活作息": {"睡眠（小时）": "7"},
    "饮食": {"餐次": "早饭", "健康度（1-5）": "4"},
    "学习": {"学习（分钟）": "25", "主题": "剪辑"},
    "锻炼": {"运动类型": "慢跑", "时长（分钟）": "30", "强度": "中等"},
    "社交": {"场合": "交流会"},
}
FILE = {"name": "test-local-clip.txt", "mimeType": "text/plain", "buffer": b"local attachment"}
VIEWS = {
    "today": "/", "agenda": "/agenda", "goals": "/goals", "board": "/board",
    "records": "/records", "notes": "/knowledge", "timeline": "/timeline",
    "stats": "/stats", "week": "/stats?view=week&current=1", "long": "/stats?view=long",
    "projections": "/projections", "settings": "/settings", "users": "/users",
}
SIZES = [(320, 740), (360, 800), (390, 844), (430, 932), (550, 850), (551, 850),
         (600, 800), (620, 800), (621, 800), (768, 1024),
         (844, 390), (900, 600), (901, 600), (1024, 768), (1366, 768), (1920, 1080)]


def button(page, name):
    return page.get_by_role("button", name=name, exact=True)


def link(page, name):
    return page.get_by_role("link", name=name, exact=True)


def item(page, name):
    return page.get_by_role("menuitem", name=name, exact=True)


def frame(page):
    page.evaluate("""() => document.fonts.ready.then(() =>
        new Promise(done => requestAnimationFrame(() => requestAnimationFrame(() => done(true)))))""")


def resize(page, width=390, height=844):
    page.set_viewport_size({"width": width, "height": height})
    frame(page)


def visit(page, base, name):
    page.goto(base + VIEWS[name], wait_until="domcontentloaded")
    page.locator("h1").first.wait_for()
    page.wait_for_load_state("networkidle")
    frame(page)


def capture(page, screens, name):
    if screens:
        frame(page)
        page.screenshot(path=screens / (name + ".png"), animations="disabled")


def register(page, base, username):
    page.goto(base)
    button(page, "注册新用户").click()
    page.locator("[autocomplete=username]").fill(username)
    page.locator("[type=password]").fill("Synthetic-2026")
    button(page, "注册并登录").click()
    page.get_by_label("待办名称", exact=True).wait_for()
    page.wait_for_load_state("networkidle")
    return {"Authorization": "Bearer " + page.evaluate("localStorage.getItem('lifeos_token')")}


def draft(page):
    return page.evaluate("""() => {
        const key = Object.keys(localStorage).find(k => k.endsWith(':' + sessionStorage['lifeos:window'] + ':records'))
        return key ? JSON.parse(localStorage[key]) : null
    }""")


def contrast(page):
    # Measure the actual computed styles for normal text, placeholder and filled controls.
    samples = page.evaluate("""() => {
        function light(color) {
            const [r,g,b] = color.match(/[\\d.]+/g).slice(0,3).map(s => {
                const c = Number(s) / 255
                return c <= .04045 ? c / 12.92 : Math.pow((c + .055) / 1.055, 2.4)
            })
            return .2126*r + .7152*g + .0722*b
        }
        function ratio(e, pseudo) {
            const a = light(getComputedStyle(e,pseudo).color)
            const b = light(getComputedStyle(e).backgroundColor)
            return (Math.max(a,b)+.05) / (Math.min(a,b)+.05)
        }
        const q = s => document.querySelector(s)
        const badges = Object.fromEntries([...document.querySelectorAll('.entry-item .badge.cat')]
            .map(el => [el.innerText, ratio(el)]))
        return {
            ...badges, input: ratio(q('.entry-fields input')), select: ratio(q('.entry-fields select')),
            textarea: ratio(q('.entry-fields textarea')), placeholder: ratio(q('.entry-fields textarea'), '::placeholder'),
            save: ratio(q('.entry-form button[type=submit]')), selected: ratio(q('.record-categories .active'))
        }
    }""")
    assert min(samples.values()) >= 4.5, samples
    return {key: round(value, 2) for key, value in samples.items()}


def check_records(page: Page, base, screens):
    headers = register(page, base, "record-ui")
    visit(page, base, "records")
    category = page.locator(".record-categories")
    expect(category.get_by_role("button")).to_have_count(6)
    assert category.evaluate("el => el.scrollWidth <= el.clientWidth")
    body = page.locator(".entry-fields textarea")
    feedback = page.locator(".save-feedback")
    rows = page.locator(".entry-item")
    label = lambda name: page.get_by_label(name, exact=True)
    btn = lambda name: button(page, name)

    # Start with only a category-specific field, then migrate the previous format on reload.
    label("耗时（分钟）").fill("45")
    btn("学习").click()
    assert draft(page)["extras"]["work"]["minutes"] == "45"
    page.evaluate("""() => {
        const k = Object.keys(localStorage).find(k => k.endsWith(':records'))
        const saved = JSON.parse(localStorage[k])
        saved.cat = 'work'
        saved.extra = saved.extras.work
        delete saved.extras
        localStorage.setItem(k, JSON.stringify(saved))
    }""")
    page.reload()
    expect(label("耗时（分钟）")).to_have_value("45")
    body.fill("留五秒环境音，再接旁白。")
    light = contrast(page)
    for cat, fields in CATEGORIES.items():
        btn(cat).click()
        for field, value in fields.items():
            label(field).fill(value)
    page.reload()
    for cat, fields in CATEGORIES.items():
        btn(cat).click()
        expect(body).to_have_value("留五秒环境音，再接旁白。")
        for field, value in fields.items():
            expect(label(field)).to_have_value(value)
    btn("锻炼").click()
    btn("菜单").click()
    btn("切换到深色模式").click()
    btn("关闭菜单").click()
    frame(page)
    dark = contrast(page)
    capture(page, screens, "records-dark")
    print("PASS six categories, reload, v2.7 migration, contrast", light, dark)

    # The write was committed, but its acknowledgement never reached the client.
    payloads = []

    def lose_ack(route):
        if route.request.method != "POST":
            route.fallback()
            return
        payloads.append(route.request.post_data_json)
        if len(payloads) == 1:
            assert route.fetch().ok
            route.fulfill(status=503, json={"detail": "未收到保存结果，请重试。"})
        else:
            route.fallback()

    page.route("**/api/entries", lose_ack)
    btn("保存").click()
    expect(feedback).to_have_attribute("role", "alert")
    expect(feedback).to_contain_text("保存未确认")
    expect(feedback).to_contain_text("草稿已保存在本机")
    expect(feedback).to_be_in_viewport(ratio=1)
    expect(btn("重试保存")).to_be_in_viewport()
    expect(body).to_have_value("留五秒环境音，再接旁白。")
    capture(page, screens, "records-retry")
    btn("重试保存").click()
    expect(feedback).to_have_text("已保存。")
    expect(rows).to_have_count(1)
    page.unroute("**/api/entries", lose_ack)
    assert len(payloads) == 2 and payloads[0] == payloads[1]
    assert payloads[0]["categories"] == ["exercise"]
    assert payloads[0]["extra_json"] == {"type": "慢跑", "minutes": "30", "intensity": "中等"}
    assert not draft(page)
    print("PASS lost acknowledgement, visible retry and exactly one record, only active fields submitted")

    # A failed attachment is retried independently of its already committed entry.
    for finish in ("重试上传附件", "结束上传"):
        body.fill("附件测试" + finish)
        page.locator(".entry-form input[type=file]").set_input_files(FILE)
        assert FILE["name"] not in json.dumps(draft(page))
        page.route("**/api/entries/*/attachments",
                   lambda route: route.fulfill(status=503, json={"detail": "附件服务暂不可用。"}), times=1)
        btn("保存").click()
        expect(feedback).to_contain_text("正文已保存")
        expect(btn("学习")).to_be_disabled()
        saved_id = draft(page)["pendingId"]
        assert saved_id
        if finish == "重试上传附件":
            page.once("dialog", lambda dialog: dialog.accept())
            page.reload()
            expect(btn(finish)).to_be_disabled()
            page.locator(".entry-form input[type=file]").set_input_files(FILE)
            btn(finish).click()
            expect(feedback).to_have_text("已保存。")
        else:
            btn(finish).click()
            expect(feedback).to_contain_text("已保留正文")
        expect(btn("学习")).to_be_enabled()
        expect(rows).to_have_count(2 if finish == "重试上传附件" else 3)
        response = page.request.get(base + "/api/entries?entry_id=" + str(saved_id), headers=headers)
        assert response.ok and len(response.json()) == 1
        assert len(response.json()[0]["attachments"] or []) == int(finish == "重试上传附件")
        assert not draft(page)
    print("PASS attachment failure, reload, reselect, retry or keep body without duplicate submission")

    label("私密").check()
    body.fill("private-fixture-disallow")
    label("PIN").fill("718296")
    label("运动类型").fill("secret-exercise")
    page.locator(".entry-form input[type=file]").set_input_files(FILE)
    btn("社交").click()
    expect(body).to_have_value("private-fixture-disallow")
    page.route("**/api/entries", lambda route: route.fulfill(status=503, json={"detail": "请求未送达"}), times=1)
    btn("保存").click()
    expect(feedback).to_contain_text("私密内容仅保留在当前页面")
    assert not draft(page)
    stores = page.evaluate("JSON.stringify([localStorage, sessionStorage])")
    assert all(secret not in stores for secret in ("private-fixture-disallow", "718296", FILE["name"], "secret-exercise"))
    page.once("dialog", lambda dialog: dialog.accept())
    btn("放弃草稿").click()
    print("PASS private text, category fields, file and PIN stay out of browser storage")

    result = page.request.post(base + "/api/entries", headers=headers, data={
        "title": "标签对比度", "categories": ["work", "exercise", "routine", "study", "diet", "social"],
    })
    assert result.ok
    visit(page, base, "records")
    expect(rows.first.locator(".badge.cat")).to_have_count(6)
    for theme in ("dark", "light"):
        expect(page.locator("html")).to_have_attribute("data-theme", theme)
        frame(page)
        samples = contrast(page)
        print("PASS six category badge contrasts", theme, {name: samples[name] for name in CATEGORIES})
        if theme == "dark":
            btn("菜单").click()
            btn("切换到浅色模式").click()
            btn("关闭菜单").click()

    check_record_conflict(page, base, headers, screens)


def check_record_conflict(page, base, headers, screens):
    btn = lambda name: button(page, name)
    body = page.locator(".entry-fields textarea")
    minutes = page.get_by_label("耗时（分钟）", exact=True)
    dialog = page.get_by_role("dialog", name="核对记录版本")
    original = "先剪出车站这一段。"
    changed = "先剪出车站这一段，再加上清晨的鸟鸣。"
    title = "清晨的街区"
    visit(page, base, "records")
    btn("工作").click()
    page.get_by_label("标题（可空）", exact=True).fill(title)
    body.fill(original)
    minutes.fill("20")

    def lose_ack(route):
        assert route.fetch().ok
        route.fulfill(status=503, json={"detail": "未收到保存结果"})

    def versions():
        result = page.request.get(base + "/api/entries", headers=headers)
        assert result.ok
        rows = [row for row in result.json() if row["title"] == title]
        assert len(rows) == 1
        return rows[0]

    page.route("**/api/entries", lose_ack, times=1)
    btn("保存").click()
    expect(btn("重试保存")).to_be_visible()
    first = versions()
    body.fill(changed)
    minutes.fill("35")
    btn("保存").click()
    expect(btn("核对版本")).to_be_visible()
    expect(page.locator(".save-feedback")).to_contain_text("这次修改未保存")
    assert versions()["content"] == original
    assert draft(page)["form"]["content"] == changed

    page.route("**/api/entries?entry_id=*", lambda r: r.fulfill(status=503, json={"detail": "读取失败"}), times=1)
    btn("核对版本").click()
    expect(dialog).to_contain_text("读取失败")
    expect(btn("继续编辑原记录")).to_have_count(0)
    page.keyboard.press("Escape")
    expect(btn("核对版本")).to_be_focused()
    expect(body).to_have_value(changed)

    btn("核对版本").click()
    expect(dialog).to_contain_text(original)
    expect(dialog).to_contain_text(changed)
    expect(dialog).to_contain_text("耗时（分钟）")
    expect(dialog.locator(".record-diff section")).to_have_count(2)
    expect(dialog).not_to_contain_text(title)
    capture(page, screens, "records-compare")
    btn("继续编辑原记录").click()
    expect(body).to_have_value(changed)
    assert draft(page)["editing"]["updated_at"] == first["updated_at"]
    assert versions()["content"] == original

    # A third writer can still land between the comparison and explicit save.
    another = "刚补录的脚步声" + "A" * 280
    response = page.request.put(base + "/api/entries/" + str(first["id"]), headers=headers,
                                data={"content": another, "expected_updated_at": first["updated_at"]})
    assert response.ok
    btn("保存修改").click()
    expect(btn("核对版本")).to_be_visible()
    assert versions()["content"] == another
    resize(page, 320, 740)
    btn("核对版本").click()
    expect(dialog).to_contain_text(another)
    assert dialog.evaluate("el => el.scrollWidth <= el.clientWidth")
    assert dialog.locator(".record-diff").evaluate("el => el.scrollWidth <= el.clientWidth")
    btn("继续编辑原记录").click()
    expect(dialog).not_to_be_visible()
    page.reload()
    expect(body).to_have_value(changed)
    expect(minutes).to_have_value("35")
    btn("保存修改").click()
    expect(page.locator(".save-feedback")).to_have_text("已保存修改。")
    last = versions()
    assert last["id"] == first["id"] and last["content"] == changed and last["extra_json"]["minutes"] == "35"
    assert not draft(page)
    print("PASS conflicting retry, compare read failure, second writer, review again and save one original row")

    # A file selected before a conflict must survive the comparison. Repeat
    # only the acknowledged attachment upload after a lost response and reload.
    page.locator(".entry-item", has_text=title).get_by_role("button", name="编辑这条记录").click()
    field = page.locator(".entry-form input[type=file]")
    field.set_input_files(FILE)
    btn("取消选择附件").click()
    expect(page.locator(".entry-form .file-name")).to_have_count(0)
    field.set_input_files(FILE)
    minutes.fill("42")
    response = page.request.put(base + "/api/entries/" + str(first["id"]), headers=headers,
                                data={"content": "另一处输入", "expected_updated_at": last["updated_at"]})
    assert response.ok
    btn("保存修改").click()
    btn("核对版本").click()
    expect(dialog).to_contain_text("所选附件会在正文保存后上传")
    btn("继续编辑原记录").click()
    expect(page.locator(".file-name")).to_contain_text(FILE["name"])
    page.route("**/api/entries/*/attachments", lose_ack, times=1)
    btn("保存修改").click()
    expect(btn("重试上传附件")).to_be_enabled()
    attached = versions()
    assert attached["extra_json"]["minutes"] == "42" and len(attached["attachments"]) == 1
    assert draft(page)["pendingId"] == attached["id"] == first["id"]
    assert FILE["name"] not in page.evaluate("JSON.stringify([localStorage, sessionStorage])")
    page.once("dialog", lambda d: d.accept())
    page.reload()
    expect(btn("重试上传附件")).to_be_disabled()
    field.set_input_files({**FILE, "buffer": b"wrong attachment"})
    btn("重试上传附件").click()
    expect(page.locator(".save-feedback")).to_contain_text("所选文件与已保存的附件不同")
    expect(btn("核对版本")).to_have_count(0)
    assert versions() == attached and draft(page)["pendingId"] == first["id"]
    capture(page, screens, "records-wrong-file")
    field.set_input_files(FILE)
    btn("重试上传附件").click()
    expect(page.locator(".save-feedback")).to_have_text("已保存修改。")
    assert versions() == attached and not draft(page)
    print("PASS retain file during comparison, lost response, reload, reject wrong file, no extra edit or upload")


FIRST = "剪出第一版开场音频"
LONG = "整理三条采访素材，标出音质不好的片段并联系受访者核对"
GOAL = "完成城市声音地图的第一期"


def seed(page, base, headers):
    def request(path, data=None, method="POST"):
        response = page.request.fetch(base + "/api/" + path, method=method, headers=headers, data=data)
        assert response.ok, (path, response.status)
        return response.json() if response.body() else None

    def day(n):
        return (dt.date.today() + dt.timedelta(days=n)).isoformat()

    audio = request("goals", {"title": GOAL, "deadline": day(16)})["id"]
    run = request("goals", {"title": "每周慢跑三次", "tracking": "habit", "target": 3, "deadline": day(30)})["id"]
    book = request("goals", {"title": "今年阅读 24 本书", "tracking": "numeric", "target": 24,
                             "unit": "本", "deadline": day(120)})["id"]
    parent = request("tasks", {"goal_id": audio, "granularity": "month", "title": "收集街区声音并完成初剪"})
    for title in ("整理采访片段", "补录车站与雨声", "试听并标记需要重剪的位置"):
        request("tasks", {"goal_id": audio, "granularity": "week", "title": title,
                          "parent_task_id": parent["id"], "estimate_hours": 1})
    request("tasks", {"goal_id": run, "granularity": "week", "title": "沿河边绿道跑步"})
    for title, minutes, goal, n in [
        (FIRST, 45, audio, 0), ("去河边慢跑", 30, run, 0), (LONG, 25, audio, 0), ("收拾书桌", 10, None, 0),
        ("阅读《看不见的城市》", 20, book, 0), ("把试播链接发给两位朋友", 15, audio, 1),
        ("确认录音设备的借用时间", 15, None, -1),
    ]:
        action = request("actions", {"title": title, "minutes": minutes, "goal_id": goal, "date": day(n)})
        if goal == book:
            request(f"actions/{action['id']}/complete")
    request("today/budget", {"minutes": 120}, "PUT")
    for title in ("车站的清晨", "采访后的想法", "读书手记", "试剪第一段录音"):
        reading = title == "读书手记"
        request("entries", {"title": title, "content": "先留五秒环境音，再接旁白。",
                            "categories": ["study" if reading else "work"], "mood": 4,
                            "goal_id": book if reading else audio})
    for domain, notebook, titles in [
        ("创作", "城市声音地图", ("现场录音清单", "采访提纲与待确认的信息", "第一期脚本 · 清晨的车站")),
        ("日常", "阅读和运动", ("沿江慢跑路线", "今年的读书计划", "十二月阅读笔记")),
    ]:
        space = request("knowledge/domains", {"name": domain})
        folder = request(f"knowledge/domains/{space['id']}/folders", {"name": notebook})
        for title in titles:
            request("knowledge/notes", {"folder_id": folder["id"], "title": title,
                                        "content_md": "## 今日观察\n\n在散步中记录。"})
    return request


def check_matrix(page, base, screens):
    metrics = {}
    for view in VIEWS:
        visit(page, base, view)
        for w, h in SIZES:
            resize(page, w, h)
            overflow = page.evaluate("document.documentElement.scrollWidth - innerWidth")
            assert overflow <= 1, (view, w, overflow)
            if view == "today" and w <= 430:
                pick = button(page, "从计划挑选").bounding_box()
                past = button(page, "调整记录").bounding_box()
                tabs = page.locator(".capture-heading .segmented").bounding_box()
                assert tabs["x"] + tabs["width"] <= pick["x"] and abs(tabs["y"] - pick["y"]) < 5, (w, tabs, pick)
                assert pick["x"] + pick["width"] <= past["x"] and past["width"] >= 40, (w, pick, past)
                row = page.locator(".action-item", has_text=LONG)
                copy = row.locator(".action-copy").bounding_box()
                tools = row.locator(".action-tools").bounding_box()
                assert copy["width"] >= w - 185 and copy["x"] + copy["width"] <= tools["x"] + 1, (w, copy, tools)
                assert tools["x"] + tools["width"] <= w
                assert row.get_by_role("button").count() == 2
                assert row.get_by_role("checkbox").count() == 1
            if w == 390:
                metrics[view] = page.evaluate("""() => {
                    const top = selector => {
                        const element = document.querySelector(selector)
                        return element ? Math.round(element.getBoundingClientRect().top) : null
                    }
                    return {height: document.documentElement.scrollHeight, header: top("h1"),
                        first_goal: top(".goal-row"), first_action: top(".action-item"),
                        visible_actions: [...document.querySelectorAll(".action-item")]
                            .filter(e => e.getBoundingClientRect().bottom <= innerHeight).length,
                        weekly: top(".week-results"), guidance: top(".execution-note")}
                }""")
            if w == 390 or (w == 1366 and view in {"today", "goals", "stats"}):
                capture(page, screens, f"{view}-{w}")
        resize(page)
    assert metrics["goals"]["first_goal"] < 270
    assert metrics["today"]["visible_actions"] >= 4
    assert metrics["stats"]["guidance"] < 400
    assert len(metrics) == len(VIEWS)
    if screens:
        (screens / "layout.json").write_text(json.dumps(metrics, indent=2, allow_nan=False), encoding="utf-8")
    print("PASS", len(VIEWS) * len(SIZES), "layouts, 390px first goal/action, visible actions, guidance and week",
          metrics["goals"]["first_goal"], metrics["today"]["first_action"],
          metrics["today"]["visible_actions"], metrics["stats"]["guidance"], metrics["stats"]["weekly"])


def check_lazy_planning(page):
    name = page.get_by_label("待办名称", exact=True)
    name.fill("保留编辑中的待办")
    assert not page.evaluate("performance.getEntriesByType('resource').some(r => r.name.includes('/TimeAdjustment-'))")
    page.route("**/assets/TimeAdjustment-*.js", lambda route: route.abort(), times=1)
    button(page, "调整记录").tap()
    expect(page.get_by_role("alert")).to_contain_text("未提交任何更改")
    page.keyboard.press("Escape")
    expect(button(page, "调整记录")).to_be_focused()
    expect(name).to_have_value("保留编辑中的待办")
    page.reload(wait_until="networkidle")
    expect(name).to_have_value("保留编辑中的待办")
    button(page, "调整记录").tap()
    expect(page.get_by_role("dialog")).to_contain_text("调整记录")
    page.keyboard.press("Escape")
    expect(button(page, "调整记录")).to_be_focused()
    name.fill("")
    print("PASS on-demand planning, missing asset recovery, draft and focus retained")


def check_actions(page, base, request, screens):
    visit(page, base, "today")
    rows = page.locator(".action-item")
    trigger = button(page, f"「{FIRST}」的更多操作")
    dialog = page.get_by_role("dialog")
    trigger.tap()
    expect(item(page, "编辑待办")).to_be_focused()
    page.keyboard.press("End")
    expect(item(page, "删除待办")).to_be_focused()
    page.keyboard.press("Home")
    page.keyboard.press("ArrowDown")
    expect(item(page, "等待")).to_be_focused()
    page.keyboard.press("Escape")
    expect(trigger).to_be_focused()
    for name in ("编辑待办", "等待", "删除待办"):
        trigger.tap()
        item(page, name).tap()
        expect(dialog).to_be_visible()
        if name == "删除待办":
            expect(dialog.get_by_role("button", name="取消")).to_be_focused()
        page.keyboard.press("Escape")
        expect(trigger).to_be_focused()
    button(page, "开始计时 · " + FIRST).tap()
    expect(rows.first).to_contain_text("专注中")
    trigger.tap()
    expect(item(page, "删除待办")).to_be_disabled()
    expect(item(page, "等待")).to_have_count(0)
    page.keyboard.press("Escape")
    button(page, "放弃计时").tap()
    button(page, "确认放弃").tap()
    expect(button(page, "开始计时 · " + FIRST)).to_be_visible()
    last = rows.last
    last.get_by_role("button", name="更多操作", exact=False).tap()
    expect(page.get_by_role("menu")).to_be_in_viewport(ratio=1)
    capture(page, screens, "last-menu")
    page.keyboard.press("Escape")

    # Very long unbroken text and recurrence should keep the controls on the right.
    request("actions", {"title": "T" * 256, "minutes": 25, "recurrence": "weekly"})
    page.reload(wait_until="networkidle")
    for w in (320, 360, 390, 430):
        resize(page, w)
        recurring = rows.filter(has_text="T" * 256)
        expect(recurring.locator(".flame")).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    resize(page)
    count = rows.count()
    trigger.tap()
    item(page, "删除待办").tap()
    dialog.get_by_role("button", name="删除", exact=True).tap()
    expect(rows).to_have_count(count - 1)
    expect(rows.first.get_by_role("checkbox")).to_be_focused()
    print("PASS row actions, timer constraints, recurrence, confirmation, cancel and next-row focus")


def check_navigation(page, base, screens):
    menu = button(page, "菜单")
    visit(page, base, "stats")
    expect(page.locator(".execution-note")).to_contain_text("每周慢跑三次")
    button(page, "近 90 天").tap()
    page.locator("#priority-review").tap()
    expect(page.locator(".goal-review")).to_be_visible()
    page.go_back()
    expect(button(page, "近 90 天")).to_have_attribute("aria-pressed", "true")
    expect(page.locator("#priority-review")).to_be_focused()
    expect(page.locator(".execution-method")).not_to_have_attribute("open", "")
    page.locator(".execution-method summary").click()
    expect(page.locator(".execution-method")).to_contain_text("按记录日期累计")
    page.locator(".execution-method summary").click()
    for w, h in ((390, 844), (1366, 768)):
        resize(page, w, h)
        page.evaluate("scrollTo(0,document.documentElement.scrollHeight)")
        frame(page)
        start = page.evaluate("scrollY")
        assert start > 300
        if w == 390:
            menu.tap()
            page.keyboard.press("Escape")
            expect(menu).to_be_focused()
            menu.tap()
        page.locator("#main-navigation").get_by_role("link", name="记录", exact=True).click()
        page.locator(".entry-fields").wait_for()
        expect(page.locator("h1")).to_be_in_viewport()
        assert page.evaluate("scrollY") < 2
        page.go_back()
        page.locator(".execution-note").wait_for()
        page.wait_for_function("y => Math.abs(scrollY - y) < 3", arg=start)
        button(page, "全局搜索").focus()
        page.keyboard.press("Control+k")
        expect(page.get_by_role("dialog")).to_be_visible()
        page.keyboard.press("Escape")
        expect(button(page, "全局搜索")).to_be_focused()
    visit(page, base, "agenda")
    expect(page.locator('#main-navigation a[aria-current="page"]')).to_have_text("待办安排")
    resize(page)
    visit(page, base, "timeline")
    for period in ("日", "周", "月", "年"):
        button(page, period).click()
        current = page.locator('.tl-strip [aria-pressed="true"]')
        current.wait_for()
        frame(page)
        assert page.evaluate("scrollY") < 2
        pos = current.bounding_box()
        assert 0 <= pos["x"] < 390 - pos["width"], (period, pos)
        strip = page.locator(".tl-strip")
        strip.evaluate("e => e.scrollLeft = 0")
        frame(page)
        assert strip.evaluate("e => e.scrollLeft") < 2
    button(page, "日").click()
    label = page.get_by_label("跳转到日期")
    label.fill((dt.date.today() - dt.timedelta(days=19)).isoformat())
    button(page, "回到今天").click()
    expect(label).to_have_value(dt.date.today().isoformat())
    print("PASS desktop and mobile navigation, scroll restoration, Escape, four date strip levels and date jump")

    visit(page, base, "today")
    link(page, "回顾上周 →").tap()
    expect(page.locator(".week-context")).to_contain_text("上周")
    link(page, "查看完整统计 →").tap()
    link(page, "本周回顾").tap()
    expect(page.locator(".week-context")).to_contain_text("本周")
    expect(page.locator(".week-results")).to_contain_text("全周投入包含普通待办")
    button(page, "前一周").tap()
    expect(page.locator(".week-context")).to_contain_text("上周")
    page.locator("#week-timeline").tap()
    expect(button(page, "周")).to_have_attribute("aria-pressed", "true")
    page.go_back()
    expect(page.locator(".week-context")).to_contain_text("上周")
    expect(page.locator("#week-timeline")).to_be_focused()
    menu.tap()
    button(page, "试用四个工作区").tap()
    expect(page.locator(".space-pages [aria-current=page]")).to_have_text("周回顾")
    for w, h in ((320, 740), (390, 844), (844, 390), (1366, 768)):
        resize(page, w, h)
        expect(page.get_by_role("navigation", name="工作区", exact=True).get_by_role("link")).to_have_count(4)
        if w < 900:
            assert page.locator(".sidebar").bounding_box()["height"] <= 62
            menu.click()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
            button(page, "关闭菜单").click()
        capture(page, screens, f"workspace-{w}")
    resize(page)
    page.get_by_role("navigation", name="工作区", exact=True).get_by_role("link", name="计划").tap()
    expect(page.locator(".space-pages [aria-current=page]")).to_have_text("待办安排")
    expect(page.locator(".agenda-item")).to_be_visible()
    assert page.locator("h1").bounding_box()["y"] <= 130
    capture(page, screens, "workspace-agenda")
    page.get_by_role("navigation", name="工作区", exact=True).get_by_role("link", name="回顾").tap()
    expect(page.locator(".week-context")).to_contain_text("本周")
    page.locator(".space-pages").get_by_role("link", name="月季回顾").tap()
    expect(page.locator("h1")).to_have_text("月季回顾")
    menu.tap()
    button(page, "切回经典导航").tap()
    print("PASS previous week, current week and month/quarter destinations across navigation modes")

    visit(page, base, "goals")
    title = page.get_by_label("目标名称", exact=True)
    expect(title).to_have_count(0)
    button(page, "新建目标").tap()
    expect(title).to_be_focused()
    title.fill("暂存中的新目标")
    button(page, "收起新建").tap()
    button(page, "新建目标").tap()
    expect(title).to_have_value("暂存中的新目标")
    button(page, "收起新建").tap()
    card = page.locator(".goal-row", has_text=GOAL)
    card.get_by_role("button", name="加到今日", exact=True).tap()
    page.get_by_label("第一步待办", exact=True).fill("核对录音设备")
    button(page, "加入今日").tap()
    link(page, "查看待办 →").tap()
    target = page.locator(".action-item", has_text="核对录音设备")
    expect(target).to_be_focused()
    expect(target).to_be_in_viewport(ratio=1)
    assert page.url.endswith("#" + target.get_attribute("id"))
    capture(page, screens, "goal-jump")
    page.go_back()
    expect(card.get_by_role("button", name="加到今日", exact=True)).to_be_focused()
    print("PASS collapsing mobile create form retains input, new action targeted and focused")



def check_board(page, base, screens):
    visit(page, base, "board")
    jump = page.get_by_role("group", name="定位看板列")
    expect(jump).to_be_visible()
    jump.get_by_role("button", name="进行中").tap()
    expect(page.locator("#column-doing")).to_be_focused()
    expect(page.locator("#column-doing .kanban-col-head")).to_be_in_viewport()
    button(page, "月度规划").tap()
    expect(page.locator(".kcard")).to_have_count(1)
    page.locator(".kcard").get_by_role("link", name=GOAL).tap()
    expect(page.locator(".goal-row.goal-selected")).to_be_visible()
    page.go_back()
    expect(button(page, "月度规划")).to_have_attribute("aria-pressed", "true")
    button(page, "周任务").tap()
    expect(jump).to_be_visible()
    button(page, "开始").first.tap()
    expect(page.locator("#column-doing .kcard")).to_have_count(1)
    jump.get_by_role("button", name="进行中").tap()
    expect(page.locator("#column-doing .kcard")).to_be_in_viewport()
    capture(page, screens, "board-jump")
    print("PASS long board column shortcuts, progress update and filter restoration")


def run(browser, base, screens):
    errors = []
    blocked = []

    def new_page():
        page = browser.new_page(viewport={"width": 390, "height": 844}, locale="zh-CN", is_mobile=True,
                                has_touch=True, device_scale_factor=1, color_scheme="light", service_workers="block")
        page.set_default_timeout(8000)
        page.on("pageerror", lambda e: errors.append(str(e)))

        def local(route):
            url = route.request.url
            if url.startswith((base + "/", "data:", "blob:")):
                route.continue_()
            else:
                blocked.append(urlparse(url).hostname)
                route.abort()

        page.route("**/*", local)
        return page

    first = new_page()
    check_records(first, base, screens)
    first.context.close()
    page = new_page()
    headers = register(page, base, "layout-ui")
    expect(button(page, "从计划挑选")).to_have_count(0)
    capture(page, screens, "new-account")
    check_lazy_planning(page)
    visit(page, base, "goals")
    expect(page.get_by_label("目标名称", exact=True)).to_be_visible()
    request = seed(page, base, headers)
    check_matrix(page, base, screens)
    check_navigation(page, base, screens)
    check_actions(page, base, request, screens)
    check_board(page, base, screens)
    page.context.close()
    assert not blocked and not errors, (blocked, errors)
    print("PASS no external browser request or page error, Chrome", browser.version)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--screens", type=Path, help="Optional directory for synthetic screenshots and layout measurements")
    options = parser.parse_args()
    if options.screens:
        options.screens.mkdir(parents=True, exist_ok=True)
    with browser_scratch(prefix="lifeos-ui-") as temp, isolated_server(Path(temp).resolve()) as url:
        with sync_playwright() as playwright, playwright.chromium.launch(channel="chrome") as chrome:
            run(chrome, url, options.screens)
