"""Exercise prompt stability without contacting a provider or reading local credentials."""
import datetime as dt
import json
import logging
from types import SimpleNamespace

import httpx
import openai
import pytest

from app import db as database
from app.models import LLMCache
from app.services import llm, prompts
from .acceptance import acceptance_client, post, register


@pytest.mark.parametrize("reject", [None, "temperature", "model"])
async def test_sampling_and_parameter_compatibility(monkeypatch, reject):
    sent = []

    def endpoint(request):
        sent.append(json.loads(request.content))
        if len(sent) == 1 and reject:
            return httpx.Response(400, json={"error": {"message": f"Unsupported parameter {reject}", "param": reject}})
        return httpx.Response(200, json={
            "id": "test", "object": "chat.completion", "created": 1, "model": "fixture",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": '{"ok":true}'},
                         "finish_reason": "stop"}],
        })

    sdk = openai.AsyncOpenAI
    http = httpx.AsyncClient(transport=httpx.MockTransport(endpoint))
    monkeypatch.setattr(openai, "AsyncOpenAI", lambda **kw: sdk(**kw, http_client=http, max_retries=0))
    monkeypatch.setattr(llm, "load_llm_config", lambda: {
        "api_key": "test-only", "base_url": "http://test/v1", "model": "fixture", "thinking": "medium",
    })
    messages = [{"role": "user", "content": "ping"}]
    if reject == "model":
        with pytest.raises(openai.BadRequestError):
            await llm._call_glm(messages, force_json=True)
    else:
        assert await llm._call_glm(messages, force_json=True) == '{"ok":true}'
    assert http.is_closed
    assert sent[0]["temperature"] == 0
    assert sent[0]["reasoning_effort"] == "medium"
    assert sent[0]["response_format"] == {"type": "json_object"}
    assert sent[1:] == ([{k: v for k, v in sent[0].items() if k != "temperature"}] if reject == "temperature" else [])


async def test_equivalent_questionnaires_reuse_result(acceptance_client, monkeypatch):
    calls = []

    async def respond(messages, force_json):
        calls.append(messages)
        return '{"confidence":"low","maintained":"维持","improved":"改善"}'

    monkeypatch.setattr(llm, "_call_glm", respond)
    monkeypatch.setattr(llm, "_API_KEY", "test-only")
    client = acceptance_client
    auth = await register(client, "stable-input")
    for questionnaire in ({"growth": 5, "career": 4}, {"career": 4, "growth": 5}):
        result = await post(client, auth, "/api/projections", json={"questionnaire": questionnaire, "industry_years": 0})
        assert not result["degraded"]
    assert result["report"]["_cached"] and len(calls) == 1
    assert calls[0][0]["content"].startswith(prompts.RULES)
    assert '问卷:{"career":4,"growth":5}' in calls[0][1]["content"]
    assert "年限:0" in calls[0][1]["content"]
    assert prompts.canonical(["乙", "甲"]) == '["乙","甲"]'

    monkeypatch.setattr(llm, "TEMPERATURE", 0.5)
    await post(client, auth, "/api/projections", json={"questionnaire": questionnaire, "industry_years": 0})
    assert len(calls) == 2


async def test_only_valid_month_plan_is_cached(monkeypatch):
    calls, cache = [], {}
    first = {"month_offset": 1, "title": "整理记录", "estimate_hours": 1, "priority": 2}
    last = {"month_offset": 2, "title": "提交报告", "estimate_hours": 2, "priority": 1}

    async def respond(messages, force_json):
        calls.append(messages)
        return json.dumps({"plan": [first, last if len(calls) > 1 else dict(last, month_offset=3)]})

    async def get_cache(db, key):
        return cache.get(key)

    async def put_cache(db, key, data):
        assert data["plan"] == [first, last]
        cache[key] = data

    monkeypatch.setattr(llm, "_call_glm", respond)
    monkeypatch.setattr(llm, "_API_KEY", "test-only")
    monkeypatch.setattr(llm, "_cache_get", get_cache)
    monkeypatch.setattr(llm, "_cache_put", put_cache)
    db = SimpleNamespace(info={"llm_user": (1,)})
    for _ in range(2):
        assert await llm.generate_month_plan(db, "练习", "完成报告", 2, "") == [first, last]
    assert len(calls) == 2 and len(cache) == 1
    assert calls[0][1] == calls[1][1]
    assert "month_offset 必须从 1 开始连续递增" in calls[1][0]["content"]


