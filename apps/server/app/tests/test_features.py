"""集成轮新增功能的后端回归：循环任务、奖励愿望清单、成就、自动备份、MCP。"""
import datetime as dt
import json
import uuid
from pathlib import Path

import pytest
from asgi_lifespan import LifespanManager
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.main import app

_RUN_TMP = Path(__file__).resolve().parents[3] / ".tmp-run"


@pytest.fixture
async def client(monkeypatch):
    test_dir = _RUN_TMP / uuid.uuid4().hex[:8]
    test_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LIFEOS_DATABASE_URL", f"sqlite+aiosqlite:///{test_dir.as_posix()}/test.db")
    monkeypatch.setenv("LIFEOS_FILES_DIR", str(test_dir / "files"))
    # 备份设置与备份目录都指向隔离目录，避免测试写入真实 config/ 与 data/
    from app.services import backup_auto

    backup_dir = test_dir / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(backup_auto, "SETTINGS_PATH", test_dir / "backup.json")
    monkeypatch.setattr(backup_auto, "backups_dir", lambda: backup_dir)
    import app.db as appdb
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    eng = create_async_engine(f"sqlite+aiosqlite:///{test_dir.as_posix()}/test.db")
    appdb.engine = eng
    appdb.SessionLocal = async_sessionmaker(eng, expire_on_commit=False)
    async with LifespanManager(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as c:
            yield c
    await eng.dispose()
    import shutil

    shutil.rmtree(test_dir, ignore_errors=True)


async def _register(client: AsyncClient, username="alice"):
    r = await client.post("/api/auth/register", json={"username": username, "password": "pass123456"})
    assert r.status_code == 200, r.text
    return r.json()


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


# ---------- 循环任务 ----------


async def test_recurring_todo_spawns_next_occurrence(client):
    account = await _register(client)
    token, headers = account["token"], _auth(account["token"])
    today = dt.date.today()

    r = await client.post("/api/actions", json={
        "title": "慢跑三公里", "minutes": 30, "date": str(today), "recurrence": "weekly",
    }, headers=headers)
    assert r.status_code == 200, r.text
    action = r.json()
    assert action["recurrence"] == "weekly"

    r = await client.post(f"/api/actions/{action['id']}/complete", headers=headers)
    assert r.status_code == 200

    today_list = (await client.get("/api/today", headers=headers)).json()
    titles_today = [a["title"] for a in today_list["actions"]]
    # 本条已完成，下周的同名循环还未生成
    r = await client.get("/api/actions", params={"status": "open"}, headers=headers)
    open_items = r.json()
    next_day = today + dt.timedelta(days=7)
    assert any(a["title"] == "慢跑三公里" and a["date"] == str(next_day) for a in open_items)

    # 重复完成同一循环不会堆积：完成下一次后，再下一次只生成一条
    spawned = next(a for a in open_items if a["date"] == str(next_day))
    await client.post(f"/api/actions/{spawned['id']}/complete", headers=headers)
    r = await client.get("/api/actions", params={"status": "open"}, headers=headers)
    later = [a for a in r.json() if a["title"] == "慢跑三公里" and a["date"] >= str(next_day + dt.timedelta(days=1))]
    assert len(later) == 1
    assert today_list is not None and titles_today is not None  # keep names referenced


async def test_monthly_recurrence_clamps_to_month_end(client):
    account = await _register(client, "monthly")
    headers = _auth(account["token"])
    r = await client.post("/api/actions", json={
        "title": "月末复盘", "date": "2027-01-31", "recurrence": "monthly",
    }, headers=headers)
    action_id = r.json()["id"]
    await client.post(f"/api/actions/{action_id}/complete", headers=headers)
    r = await client.get("/api/actions", params={"status": "open"}, headers=headers)
    next_items = [a for a in r.json() if a["title"] == "月末复盘"]
    assert next_items and next_items[0]["date"] == "2027-02-28"


# ---------- 奖励愿望清单与可支配成长值 ----------


async def test_reward_wishlist_create_redeem_and_delete(client):
    account = await _register(client)
    token, headers = account["token"], _auth(account["token"])

    # 没有成长值时兑换失败
    r = await client.post("/api/growth/rewards", json={"title": "看一场电影", "cost": 100}, headers=headers)
    assert r.status_code == 200
    reward_id = r.json()["id"]
    r = await client.post(f"/api/growth/rewards/{reward_id}/redeem", headers=headers)
    assert r.status_code == 400
    assert "不足" in r.json()["detail"]

    # 完成 10 条待办 = 100 点，但受每日上限 30 约束，可支配为 30
    for i in range(10):
        r = await client.post("/api/actions", json={"title": f"待办 {i}", "minutes": 0}, headers=headers)
        await client.post(f"/api/actions/{r.json()['id']}/complete", headers=headers)

    growth = (await client.get("/api/growth", headers=headers)).json()
    # 10 条 ×10 点受每日上限 30 约束：累计 30、可支配 30
    assert growth["points"] == 30 and growth["available"] == 30

    # 兑换一份 30 点的奖励
    r = await client.post("/api/growth/rewards", json={"title": "一杯咖啡", "cost": 30}, headers=headers)
    assert r.status_code == 200
    affordable = r.json()["id"]
    r = await client.post(f"/api/growth/rewards/{affordable}/redeem", headers=headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["available"] == 0
    assert next(item for item in body["rewards"] if item["id"] == affordable)["redeemed_count"] == 1

    growth = (await client.get("/api/growth", headers=headers)).json()
    # 兑换只影响可支配值，称号等级仍按累计成长值
    assert growth["available"] == 0 and growth["points"] == 30

    # 已兑换过的奖励不能删除
    r = await client.delete(f"/api/growth/rewards/{affordable}", headers=headers)
    assert r.status_code == 400

    # 未兑换的奖励可删除
    r = await client.delete(f"/api/growth/rewards/{reward_id}", headers=headers)
    assert r.status_code == 200


# ---------- 成就徽章 ----------


async def test_achievements_endpoint_derives_progress(client):
    account = await _register(client)
    headers = _auth(account["token"])
    for i in range(3):
        r = await client.post("/api/actions", json={"title": f"待办 {i}"}, headers=headers)
        await client.post(f"/api/actions/{r.json()['id']}/complete", headers=headers)

    r = await client.get("/api/growth/achievements", headers=headers)
    assert r.status_code == 200, r.text
    badges = {b["key"]: b for b in r.json()}
    assert badges["actions_10"]["achieved"] is False
    assert badges["actions_10"]["value"] == 3 and badges["actions_10"]["target"] == 10
    # streak_3 需要 3 天连续，这里只完成了 1 天，应为未达成
    assert badges["streak_3"]["achieved"] is False
    assert badges["projection_1"]["achieved"] is False


# ---------- 本机备份 ----------


async def test_local_backup_ignores_retired_destinations(client, monkeypatch):
    import socket
    from app.services import backup_auto
    from app.api import knowledge

    admin = _auth((await _register(client))["token"])
    member = _auth((await _register(client, "bob"))["token"])
    legacy = backup_auto.SETTINGS_PATH.with_name("backup_sync.json")
    legacy.write_text(json.dumps({"auto_enabled": False, "webdav_enabled": True,
                                  "webdav_password": "old-secret", "webdav_url": "https://invalid.example"}))
    backup_auto.migrate_settings()
    assert not legacy.exists()
    assert json.loads(backup_auto.SETTINGS_PATH.read_text()) == {"auto_enabled": False}
    url = "/api/stats/backup-settings"
    assert (await client.get(url, headers=member)).status_code == 403
    assert (await client.post("/api/stats/backup-now", headers=member)).status_code == 403
    assert (await client.post("/api/stats/backup-sync", headers=admin)).status_code == 404
    assert (await client.put(url, headers=admin, json={"auto_enabled": True, "webdav_enabled": True})).status_code == 422
    assert (await backup_auto.run_nightly(knowledge.KNOWLEDGE_DIR))["skipped"]

    connect = socket.socket.connect

    def reject_network(*args):
        pytest.fail("Backup must never contact an external host")

    def loopback_only(sock, address):
        # Windows asyncio creates a loopback socket pair inside the recovery worker.
        if address[0] not in ("127.0.0.1", "::1"):
            reject_network()
        return connect(sock, address)

    monkeypatch.setattr(socket.socket, "connect", loopback_only)
    monkeypatch.setattr(socket, "getaddrinfo", reject_network)
    result = (await client.put(url, headers=admin, json={"auto_enabled": True})).raise_for_status().json()
    assert set(result) == {"auto_enabled", "accounts", "keep", "recent"}
    assert len((await backup_auto.run_nightly(knowledge.KNOWLEDGE_DIR))["files"]) == 2
    assert (await backup_auto.run_nightly(knowledge.KNOWLEDGE_DIR))["skipped"]
    body = (await client.post("/api/stats/backup-now", headers=admin)).raise_for_status().json()
    assert set(body) == {"files", "errors"} and not body["errors"] and len(body["files"]) == 2
    assert all((backup_auto.backups_dir() / name).is_file() for name in body["files"])
    assert (await client.post("/api/stats/backup-verify/1", headers=admin)).json()["ok"]


# ---------- MCP Server ----------


async def _mcp_call(client: AsyncClient, headers, method, params=None, message_id=1):
    payload = {"jsonrpc": "2.0", "id": message_id, "method": method}
    if params is not None:
        payload["params"] = params
    return await client.post("/mcp", json=payload, headers=headers)


async def test_mcp_initialize_uses_app_version(client, monkeypatch):
    monkeypatch.setattr(app, "version", "9.8.7")
    health = (await client.get("/api/health")).json()
    response = await _mcp_call(client, {}, "initialize")
    assert response.status_code == 200
    result = response.json()["result"]
    assert result["serverInfo"]["version"] == health["version"] == "9.8.7"
    assert result["protocolVersion"] == "2025-06-18"


async def test_mcp_protocol_and_tools(client):
    account = await _register(client)
    headers = _auth(account["token"])

    r = await _mcp_call(client, headers, "initialize", {"protocolVersion": "2025-06-18"})
    body = r.json()
    assert r.status_code == 200 and body["result"]["serverInfo"]["name"] == "LifeOS"
    assert body["result"]["protocolVersion"] == "2025-06-18"

    r = await _mcp_call(client, headers, "tools/list")
    tools = {t["name"] for t in r.json()["result"]["tools"]}
    assert {"list_today_todos", "add_todo", "complete_todo", "list_goals",
            "add_record", "search_records", "recent_notes"} <= tools

    r = await _mcp_call(client, headers, "tools/call", {
        "name": "add_todo", "arguments": {"title": "给 MCP 打个样", "recurrence": "daily"},
    })
    assert r.status_code == 200
    result = r.json()["result"]
    assert result["isError"] is False
    data = json.loads(result["content"][0]["text"])
    action_id = data["id"]
    assert data["recurrence"] == "daily"

    r = await _mcp_call(client, headers, "tools/call", {
        "name": "list_today_todos", "arguments": {},
    })
    todos = json.loads(r.json()["result"]["content"][0]["text"])["todos"]
    assert any(t["id"] == action_id for t in todos)

    r = await _mcp_call(client, headers, "tools/call", {
        "name": "complete_todo", "arguments": {"action_id": action_id},
    })
    data = json.loads(r.json()["result"]["content"][0]["text"])
    assert data["status"] == "done"

    r = await _mcp_call(client, headers, "tools/call", {
        "name": "add_record", "arguments": {"category": "study", "content": "用 MCP 记一条"},
    })
    data = json.loads(r.json()["result"]["content"][0]["text"])
    r = await _mcp_call(client, headers, "tools/call", {
        "name": "search_records", "arguments": {"query": "MCP 记一条"},
    })
    results = json.loads(r.json()["result"]["content"][0]["text"])["results"]
    assert any(item["id"] == data["id"] for item in results)


async def test_mcp_requires_token(client):    # tools/list 是公开的元数据；工具调用必须携带有效令牌
    account = await _register(client)
    headers = _auth(account["token"])

    r = await _mcp_call(client, {}, "tools/call",
                        {"name": "list_today_todos", "arguments": {}}, message_id=7)
    body = r.json()
    assert body["result"]["isError"] is True and "未授权" in body["result"]["content"][0]["text"]

    r = await _mcp_call(client, {"Authorization": "Bearer invalid-token"}, "tools/call",
                        {"name": "list_today_todos", "arguments": {}}, message_id=8)
    body = r.json()
    assert body["result"]["isError"] is True and "未授权" in body["result"]["content"][0]["text"]

    # 带有效令牌则正常返回
    r = await _mcp_call(client, headers, "tools/call",
                        {"name": "list_today_todos", "arguments": {}}, message_id=9)
    body = r.json()
    assert body["result"]["isError"] is False
    assert "todos" in json.loads(body["result"]["content"][0]["text"])


# ---------- 欠账批量删除 ----------


async def test_batch_delete_debts(client):
    account = await _register(client)
    headers = _auth(account["token"])
    ids = []
    for i in range(3):
        r = await client.post("/api/actions", json={"title": f"欠账 {i}"}, headers=headers)
        ids.append(r.json()["id"])
    # 把前两条标记为欠账（模拟顺延 3 次的结果）
    import app.db as appdb
    from sqlalchemy import update as sa_update

    from app.models import Action, ActionStatus

    async with appdb.SessionLocal() as db:
        await db.execute(sa_update(Action).where(Action.id.in_(ids[:2])).values(
            status=ActionStatus.debt, postpone_count=3))
        await db.commit()

    r = await client.post("/api/actions/batch-delete", json={"ids": ids[:2]}, headers=headers)
    assert r.status_code == 200 and r.json()["deleted"] == 2
    remaining = (await client.get("/api/actions", headers=headers)).json()
    assert len(remaining) == 1 and remaining[0]["id"] == ids[2]

    # 含不存在 id 的整批拒绝，且不产生部分删除
    r = await client.post("/api/actions/batch-delete", json={"ids": [ids[2], 99999]}, headers=headers)
    assert r.status_code == 404
    remaining = (await client.get("/api/actions", headers=headers)).json()
    assert len(remaining) == 1

    # 批量删除只影响自己的数据：其他账户的同 id 请求
    other = await _register(client, "bob")
    r = await client.post("/api/actions/batch-delete", json={"ids": [ids[2]]}, headers=_auth(other["token"]))
    assert r.status_code == 404
    remaining = (await client.get("/api/actions", headers=headers)).json()
    assert len(remaining) == 1


# ---------- 自定义成就 ----------


async def test_custom_achievements_crud(client):
    account = await _register(client)
    headers = _auth(account["token"])

    r = await client.post("/api/growth/achievements",
                          json={"title": "记录达人", "metric": "entries", "target": 2}, headers=headers)
    assert r.status_code == 200, r.text
    custom_id = r.json()["id"]

    # 指标不合法 → 422
    r = await client.post("/api/growth/achievements",
                          json={"title": "x", "metric": "bogus", "target": 1}, headers=headers)
    assert r.status_code == 422

    # 写 2 条记录 → 自定义成就达成（值 2/2），与内置徽章同列表返回
    for i in range(2):
        r = await client.post("/api/entries", json={"categories": ["work"], "content": f"c{i}"}, headers=headers)
        assert r.status_code == 200
    badges = {b["key"]: b for b in (await client.get("/api/growth/achievements", headers=headers)).json()}
    custom = badges[f"custom-{custom_id}"]
    assert custom["achieved"] is True and custom["value"] == 2 and custom["group"] == "自定义"

    # 删除后不再返回
    r = await client.delete(f"/api/growth/achievements/{custom_id}", headers=headers)
    assert r.status_code == 200
    badges = (await client.get("/api/growth/achievements", headers=headers)).json()
    assert all(b["key"] != f"custom-{custom_id}" for b in badges)


# ---------- 成长值叫法随模板 ----------


async def test_points_label_follows_template(client):
    account = await _register(client)
    headers = _auth(account["token"])

    # 默认模板叫「成长值」；预设列表各带固定叫法
    body = (await client.get("/api/growth", headers=headers)).json()
    assert body["points_label"] == "成长值"
    presets = {p["id"]: p["points_label"] for p in body["presets"]}
    assert presets["xianxia"] == "法力" and presets["fantasy"] == "魔力"
    assert presets["wealth"] == "财富值" and presets["career"] == "绩效"

    # 切换模板后叫法跟随
    r = await client.put("/api/growth", json={"template": "xianxia"}, headers=headers)
    assert r.status_code == 200, r.text
    assert r.json()["points_label"] == "法力"
    r = await client.put("/api/growth", json={"template": "fantasy"}, headers=headers)
    assert r.json()["points_label"] == "魔力"

    # 自定义模板可自定叫法；留空回落「成长值」；切回预设后清除自定义叫法
    r = await client.put("/api/growth",
                         json={"template": "custom", "custom_points_label": "灵石"}, headers=headers)
    assert r.status_code == 200, r.text
    assert r.json()["points_label"] == "灵石"
    r = await client.put("/api/growth",
                         json={"template": "custom", "custom_points_label": "  "}, headers=headers)
    assert r.json()["points_label"] == "成长值"
    r = await client.put("/api/growth", json={"template": "career"}, headers=headers)
    assert r.json()["points_label"] == "绩效"


async def test_custom_achievement_points_metric(client):
    account = await _register(client)
    headers = _auth(account["token"])

    # 切仙侠后，points 指标的徽章描述跟随叫法（累计法力）
    r = await client.put("/api/growth", json={"template": "xianxia"}, headers=headers)
    assert r.status_code == 200, r.text
    r = await client.post("/api/growth/achievements",
                          json={"title": "法力大师", "metric": "points", "target": 30}, headers=headers)
    assert r.status_code == 200, r.text

    # 同一天完成 10 条 = 30 点（受每日上限约束）→ 达成
    for i in range(10):
        r = await client.post("/api/actions", json={"title": f"待办 {i}", "minutes": 0}, headers=headers)
        assert r.status_code == 200
        done = await client.post(f"/api/actions/{r.json()['id']}/complete", headers=headers)
        assert done.status_code == 200
    badges = {b["title"]: b for b in (await client.get("/api/growth/achievements", headers=headers)).json()}
    badge = badges["法力大师"]
    assert badge["value"] == 30 and badge["achieved"] is True
    assert badge["desc"].startswith("累计法力")


# ---------- API 令牌管理与 MCP 审计 ----------


async def test_api_tokens_and_audit(client):
    account = await _register(client)
    headers = _auth(account["token"])

    # 生成令牌：明文只返回一次，列表只有前缀
    r = await client.post("/api/tokens", json={"name": "Claude Desktop"}, headers=headers)
    assert r.status_code == 200, r.text
    body = r.json()
    plain = body["token"]
    assert plain.startswith("lfp_") and body["name"] == "Claude Desktop"
    tokens = (await client.get("/api/tokens", headers=headers)).json()
    assert len(tokens) == 1 and tokens[0]["prefix"] in plain
    assert plain not in json.dumps(tokens)

    # API 令牌可以调用 MCP，且列表回写 last_used_at
    r = await client.post("/mcp",
                          json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                "params": {"name": "add_todo", "arguments": {"title": "令牌创建的待办"}}},
                          headers={"Authorization": f"Bearer {plain}"})
    assert r.json()["result"]["isError"] is False
    tokens = (await client.get("/api/tokens", headers=headers)).json()
    assert tokens[0]["last_used_at"] is not None

    # 审计记录了本次调用（首次注册账户即管理员）：凭证是集成令牌的名称
    audit = (await client.get("/api/tokens/audit", headers=headers)).json()
    entry = next(a for a in audit if a["tool"] == "add_todo")
    assert entry["status"] == "ok" and entry["user_id"] is not None
    assert entry["credential"] == "Claude Desktop"
    assert "令牌创建的待办" in entry["args_summary"]

    # 吊销后令牌立即失效，但登录 JWT 仍然可用
    r = await client.delete(f"/api/tokens/{tokens[0]['id']}", headers=headers)
    assert r.status_code == 200
    r = await client.post("/mcp",
                          json={"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                                "params": {"name": "list_today_todos", "arguments": {}}},
                          headers={"Authorization": f"Bearer {plain}"})
    body = r.json()
    assert body["result"]["isError"] is True and "未授权" in body["result"]["content"][0]["text"]
    r = await client.post("/mcp",
                          json={"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                                "params": {"name": "list_today_todos", "arguments": {}}},
                          headers=headers)
    assert r.json()["result"]["isError"] is False

    # 未授权尝试也进审计（user_id 为空，管理员可见），并记下失败的是哪类凭证
    await client.post("/mcp", json={"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                                    "params": {"name": "list_goals", "arguments": {}}})
    audit = (await client.get("/api/tokens/audit", headers=headers)).json()
    denied = {a["credential"] for a in audit if a["status"] == "denied" and a["user_id"] is None}
    assert denied == {"无效或已吊销的集成令牌", "未提供凭证"}
    assert all(a["credential"] == "登录令牌" for a in audit if a["status"] == "ok" and a["tool"] == "list_today_todos")

    # 其他用户看不到本账户的令牌与审计；非管理员也看不到未授权尝试
    other = await _register(client, username="bob")
    r = await client.get("/api/tokens", headers=_auth(other["token"]))
    assert r.json() == []
    r = await client.get("/api/tokens/audit", headers=_auth(other["token"]))
    assert r.json() == []
    r = await client.delete(f"/api/tokens/{tokens[0]['id']}", headers=_auth(other["token"]))
    assert r.status_code == 404


async def test_audit_filter_and_paging(client):
    account = await _register(client)
    headers = _auth(account["token"])
    call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "list_goals", "arguments": {}}}

    # 55 次成功、2 次未授权（不带凭证 / 带无效登录令牌）、1 次失败（未知工具）
    for _ in range(55):
        await client.post("/mcp", json=call, headers=headers)
    await client.post("/mcp", json=call)
    await client.post("/mcp", json=call, headers={"Authorization": "Bearer not-a-jwt"})
    await client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                    "params": {"name": "no_such_tool", "arguments": {}}}, headers=headers)

    # 默认返回最近 50 条（时间倒序）；游标取更早的记录，直到取完
    page = (await client.get("/api/tokens/audit", headers=headers)).json()
    assert len(page) == 50
    assert [a["id"] for a in page] == sorted((a["id"] for a in page), reverse=True)
    rest = (await client.get(f"/api/tokens/audit?before_id={page[-1]['id']}", headers=headers)).json()
    assert len(rest) == 8 and all(a["id"] < page[-1]["id"] for a in rest)
    assert (await client.get(f"/api/tokens/audit?before_id={rest[-1]['id']}", headers=headers)).json() == []

    # 按结果筛选
    denied = (await client.get("/api/tokens/audit?status=denied", headers=headers)).json()
    assert {a["credential"] for a in denied} == {"未提供凭证", "无效或过期的登录令牌"}
    failed = (await client.get("/api/tokens/audit?status=error", headers=headers)).json()
    assert [a["tool"] for a in failed] == ["no_such_tool"] and failed[0]["credential"] == "登录令牌"
    ok = (await client.get("/api/tokens/audit?status=ok", headers=headers)).json()
    assert len(ok) == 50  # 同样受每页条数限制

    # 不合法的筛选值 → 422；limit 上限 200 足以一次取完这里全部 58 条
    r = await client.get("/api/tokens/audit?status=bogus", headers=headers)
    assert r.status_code == 422
    assert len((await client.get("/api/tokens/audit?limit=9999", headers=headers)).json()) == 58




async def test_api_token_delete_after_revoke(client):
    account = await _register(client)
    headers = _auth(account["token"])

    plain = (await client.post("/api/tokens", json={"name": "Cursor"}, headers=headers)).json()["token"]
    tokens = (await client.get("/api/tokens", headers=headers)).json()
    tid = tokens[0]["id"]

    # 第一次 DELETE = 吊销（记录保留），第二次 = 删除记录
    r = await client.delete(f"/api/tokens/{tid}", headers=headers)
    assert r.json() == {"ok": True, "deleted": False}
    r = await client.delete(f"/api/tokens/{tid}", headers=headers)
    assert r.json() == {"ok": True, "deleted": True}
    assert (await client.get("/api/tokens", headers=headers)).json() == []

    # 记录删除后令牌同样失效（哈希已删），审计日志保留
    r = await client.post("/mcp",
                          json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                "params": {"name": "list_goals", "arguments": {}}},
                          headers={"Authorization": f"Bearer {plain}"})
    assert r.json()["result"]["isError"] is True
    audit = (await client.get("/api/tokens/audit", headers=headers)).json()
    assert audit and audit[0]["status"] == "denied"
