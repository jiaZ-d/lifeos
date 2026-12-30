"""Run against a built frontend, disposable local FastAPI server and fresh Chrome profile."""
import asyncio
import datetime as dt
import gc
import json
import sqlite3
from contextlib import closing
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import uvicorn
from playwright.sync_api import Page, expect, sync_playwright

REPO = Path(__file__).resolve().parents[3]


@contextmanager
def browser_scratch(**options):
    """Windows can release the final SQLite handle shortly after the server exits."""
    temp = tempfile.TemporaryDirectory(**options)
    try:
        yield temp.name
    finally:
        for attempt in range(12):
            try:
                temp.cleanup()
                break
            except PermissionError as exc:
                if getattr(exc, "winerror", None) != 32 or attempt == 11:
                    raise
                gc.collect()
                time.sleep(0.2)


@contextmanager
def isolated_server(root: Path):
    if any(key.upper().startswith("LIFEOS_") for key in os.environ):
        raise RuntimeError("Remove LIFEOS_* overrides before running the isolated test.")
    apps = root / "apps"
    shutil.copytree(REPO / "apps/server/app", apps / "server/app",
                    ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(REPO / "apps/web/dist", apps / "web/dist")
    sys.path.insert(0, str(apps / "server"))
    from app.config import DATA_DIR
    if DATA_DIR.resolve() != root / "data":
        raise RuntimeError("Unexpected data directory")
    from app.db import engine
    from app.main import app

    # Bind once so another local process cannot take the test port between checks.
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))

        async def serve():
            app.state.browser_test_loop = asyncio.get_running_loop()
            try:
                await server.serve(sockets=[sock])
            finally:
                await engine.dispose()

        # A cancelled Chrome fetch can reset a Windows proactor socket while
        # it shuts down, leaving Server.wait_closed() waiting for its detach.
        # This thread serves sockets only. Keep Playwright's subprocess loop unchanged.
        loop_factory = asyncio.SelectorEventLoop if sys.platform == "win32" else None
        thread = threading.Thread(target=lambda: asyncio.run(serve(), loop_factory=loop_factory), daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 15
            while not server.started:
                if not thread.is_alive() or time.monotonic() > deadline:
                    raise RuntimeError("Test server failed to start")
                time.sleep(0.05)
            assert (DATA_DIR / "lifeos.db").is_file()
            yield f"http://127.0.0.1:{sock.getsockname()[1]}"
        finally:
            server.should_exit = True
            thread.join(timeout=15)
            if thread.is_alive():
                raise RuntimeError('Test server did not stop before cleanup')


def run_planning_job(root, day, *, backdate_grant=None):
    """Run the real 02:00 job on the disposable server's event loop."""
    from app.config import DATA_DIR
    from app.main import app, run_daily_jobs

    loop = app.state.browser_test_loop
    if DATA_DIR.resolve() != root / "data" or not loop.is_running():
        raise RuntimeError("Expected the isolated browser server")
    if backdate_grant is not None:
        # The daily run starts the day after opt-in. Only move the synthetic
        # grant, never the machine clock or the timestamps of the user's work.
        with closing(sqlite3.connect(root / "data/lifeos.db")) as db:
            changed = db.execute("UPDATE goal_auto_plans SET starts_on=? WHERE goal_id=?",
                                 (day.isoformat(), backdate_grant))
            assert changed.rowcount == 1
            db.commit()
    job = run_daily_jobs(dt.datetime.combine(day, dt.time(2)))
    return asyncio.run_coroutine_threadsafe(job, loop).result(timeout=20)


def run_flow(page: Page, base: str, root: Path):
    errors = []
    page.on("pageerror", lambda error: errors.append(error))
    page.set_default_timeout(10000)

    def btn(name):
        return page.get_by_role("button", name=name, exact=True)

    def nav(name):
        page.get_by_role("link", name=name, exact=True).click()

    def register(username):
        btn("注册新用户").click()
        page.locator("[autocomplete=username]").fill(username)
        page.locator("[type=password]").fill("LifeOS-test123")
        btn("注册并登录").click()
        page.get_by_label("待办名称").wait_for()

    def unlock(pin):
        btn("解锁查看").click()
        page.get_by_label("输入 PIN").fill(pin)
        btn("解锁").click()

    assert page.request.get(base + "/api/health").json()["status"] == "ok"
    page.goto(base)
    register("e2e-owner")
    page.wait_for_function("!!navigator.serviceWorker.controller")
    page.get_by_role("link", name="用户管理").wait_for()
    nav('目标')
    page.get_by_label('目标名称').fill('阅读计划')
    btn('添加目标').click()
    btn('加到今日').click()
    page.get_by_label('第一步待办').fill('阅读十页')
    btn('加入今日').click()
    page.get_by_text('查看待办 →').click()
    page.locator('.action-item input').click()
    page.locator('.action-item.done').wait_for()
    btn('记用时').click()
    page.get_by_label('实际用时（分钟）').fill('26')
    btn('保存用时').click()
    btn('实际 26 分钟').wait_for()
    page.reload()
    btn('实际 26 分钟').wait_for()
    page.locator('.action-item.done input').click()
    expect(page.get_by_role('dialog')).to_contain_text('保留已记录的 26 分钟')
    btn('取消').click()
    btn('实际 26 分钟').wait_for()
    review = page.get_by_label('每日自动 AI 复盘')
    expect(review).not_to_be_checked()
    review.check()
    expect(review).to_be_enabled()
    page.reload()
    expect(review).to_be_checked()
    review.uncheck()
    expect(review).to_be_enabled()
    nav('看板')
    btn('目标').click()
    page.locator('.kcard').get_by_text('阅读计划', exact=True).wait_for()
    nav('时间轴')
    page.get_by_text('阅读十页', exact=False).wait_for()
    print('PASS goal, action, board and timeline')

    nav('目标')
    page.get_by_label('目标名称').fill('跑步里程')
    page.get_by_label('进度计算方式').select_option('numeric')
    page.get_by_label('目标值').fill('100')
    page.get_by_label('目标单位').fill('公里')
    btn('添加目标').click()
    card = page.locator('.goal-row', has_text='跑步里程')
    card.get_by_role('button', name='进度复盘', exact=True).click()
    card.get_by_label('当前累计值').fill('35')
    card.get_by_role('button', name='更新进度').click()
    card.get_by_text('实际 35%', exact=True).wait_for()
    card.get_by_role('button', name='AI 调整建议').click()
    card.get_by_text('模型未返回有效建议', exact=False).wait_for()
    card.get_by_label('复盘建议').fill('绕公园跑两公里')
    card.get_by_role('button', name='采纳并加入今日').click()
    card.get_by_text('今日已采纳建议', exact=False).wait_for()
    page.reload()
    card.get_by_role('button', name='进度复盘').click()
    card.get_by_text('今日已采纳建议', exact=False).wait_for()
    card.locator('.review-outcomes summary').click()
    expect(card.locator('.review-outcomes')).to_contain_text('1 项观察中')
    page.locator('.review-week summary').click()
    expect(page.locator('.review-week summary')).to_contain_text('已采纳 1 项')
    page.set_viewport_size({"width": 390, "height": 820})
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
    page.set_viewport_size({"width": 1280, "height": 850})
    card.get_by_role('link', name='查看今日待办 →').click()
    page.get_by_text('绕公园跑两公里', exact=True).wait_for()
    page.get_by_role('link', name='来自复盘').click()
    card.get_by_text('今日已采纳建议', exact=False).wait_for()
    print('PASS mobile weekly review, numeric goal, fallback, edited action and decision persistence')

    nav('设置')
    btn('PIN 与加密').click()
    page.get_by_label('设置 PIN').fill('572684')
    page.get_by_label('确认新 PIN').fill('572684')
    btn('保存 PIN').click()
    page.get_by_text('PIN 已保存', exact=True).wait_for()
    nav('记录')
    page.get_by_label('标题（可空）').fill('私密标题')
    page.get_by_placeholder('记录内容…').fill('原始内容')
    page.get_by_placeholder('空格分隔').fill('tag1 tag2')
    page.reload()
    expect(page.get_by_placeholder('记录内容…')).to_have_value('原始内容')
    page.get_by_label('私密', exact=True).check()
    assert not page.evaluate("Object.keys(localStorage).some(k => k.endsWith(':records'))")
    page.get_by_label('PIN', exact=True).fill('572684')
    page.locator('input[type=file]').set_input_files({
        'name': 'proof.txt', 'mimeType': 'text/plain', 'buffer': b'hello lifeos',
    })
    btn('保存').click()
    unlock('123456')
    page.get_by_text('PIN 不正确，请重试。').wait_for()
    page.get_by_label('输入 PIN').fill('572684')
    btn('解锁').click()
    page.get_by_text('原始内容').wait_for()
    btn('编辑这条记录').click()
    expect(page.get_by_label('标题（可空）')).to_have_value('私密标题')
    expect(page.get_by_placeholder('记录内容…')).to_have_value('原始内容')
    expect(page.get_by_placeholder('空格分隔')).to_have_value('tag1 tag2')
    page.get_by_placeholder('记录内容…').fill('修改后的内容')
    page.get_by_label('PIN', exact=True).fill('572684')
    btn('保存修改').click()
    btn('解锁查看').wait_for()
    expect(page.get_by_text('proof.txt')).to_have_count(0)
    page.reload()
    unlock('572684')
    page.get_by_text('修改后的内容').wait_for()
    page.get_by_text('私密标题').wait_for()
    page.get_by_text('tag1').wait_for()
    page.reload()
    page.get_by_label('搜索关键词').fill('修改后的')
    page.get_by_label('含私密').check()
    page.get_by_label('PIN', exact=True).fill('572684')
    btn('搜索').click()
    page.get_by_text('修改后的内容').wait_for()
    btn('返回列表').click()
    btn('解锁查看').wait_for()
    print('PASS private entry, wrong PIN retry, edit, relock, search')

    nav('统计')
    expect(page.locator('.chart canvas')).to_have_count(2)
    expect(page.locator('.impact')).to_contain_text('1 项仍在观察中')
    analysis = page.get_by_role('region', name='执行分析')
    expect(analysis.locator('.stat-grid')).to_contain_text('26 分钟')
    for days in (7, 90):
        with page.expect_response(lambda r: f'/api/stats/execution?days={days}&' in r.url):
            btn(f'近 {days} 天').click()
        expect(analysis.locator('.allocation-line', has_text='阅读计划')).to_contain_text('26 分钟')
    page.set_viewport_size({'width': 390, 'height': 844})
    analysis.locator('.execution-log > summary').click()
    btn('实际 26 分钟').click()
    page.get_by_label('实际用时（分钟）').fill('32')
    btn('保存用时').click()
    expect(analysis.locator('.stat-grid')).to_contain_text('32 分钟')
    btn('实际 32 分钟').click()
    page.get_by_label('实际用时（分钟）').fill('')
    btn('清除记录').click()
    expect(analysis.locator('.allocation-line', has_text='阅读计划')).to_contain_text('已记 0/1 项')
    print('PASS execution review, actual time, reload, range, mobile edit and clear')
    page.wait_for_function("document.documentElement.scrollWidth <= innerWidth")
    assert page.locator('.heatmap-scroll').evaluate("e=>e.scrollWidth > e.clientWidth")
    page.set_viewport_size({'width': 1280, 'height': 820})
    nav('未来推演')
    btn('生成 10 年推演').click()
    page.get_by_text('两种情景', exact=True).wait_for()

    # 本地模板没有雷达数值。只为第二次推演注入测试数据，验证图表渲染。
    def radar(route):
        response = route.fetch()
        obj = response.json()
        obj['report']['radar'] = {'health': [5, 6], 'career': [6, 8], 'growth': [5, 8], 'finance': [5, 7]}
        route.fulfill(response=response, json=obj)

    page.route('**/api/projections', radar, times=1)
    btn('生成 10 年推演').click()
    page.locator('.chart canvas').wait_for()
    print('PASS charts, 390px mobile heatmap, projection')

    nav('知识库')
    btn('新建领域').first.click()
    page.get_by_label('领域名称').fill('阅读')
    page.get_by_label('领域名称').press('Enter')
    btn('在「阅读」下新建笔记本').click()
    page.get_by_label('笔记本名称').fill('书摘')
    page.get_by_label('笔记本名称').press('Enter')
    btn('写笔记').click()
    page.get_by_label('笔记标题').fill('读书笔记')
    editor = page.locator('.vditor [contenteditable=true]:visible').first
    editor.click()
    page.keyboard.insert_text('书中摘录')
    page.get_by_role('tab', name='笔记列表').click()
    btn('写笔记').click()
    page.get_by_label('笔记标题').fill('第二份草稿')
    page.reload()
    expect(page.get_by_label('笔记标题')).to_have_value('第二份草稿')
    page.get_by_role('tab', name='读书笔记').click()
    expect(page.get_by_label('笔记标题')).to_have_value('读书笔记')
    expect(editor).to_contain_text('书中摘录')
    btn('保存笔记').click()
    page.locator('.kb-article').get_by_text('书中摘录').wait_for()
    page.reload()
    expect(page.get_by_label('笔记标题')).to_have_value('第二份草稿')
    expect(page.get_by_role('tab', name='读书笔记')).to_have_count(0)
    btn('保存笔记').click()
    page.locator('.kb-article').wait_for()
    assert not page.evaluate("Object.keys(localStorage).some(k => k.endsWith(':knowledge'))")
    print('PASS knowledge drafts and save cleanup')

    btn('编辑笔记').click()
    page.get_by_label('笔记标题').fill('本机修改')
    headers = {"Authorization": "Bearer " + page.evaluate("localStorage.getItem('lifeos_token')")}
    tree_url = base + '/api/knowledge/tree'
    def titles():
        tree = page.request.get(tree_url, headers=headers).json()
        return {note['title']: note['id'] for domain in tree for folder in domain['folders']
                for note in folder['notes']}

    original = titles()['第二份草稿']
    changed = page.request.put(f"{base}/api/knowledge/notes/{original}", headers=headers,
                               data={"title": "另一窗口修改"})
    assert changed.ok
    btn('保存笔记').click()
    page.get_by_text('笔记已有新版本', exact=False).wait_for()
    expect(page.get_by_label('笔记标题')).to_have_value('本机修改')
    page.reload()
    expect(page.get_by_label('笔记标题')).to_have_value('本机修改')
    btn('核对版本').click()
    compare = page.get_by_role('region', name='版本差异')
    expect(compare).to_contain_text('另一窗口修改')
    expect(compare).to_contain_text('本机修改')
    btn('返回草稿').click()
    btn('另存为新笔记').click()
    page.locator('.kb-article').wait_for()
    versions = titles()
    assert versions['另一窗口修改'] == original and versions['本机修改'] != original
    print('PASS stale note protection and save as copy')

    nav('设置')
    btn('API 令牌').click()
    page.get_by_placeholder('用途名称').fill('E2E')
    btn('生成令牌').click()
    key = page.locator('.token-plain').inner_text()
    btn('我已保存').click()

    def mcp():
        response = page.request.post(
            base + '/mcp', headers={'Authorization': 'Bearer ' + key},
            data={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                  'params': {'name': 'list_goals', 'arguments': {}}},
        )
        return response.json()['result']

    assert not mcp()['isError']
    btn('吊销').click()
    page.get_by_role('dialog').get_by_role('button', name='吊销').click()
    page.get_by_text('已吊销', exact=True).wait_for()
    assert mcp()['isError']
    btn('成长等级').click()
    btn('API 令牌').click()
    page.locator('.audit-credential', has_text='E2E').first.wait_for()
    print('PASS MCP token create, call, revoke and audit')

    btn('数据备份').click()
    expect(page.get_by_text('WebDAV', exact=False)).to_have_count(0)
    btn('立即备份到本机').click()
    page.get_by_text('已在本地备份', exact=False).wait_for()
    page.locator('summary', has_text='各账户最近备份').click()
    page.get_by_text('演练通过 ·', exact=False).first.wait_for()
    btn('重新演练').first.click()
    page.get_by_text('的恢复演练通过。', exact=False).wait_for()
    print('PASS isolated backup replay and manual recheck')
    with page.expect_download() as download:
        btn('下载备份').click()
    assert download.value.path().stat().st_size > 0
    with page.expect_request("**/api/stats/restore-progress"):
        btn('检查并生成恢复包').click()
    expect(page.locator('.recovery-check')).to_contain_text('当前账户恢复演练通过')
    expect(page.locator('.recovery-check')).to_contain_text('文件与上次恢复演练通过的版本一致')
    with page.expect_download() as verified:
        page.get_by_role('link', name='下载已验证恢复包').click()
    path = root / 'sample.db'
    verified.value.save_as(path)
    print('PASS personal recovery check and download')
    nav('记录')
    page.get_by_placeholder('记录内容…').fill('账号独立草稿')
    btn('退出登录').click()
    register("e2e-restore")
    expect(page.get_by_role('link', name='用户管理')).to_have_count(0)
    nav('设置')
    btn('数据备份').click()
    page.get_by_label('备份文件', exact=True).set_input_files(path)
    expect(page.get_by_text('备份大小', exact=False)).to_contain_text('个附件与图片')
    expect(page.get_by_text("批计划与调整", exact=False)).to_contain_text("待办与收件箱回执")
    expect(page.get_by_text("段用时 ·", exact=False)).to_contain_text("成果步骤关联")
    with page.expect_request("**/api/stats/restore-progress"):
        btn('确认恢复').click()
    page.get_by_text('恢复完成。', exact=False).wait_for()
    nav('记录')
    expect(page.get_by_placeholder('记录内容…')).to_have_value('')
    unlock('572684')
    page.get_by_text('修改后的内容').wait_for()
    btn('proof.txt').click()
    page.get_by_label('输入 PIN').fill('572684')
    with page.expect_download() as download:
        btn('下载').click()
    assert download.value.path().read_bytes() == b'hello lifeos'
    nav('今日')
    page.locator('.action-item.done').wait_for()
    print('PASS backup preview, restore, PIN, file and completed action')

    page.goto(base + '/api/health')
    assert not page.evaluate('''async()=>!!(await caches.match('/api/health'))''')
    page.goto(base)
    # Let the initial request settle before we fail the one issued by reload.
    page.get_by_label("待办名称").wait_for()
    page.route('**/api/auth/me', lambda route: route.fulfill(status=503), times=1)
    page.reload()
    btn('重试').click()
    page.get_by_label('待办名称').wait_for()
    page.evaluate("localStorage.setItem('lifeos_token', 'expired-test-session')")
    page.reload()
    page.wait_for_url(base + '/login')
    assert not page.evaluate("localStorage.getItem('lifeos_token')")
    page.locator('[autocomplete=username]').fill('e2e-restore')
    page.locator('[type=password]').fill('LifeOS-test123')
    btn('登录').click()
    page.locator('.action-item.done').wait_for()
    print('PASS PWA navigation, retry, expired session and login')

    btn('退出登录').click()
    register("e2e-planning")
    headers = {"Authorization": "Bearer " + page.evaluate("localStorage.getItem('lifeos_token')")}
    goal = page.request.post(base + "/api/goals", headers=headers, data={"title": "写作计划"}).json()
    task = {"goal_id": goal["id"], "granularity": "week"}
    assert page.request.post(base + "/api/tasks", headers=headers, data={**task, "title": "校对"}).ok
    current = page.request.get(base + "/api/goals", headers=headers).json()[0]
    grant = page.request.put(base + f"/api/goals/{goal['id']}/auto-plan", headers=headers,
                             data={"enabled": True, "version": current["version"]})
    assert grant.ok, grant.status
    day = dt.date.today()
    assert run_planning_job(root, day, backdate_grant=goal["id"]).get("auto_plan")
    assert page.request.post(base + "/api/tasks", headers=headers, data={**task, "title": "初稿"}).ok
    assert not run_planning_job(root, day).get("auto_plan")
    page.reload()
    expect(page.locator('.action-item')).to_have_count(1)
    expect(page.locator('.action-item')).to_contain_text('校对')
    btn('从计划挑选').click()
    expect(page.get_by_label('第 1 项标题')).to_have_value('推进：初稿')
    btn('确认加入今日').click()
    expect(page.locator('.action-item')).to_have_count(2)
    page.reload()
    expect(page.locator('.action-copy .muted', has_text='写作计划 · 自动排程')).to_have_count(1)
    draft = page.locator('.action-item', has_text='初稿').locator('input')
    draft.click()
    expect(draft).to_be_checked()
    page.locator('.action-item.done').wait_for()
    btn('撤销').click()
    expect(page.locator('.action-item')).to_have_count(1)
    page.reload()
    expect(page.locator('.action-item.done')).to_contain_text('初稿')
    expect(page.locator('.action-item')).to_have_count(1)
    print('PASS authorized daily job, manual addition, reload, selective undo and no duplicate')
    page.set_viewport_size({"width": 390, "height": 820})
    page.locator('.plan-budget summary').click()
    page.get_by_label('每日时间预算（分钟）').fill('45')
    btn('保存预算').click()
    expect(page.locator('.plan-budget summary')).to_contain_text('剩余 15 分钟')
    page.locator('.plan-budget summary').click()
    btn('从计划挑选').click()
    expect(page.get_by_role('dialog')).to_contain_text('1 项超出剩余预算')
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
    page.get_by_text('剩余预算不足。', exact=False).wait_for()
    page.get_by_role('dialog').get_by_role('button', name='取消').click()
    expect(page.locator('.action-item')).to_have_count(1)
    print('PASS mobile budget, plan preview and time limit')
    expect(page.locator('.plan-budget')).to_contain_text('满 3 天')
    page.set_viewport_size({"width": 1280, "height": 850})
    # Finishing a scheduled work session alone must not close the task.
    nav('看板')
    writing = page.locator('.kcard', has_text='初稿')
    expect(writing).to_contain_text('已推进 1 次')
    expect(page.locator('.kanban .col').nth(1)).to_contain_text('初稿')
    writing.get_by_role('button', name='完成', exact=True).click()
    expect(page.locator('.kanban .col').nth(2)).to_contain_text('初稿')
    print('PASS explicit completion after scheduled work before choosing the next task')
    nav('目标')
    page.locator('.review-week summary').click()
    btn('生成下周计划').click()
    page.set_viewport_size({"width": 390, "height": 820})
    expect(page.get_by_label('写作计划的待办')).to_have_value('推进：校对')
    page.get_by_label('写作计划的分钟数').fill('60')
    expect(btn('确认加入下周 · 1 项')).to_be_disabled()
    expect(page.locator('.week-plan')).to_contain_text('超出预算 15 分钟')
    page.get_by_label('写作计划的待办').fill('校对文章末段')
    page.get_by_label('写作计划的日期').select_option(index=4)
    page.get_by_label('写作计划的分钟数').fill('20')
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
    btn('确认加入下周 · 1 项').click()
    expect(page.locator('.week-existing')).to_contain_text('校对文章末段')
    page.reload()
    page.locator('.review-week summary').click()
    expect(page.locator('.week-existing')).to_contain_text('校对文章末段')
    expect(btn('生成下周计划')).to_have_count(0)
    print('PASS mobile next week preview, budget refusal, edited confirmation and persistence')
    today = page.request.get(base + "/api/today", headers=headers).json()["date"]
    action = page.request.post(base + "/api/actions", headers=headers, data={
        "title": "多次顺延", "minutes": 45, "goal_id": goal["id"],
    }).json()
    for delta in (1, 2, 0):
        day = dt.date.fromisoformat(today) + dt.timedelta(days=delta)
        response = page.request.put(base + "/api/actions/" + str(action["id"]), headers=headers,
                                    data={"date": day.isoformat()})
        assert response.ok
    page.goto(base)
    btn('调整这一步').click()
    dialog = page.get_by_role('dialog')
    dialog.get_by_label('下一步', exact=True).fill('只写开头')
    expect(dialog.get_by_label('预计分钟数')).to_have_value('15')
    btn('保存调整').click()
    expect(page.locator('.action-item', has_text='只写开头')).to_contain_text('已顺延 2 次')
    print('PASS resize repeatedly postponed action')

    # Backdate sample records only inside this test's disposable database.
    goal = page.request.post(base + "/api/goals", headers=headers, data={
        "title": "阅读量", "tracking": "numeric", "target": 100}).json()
    with closing(sqlite3.connect(root / "data/lifeos.db")) as conn:
        owner = conn.execute("SELECT user_id FROM goals WHERE id=?", (goal["id"],)).fetchone()[0]
        plan = json.dumps({"status": "active", "tracking": "numeric", "target": 100, "task_count": 0,
                           "deadline": None, "unit": None})
        for n in range(1, 5):
            past = dt.date.fromisoformat(today) - dt.timedelta(weeks=n)
            stamp = str(past) + " 12:00:00"
            sample = conn.execute(
                "INSERT INTO actions (user_id,goal_id,title,status,date,minutes,actual_minutes,original_minutes,"
                "done_at,postpone_count,created_at,updated_at) VALUES (?,?,?,'done',?,15,30,15,?,0,?,?)",
                (owner, goal["id"], "读书", str(past), stamp, stamp, stamp))
            conn.execute("INSERT INTO goal_snapshots (user_id,goal_id,day,actual,plan,decision,action_id)"
                         " VALUES (?,?,?,0,?,?,?)", (owner, goal["id"], str(past), plan,
                                                     "accepted" if n == 4 else None, sample.lastrowid))
        conn.commit()
    page.set_viewport_size({"width": 1280, "height": 850})
    nav('统计')
    expect(page.locator('.impact')).to_contain_text('共 120 分钟')
    page.locator('.impact summary').click()
    expect(page.locator('.impact')).to_contain_text('按期完成 1 / 1 项')
    page.set_viewport_size({"width": 390, "height": 820})
    page.wait_for_function("document.documentElement.scrollWidth <= window.innerWidth + 1")
    assert page.locator('.impact').evaluate("e => e.scrollWidth <= e.clientWidth + 1")
    page.locator('.impact').get_by_role('link', name='阅读量 →').click()
    page.locator('.review-week summary').click()
    expect(page.locator('.week-plan')).to_contain_text('共 120 分钟')
    btn('生成下周计划').click()
    expect(page.get_by_label('阅读量的分钟数')).to_have_value('30')
    expect(page.locator('.week-calibration')).to_contain_text('原估 15 分钟')
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
    page.locator('.week-plan').get_by_role('button', name='取消').click()
    page.get_by_label('根据近 8 周记录调整草案').uncheck()
    expect(page.locator('.week-plan')).to_contain_text('按基础规则')
    btn('生成下周计划').click()
    expect(page.get_by_label('阅读量的分钟数')).to_have_value('15')
    print('PASS mobile review outcomes, persistent effort and adaptive scheduling switch')
    page.goto(base)
    quick = page.locator('.quick-capture')
    expect(page.get_by_role('heading', name='今日工作台')).to_be_visible()
    expect(page.locator('.today-focus')).to_contain_text('写作计划')
    page.get_by_label('待办名称').fill('下周三 复习半小时')
    expect(quick.locator('.capture-preview')).to_contain_text('30 分钟')
    next_wed = dt.date.fromisoformat(today)
    next_wed += dt.timedelta(days=9 - next_wed.weekday())
    expect(page.get_by_label('待办日期')).to_have_value(str(next_wed))
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
    btn('添加待办').click()
    expect(page.get_by_label('待办名称')).to_have_value('')
    btn('随手记').click()
    page.get_by_label('随手记内容').fill('阅读随笔 一个半小时')
    quick.get_by_label('关联目标').select_option(label='阅读量')
    expect(quick).to_contain_text('同时记录用时 90 分钟')
    page.reload()
    expect(page.get_by_label('随手记内容')).to_have_value('阅读随笔 一个半小时')
    expect(quick.get_by_label('关联目标')).to_have_value(str(goal['id']))
    btn('保存记录').click()
    page.get_by_text('已保存到「记录 · 学习」。').wait_for()
    journal = page.request.get(base + '/api/entries?category=study', headers=headers).json()
    assert len(journal) == 1 and journal[0]['goal_id'] == goal['id'] and not journal[0]['ai_allowed']
    assert journal[0]['extra_json']['minutes'] == 90
    other_window = page.context.new_page()
    other_window.goto(base)
    other_window.get_by_label('待办名称').fill('从已关闭的窗口恢复')
    other_window.close()
    quick.locator('.draft-shelf summary').click()
    quick.get_by_role('button', name='在此恢复').click()
    expect(page.get_by_label('待办名称')).to_have_value('从已关闭的窗口恢复')
    page.get_by_label('待办名称').fill('')
    print('PASS mobile workspace, Chinese date, quick record, closed window draft and local defaults')

    page.set_viewport_size({"width": 1280, "height": 850})
    nav('知识库')
    btn('新建领域').first.click()
    page.get_by_label('领域名称').fill('项目')
    page.get_by_label('领域名称').press('Enter')
    btn('在「项目」下新建笔记本').click()
    page.get_by_label('笔记本名称').fill('资料')
    page.get_by_label('笔记本名称').press('Enter')
    btn('写笔记').click()
    page.get_by_label('笔记标题').fill('阅读素材')
    page.get_by_label('关联目标').select_option(label='阅读量')
    editor.click()
    page.keyboard.insert_text('上下文内容')
    btn('保存笔记').click()
    page.locator('.kb-document-heading .goal-ref').click()
    materials = page.locator('.goal-materials')
    expect(materials.locator('.material-row')).to_have_count(2)
    materials.get_by_text('阅读素材', exact=True).click()
    expect(page.locator('.kb-article')).to_contain_text('上下文内容')
    page.locator('.kb-document-heading .goal-ref').click()
    materials.get_by_text('阅读随笔 一个半小时').click()
    expect(page.locator('.entry-item')).to_have_count(1)
    btn('编辑这条记录').click()
    expect(page.get_by_label('关联目标')).to_have_value(str(goal['id']))
    page.get_by_label('关联目标').select_option('')
    btn('保存修改').click()
    expect(page.locator('.entry-item .goal-ref')).to_have_count(0)
    print('PASS goal, note and entry links, deep navigation and detach')

    with closing(sqlite3.connect(root / "data/lifeos.db")) as conn:
        start = dt.date.fromisoformat(today) - dt.timedelta(days=dt.date.fromisoformat(today).weekday() + 7)
        conn.execute("UPDATE actions SET week_start=?,week_base_minutes=15,week_suggested_minutes=28,"
                     "original_minutes=22 WHERE goal_id=? AND date=?", (str(start), goal["id"],
                                                                       str(dt.date.fromisoformat(today) - dt.timedelta(weeks=1))))
        conn.commit()
    nav('今日')
    page.get_by_role('link', name='回顾上周 →').click()
    results = page.locator('.week-results')
    expect(results.locator('.week-errors')).to_contain_text('15 分钟')
    expect(results.locator('.week-errors')).to_contain_text('2 分钟')
    results.locator('summary').click()
    results.get_by_role('button', name='实际 30 分钟').click()
    page.get_by_label('实际用时（分钟）').fill('31')
    btn('保存用时').click()
    expect(results.locator('.week-errors')).to_contain_text('3 分钟')
    results.get_by_role('button', name='本周', exact=True).click()
    expect(results).to_contain_text('这周没有可追踪的计划')
    results.get_by_role('link', name='安排下周 →').click()
    expect(page.locator('.week-plan')).to_be_visible()
    print('PASS weekly plan review, time correction and next plan link')

    nav('统计')
    page.get_by_role('link', name='月季回顾', exact=True).click()
    expect(page.locator('.period-select')).to_have_count(6)
    expect(page.locator('.period-detail')).to_contain_text('阅读量')
    btn('季度').click()
    expect(page.locator('.period-select')).to_have_count(4)
    page.set_viewport_size({"width": 390, "height": 844})
    page.locator('.period-select').nth(1).click()
    expect(page.locator('.period-select').nth(1)).to_have_attribute('aria-pressed', 'true')
    expect(page.locator('.period-detail')).to_contain_text('完成待办')
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
    btn('月度').click()
    expect(page.locator('.period-select')).to_have_count(6)
    expect(page.get_by_label('今日时间建议')).to_contain_text('已安排')
    page.locator('.period-detail').get_by_role('link', name='阅读量', exact=True).click()
    expect(page).to_have_url(base + '/goals?review=' + str(goal['id']))
    expect(page.locator('.review-history')).to_be_visible()
    print('PASS monthly and quarterly review, mobile period selection and decision link')
    assert not errors, errors


def main():
    scratch = REPO / ".tmp-run"
    scratch.mkdir(exist_ok=True)
    with browser_scratch(dir=scratch, prefix="e2e-") as temp:
        root = Path(temp).resolve()
        with isolated_server(root) as base, sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel="chrome")
            try:
                with browser.new_context() as context:
                    run_flow(context.new_page(), base, root)
            finally:
                browser.close()


if __name__ == "__main__":
    main()