async def test_transport_and_format_retries_keep_original_input(monkeypatch):
    calls = []

    async def respond(messages, force_json):
        calls.append(messages)
        if len(calls) == 1:
            raise TimeoutError("variable provider message")
        if len(calls) == 2:
            return "bad provider output"
        return '{"items":[{"title":"整理","minutes":15},{"title":"提交","minutes":15}]}'

    monkeypatch.setattr(llm, "_call_glm", respond)
    actions = await llm.generate_actions(SimpleNamespace(info={}), "整理并提交", "")
    assert len(actions) == 2
    assert calls[0] == calls[1]
    assert len(calls[2]) == 2 and calls[2][1] == calls[0][1]
    assert calls[2][0]["content"] == calls[0][0]["content"] + "\n请修正格式。仅返回合法 JSON"


@pytest.mark.parametrize("second", [
    {"title": " 整理 ", "minutes": 15},
    {"title": "核对", "minutes": "30"},
    {"title": "核对", "minutes": 61},
    {"title": "", "minutes": 30},
])
async def test_repeated_invalid_action_plan_uses_fallback(monkeypatch, second):
    calls = []

    async def respond(messages, force_json):
        calls.append(messages)
        return json.dumps({"actions": [{"title": "整理", "minutes": 15}, second]})

    monkeypatch.setattr(llm, "_call_glm", respond)
    with pytest.raises(llm.LLMUnavailable):
        await llm.generate_actions(SimpleNamespace(info={}), "整理并核对", "")
    assert len(calls) == 3 and calls[1] == calls[2]


async def test_cache_uses_local_clock_and_checks_output_again(acceptance_client, monkeypatch):
    monkeypatch.setattr(llm.settings, "llm_cache_hours", 24)
    async with database.SessionLocal() as db:
        db.add_all([LLMCache(cache_key="old", response='{}', created_at=dt.datetime.now() - dt.timedelta(hours=25)),
                    LLMCache(cache_key="recent", response='{}', created_at=dt.datetime.now() - dt.timedelta(hours=22))])
        await db.commit()
        assert await llm._cache_get(db, "old") is None
        assert await llm._cache_get(db, "recent") == {}
        db.info["llm_user"] = (1,)
        monkeypatch.setattr(llm, "_API_KEY", "test-only")

        async def stale(*args):
            return {"action": "无效引用", "references": ["R9"]}

        async def valid(messages, force_json):
            return '{"action":"核对书目","references":["R1"]}'

        monkeypatch.setattr(llm, "_cache_get", stale)
        monkeypatch.setattr(llm, "_call_glm", valid)
        data = await llm.generate_json("goal_next_step", "system", "content", {"references": ["R1"]}, db)
        assert data["references"] == ["R1"] and not data["_cached"]


async def test_model_diagnostics_do_not_log_or_return_prompts_and_provider_errors(monkeypatch, caplog):
    replies = iter(["秘密响应", '{"action":""}', TimeoutError("秘密异常")])

    async def respond(messages, force_json):
        reply = next(replies)
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(llm, "_call_glm", respond)
    with caplog.at_level(logging.INFO, logger="lifeos.llm"), pytest.raises(llm.LLMUnavailable) as err:
        await llm.generate_json("goal_next_step", "秘密指令", "秘密记录", {}, SimpleNamespace(info={}))
    assert "秘密" not in caplog.text + str(err.value)
    assert all(name in caplog.text for name in
               ["goal_next_step", "elapsed_ms=", "invalid_json", "invalid_schema", "transport_error"])
