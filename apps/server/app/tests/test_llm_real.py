"""Opt-in live provider checks. Use only synthetic data and temporary databases."""
import asyncio
import datetime as dt
import json
import os
from pathlib import Path
import time

import pytest

from app import config, main
from app.services import llm, scheduler
from .acceptance import acceptance_client, get, post, register

pytestmark = pytest.mark.llm_real


@pytest.fixture
def live(monkeypatch):
    # The isolated source copy has no secrets. Read the original config in place.
    if path := os.environ.get("LIFEOS_TEST_LLM_CONFIG"):
        monkeypatch.setattr(config, "LLM_CONFIG_PATH", Path(path))
    if not config.load_llm_config().get("api_key"):
        pytest.skip("未配置 config/llm_config.json 的模型密钥")
    monkeypatch.setattr(llm, "load_llm_config", config.load_llm_config)
    # Exercise the actual scheduler explicitly, independently of the local clock.
    monkeypatch.setattr(main, "daily_scheduler", asyncio.Event().wait)
    call = llm._call_glm
    requests = []

    async def traced(messages, force_json):
        prompt = messages[1]["content"]
        if "禁止发送样本" in prompt:
            pytest.fail("未授权样本进入提示词，已阻止发送")
        started = time.perf_counter()
        try:
            raw = await call(messages, force_json)
        except Exception as exc:
            print("Provider failed", type(exc).__name__, getattr(exc, "status_code", None), flush=True)
            raise
        print(f"Live {llm._runtime()['model']} {time.perf_counter() - started:.2f}s", flush=True)
        requests.append((prompt, raw))
        return raw

    monkeypatch.setattr(llm, "_call_glm", traced)
    return requests


async def test_real_glm_json_and_actions(live, acceptance_client):
    client = acceptance_client
    auth = await register(client, "live-planning")
    url = "/api/llm/test"
    assert await post(client, auth, url) == {"ok": True, "cached": False}
    assert json.loads(live[-1][1])["ok"] is True
    count = len(live)
    assert await post(client, auth, url) == {"ok": True, "cached": True}
    assert len(live) == count
    print("PASS live JSON and account cache", flush=True)

    goal = await post(client, auth, "/api/goals", json={"title": "完成一份图书借阅统计练习报告"})
    result = await post(client, auth, "/api/llm/generate-tasks", json={"goal_id": goal["id"], "granularity": "week"})
    assert not result["degraded"] and 2 <= len(result["tasks"]) <= 4
    assert all(t["title"].strip() and t["priority"] in (1, 2, 3) for t in result["tasks"])
    task = await post(client, auth, "/api/tasks", json={
        "goal_id": goal["id"], "title": result["tasks"][0]["title"], "granularity": "week"})
    details = await post(client, auth, "/api/llm/generate-actions", json={"task_id": task["id"]})
    assert not details["degraded"] and 2 <= len(details["actions"]) <= 6
    assert all(a["title"].strip() and 15 <= a["minutes"] <= 60 for a in details["actions"])
    print("PASS planning", len(result["tasks"]), "tasks,", len(details["actions"]), "actions", flush=True)


async def test_real_daily_plan_confirmation_preserves_reviewed_result(live, acceptance_client):
    client = acceptance_client
    auth = await register(client, "live-explicit")
    goal = await post(client, auth, "/api/goals", json={"title": "禁止发送样本 · 本地目标"})
    title = "核对借阅明细中重复的三条记录"
    await post(client, auth, "/api/tasks", json={"goal_id": goal["id"], "granularity": "week", "title": title})
    url = "/api/today/plan-preview"
    draft = await get(client, auth, url)
    assert not live and len(draft["items"]) == 1
    proposal = await post(client, auth, url + "/suggest", json={"ticket": draft["ticket"]})
    count = len(live)
    assert count and title in live[-1][0] and proposal["origin"] == "ai"
    chosen = {key: proposal["items"][0][key] for key in ("position", "minutes", "title")}
    batch = {"ticket": proposal["ticket"], "items": [chosen]}
    assert (await post(client, auth, url + "/confirm", json=batch))["created"] == 1
    assert (await post(client, auth, url + "/confirm", json=batch))["replayed"]
    rows = (await get(client, auth, "/api/actions/browse"))["items"]
    assert len(rows) == 1 and len(live) == count
    assert all(rows[0][k] == chosen[k] for k in ("title", "minutes"))
    print("PASS explicit AI proposal, exact commit and retry without a second generation", flush=True)


async def test_real_review_and_acceptance(live, acceptance_client):
    client = acceptance_client
    auth = await register(client, "live-review")
    goal = await post(client, auth, "/api/goals", json={
        "title": "阅读十篇科普短文并各写一句摘录", "tracking": "numeric", "target": 10,
        "unit": "篇", "deadline": dt.date.today().isoformat()})
    url = f"/api/goals/{goal['id']}/review"
    review = await post(client, auth, url + "?ai=true")
    assert live and review["source"] == "ai" and review["goal"]["gap"] == -100
    assert json.loads(live[-1][1])["action"].strip() == review["suggestion"]
    body = {"day": review["day"], "decision": "accepted", "source": review["source"],
            "title": review["suggestion"], "minutes": 20}
    saved = await post(client, auth, url + "/decision", json=body)
    duplicate = await client.post(url + "/decision", headers=auth, json=body)
    assert duplicate.status_code == 409
    actions = await get(client, auth, "/api/actions")
    assert len(actions) == 1 and actions[0]["id"] == saved["action_id"]
    assert actions[0]["title"] == review["suggestion"]
    print("PASS AI goal review, accepted once", flush=True)


