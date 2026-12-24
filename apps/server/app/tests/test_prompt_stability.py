"""Exercise prompt stability without contacting a provider or reading local credentials."""
import json
from types import SimpleNamespace

import httpx
import openai
import pytest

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
