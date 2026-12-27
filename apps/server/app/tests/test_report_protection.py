"""A new report candidate cannot silently replace an edited document."""
import datetime as dt

from app.services import llm
from .acceptance import acceptance_client, get, post, register

GENERATE = "/api/timeline/reports/generate"


async def test_compare_confirm_recover_and_stale_edits(acceptance_client):
    c = acceptance_client
    h, other = await register(c, "report-versions"), await register(c, "other-report")
    period = dt.date.today().strftime("%Y-%m")
    body = {"period_type": "month", "period_key": period}
    path = f"/api/timeline/reports/month/{period}"
    first = await post(c, h, GENERATE, json=body)
    assert first["preview"] is False
    saved = (await c.put(path, headers=h, json={"version": first["version"], "content_md": "手写月报"})).json()
    candidate = await post(c, h, GENERATE, json={**body, "force_refresh": True})
    assert candidate["preview"] and candidate["version"] == saved["version"]
    assert (await get(c, h, path))["content_md"] == "手写月报"
    payload = {key: candidate[key] for key in ("version", "ticket", "content_md")}
    assert (await c.put(path, headers=other, json=payload)).status_code == 404
    assert (await c.put(path, headers=h, json={**payload, "content_md": "changed"})).status_code == 409
    applied = await c.put(path, headers=h, json=payload)
    assert applied.status_code == 200 and applied.json()["source"] == "local"
    assert applied.json()["can_restore"]
    assert (await c.put(path, headers=h, json=payload)).status_code == 409
    restore = path + "/restore"
    old = await post(c, h, restore, json={"version": applied.json()["version"]})
    assert old["content_md"] == "手写月报" and old["source"] == "edited"
    assert (await c.post(restore, headers=h, json={"version": applied.json()["version"]})).status_code == 409
    assert (await get(c, h, path))["content_md"] == "手写月报"
    assert (await c.put(path, headers=h, json={"version": saved["version"], "content_md":"过期草稿"})).status_code == 409


async def test_authorized_counts_do_not_change_visible_totals_or_model_scope(acceptance_client, monkeypatch):
    c = acceptance_client
    h = await register(c, "scope-count")
    await post(c, h, "/api/entries", json={"categories": ["study"], "content": "本机随手记", "ai_allowed": False})
    sent = []
    async def probe(kind, system, message, *args, **kwargs):
        sent.append(message)
        raise llm.LLMUnavailable("local")
    monkeypatch.setattr(llm, "generate_json", probe)
    today = dt.date.today()
    year, week, _ = today.isocalendar()
    body = {"period_type": "week", "period_key": f"{year}-W{week:02d}"}
    result = await post(c, h, GENERATE, json=body)
    assert "共 1 条记录" in result["content_md"] and "可用 0 条" in result["content_md"]
    assert "本机随手记" not in result["content_md"] and not sent
    await post(c, h, "/api/entries", json={"categories": ["work"], "title": "允许参与", "ai_allowed": True})
    result = await post(c, h, GENERATE, json=body)
    assert "共 2 条记录" in result["content_md"] and "可用 1 条" in result["content_md"]
    assert len(sent) == 1 and "本机随手记" not in sent[0] and "允许参与" in sent[0]
    assert "记录数:1" in sent[0] and "记录数:2" not in sent[0]