async def test_real_automatic_summary_and_monthly_report(live, acceptance_client):
    client = acceptance_client
    auth = await register(client, "live-summary")
    today = dt.date.today()
    allowed = "整理了图书借阅表，核对了三处重复记录"
    await post(client, auth, "/api/entries", json={"categories": ["study"], "content": allowed})
    await post(client, auth, "/api/auth/pin/setup", json={"pin": "812590"})
    for fields in [{"ai_allowed": False}, {"categories": ["study", "social"]},
                   {"pin": "812590", "is_private": True}]:
        await post(client, auth, "/api/entries", json={
            "categories": ["study"], "content": "禁止发送样本", **fields})
    await post(client, auth, "/api/goals", json={"title": "完成图书借阅分析", "deadline": str(today)})
    step = await post(client, auth, "/api/actions", json={"title": "核对借阅表"})
    await post(client, auth, f"/api/actions/{step['id']}/complete")
    assert (await client.put("/api/llm/auto-review", headers=auth, json={"enabled": True})).is_success
    tick = dt.datetime.combine(today, dt.time(config.settings.daily_summary_hour, config.settings.daily_summary_minute))
    await scheduler.run_daily_jobs(tick)
    summary = await get(client, auth, "/api/llm/daily-summary")
    assert summary["exists"] and summary["ai_generated"] and summary["source"] == "ai"
    prompt, raw = live[-1]
    assert allowed in prompt and "核对借阅表" in prompt and "落后 100 个百分点" in prompt
    generated = json.loads(raw)["summary"]
    assert generated.strip() and generated in summary["summary"] and "### 目标偏差" in summary["summary"]
    assert "借阅" in generated
    count = len(live)
    await scheduler.run_daily_jobs(tick)
    assert len(live) == count and await get(client, auth, "/api/llm/daily-summary") == summary
    print("PASS AI scheduled summary and repeat suppression", len(generated), "characters", flush=True)

    month = today.strftime("%Y-%m")
    result = await post(client, auth, "/api/timeline/reports/generate",
                        json={"period_type": "month", "period_key": month})
    assert not result["degraded"] and result["source"] == "ai" and result["facts"]["total_entries"] == 1
    assert len(live) > count and allowed in live[-1][0]
    report = await get(client, auth, "/api/timeline/reports/month/" + month)
    assert report["source"] == "ai" and report["content_md"] == json.loads(live[-1][1])["report"]
    assert "借阅" in report["content_md"]
    assert [line.strip() for line in report["content_md"].splitlines() if line.startswith("## ")] == [
        "## 概述", "## 分类要点", "## 亮点与不足", "## 下期一步",
    ]
    print("PASS AI monthly report and scope", len(report["content_md"]), "characters", flush=True)


async def test_real_year_to_month(live, acceptance_client):
    client = acceptance_client
    auth = await register(client, "live-calendar")
    first = dt.date.today().replace(day=1)
    second = (first + dt.timedelta(days=32)).replace(day=1)
    third = (second + dt.timedelta(days=32)).replace(day=1)
    task = await post(client, auth, "/api/tasks", json={
        "granularity": "year", "title": "完成图书借阅数据分析作品集", "due_date": str(third)})
    result = await post(client, auth, f"/api/tasks/{task['id']}/decompose", json={})
    assert live and not result["degraded"]
    assert [m["month_offset"] for m in json.loads(live[-1][1])["plan"]] == [1, 2, 3]
    dates = [dt.date.fromisoformat(m["due_date"][:10]) for m in result["children"]]
    print("Live month plan dates", *dates, flush=True)
    assert dates == [first, second, third]


async def test_real_projection_and_suggestions(live, acceptance_client):
    client = acceptance_client
    auth = await register(client, "live-projection")
    url = "/api/projections"
    result = await post(client, auth, url, json={
        "horizon_years": 3, "industry": "出版", "role": "图书编辑", "use_personal_data": False})
    assert live and not result["degraded"] and result["cold_start"]
    report = result["report"]
    assert report["confidence"] == "low" and report["maintained"] and report["improved"]
    assert [m["year"] for m in report["milestones"]] == ["第1年", "第2年", "第3年"]
    assert len(report["key_variables"]) == 3
    for key in ("career", "growth", "finance", "health", "relationship"):
        values = report["radar"][key]
        assert len(values) == 2 and all(1 <= v <= 10 for v in values)
    suggestion = await post(client, auth, f"{url}/{result['id']}/suggest-goals", json={"horizon_years": 3})
    options = suggestion["suggestions"]
    assert not suggestion["degraded"] and len(options) == 3
    assert (await get(client, auth, url))[0]["suggestions"] == options
    assert not await get(client, auth, "/api/goals")
    applied = await post(client, auth, url + "/apply-suggestion", json={**options[0], "with_tasks": False})
    assert applied["goal"]["title"] == options[0]["title"] and applied["tasks_created"] == 0
    print("PASS scenarios, radar,", len(options), "suggestions and selected goal", flush=True)


async def test_real_weekly_report(live, acceptance_client):
    client = acceptance_client
    auth = await register(client, "live-weekly")
    step = await post(client, auth, "/api/actions", json={"title": "整理借阅表", "minutes": 25})
    await post(client, auth, f"/api/actions/{step['id']}/complete")
    result = await get(client, auth, "/api/stats/weekly-report")
    assert live and "完成行动 1 个" in live[-1][0]
    assert result["report"].strip() and result["report"] == json.loads(live[-1][1])["report"]
    print("PASS weekly coaching", len(result["report"]), "characters", flush=True)
