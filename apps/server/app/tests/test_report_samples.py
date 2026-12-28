"""Period reports keep exact totals, deterministic samples and opt-outs at every size."""
import datetime as dt

from sqlalchemy import insert, select

from app import db
from app.models import Entry, PrivacySetting, User
from app.services import llm, report_samples
from .acceptance import acceptance_client, get, post, register


def test_allocations_are_stable_balanced_and_never_exceed_the_prompt_budget():
    for counts in ({}, {"work": 1}, {"work": 2, "study": 38}, {"study": 3, "work": 10000, "social": 1},
                   {str(i): n for i, n in enumerate((2000, 3000, 1500, 157, 3050, 263))}):
        positions = report_samples.model_positions(counts)
        assert positions == report_samples.model_positions(dict(reversed(counts.items())))
        assert sum(map(len, positions.values())) == min(40, sum(counts.values()))
        for key, size in counts.items():
            assert min(positions[key]) == 1 and max(positions[key]) == size
            gaps = [b - a for a, b in zip(sorted(positions[key]), sorted(positions[key])[1:])]
            assert not gaps or max(gaps) - min(gaps) <= 1


async def test_compact_report_keeps_first_and_last_and_never_sends_disallowed_text(acceptance_client, monkeypatch):
    c = acceptance_client
    h = await register(c, "sample-owner")
    await register(c, "sample-other")
    sent = []

    async def probe(kind, system, message, *args, **kwargs):
        sent.append(message)
        raise llm.LLMUnavailable("Use the local template")

    monkeypatch.setattr(llm, "generate_json", probe)
    async with db.SessionLocal() as session:
        uid, other = (await session.scalars(select(User.id).order_by(User.id))).all()
        session.add(PrivacySetting(user_id=uid, category="diet", ai_allowed=False))
        rows = []

        def add(date, title, category="work", *, user=uid, private=False, allowed=True, secondary=None, body=""):
            rows.append(dict(
                user_id=user, title=title, primary_category=category, categories=[category] + (secondary or []),
                is_private=private, ai_allowed=allowed, content=body, created_at=date,
            ))

        head, tail = dt.datetime(2024, 1, 1), dt.datetime(2024, 12, 31, 23, 59)
        add(head, "禁止私密", private=True)
        add(head, "禁止逐条", allowed=False)
        add(head, "禁止附加分类", secondary=["diet"])
        add(head, "禁止默认分类", "social")
        add(head, "禁止其他账户", user=other)
        add(head - dt.timedelta(seconds=1), "禁止上期")
        add(tail + dt.timedelta(minutes=1), "禁止下期")
        for i in range(99):
            add(head, f"进度{i:03d}", body="禁止使用有标题记录的正文" * 512)
        add(head, "第一次晨跑", "exercise")
        add(head, "阅读提纲", "study")
        add(tail, "最后一次晨跑", "exercise")
        add(tail, "", body="年底总结" + "字" * 56 + "禁止超长")
        await session.execute(insert(Entry), rows)
        await session.commit()

    path = "/api/timeline/reports/generate"
    body = {"period_type": "year", "period_key": "2024"}
    summary = await get(c, h, "/api/timeline?view=year&date=2024-01-01&limit=5")
    brief = await post(c, h, path, json={**body, "compact": True})
    original = await post(c, h, path, json=body)
    assert len(sent) == 2 and sent[0] == sent[1]
    assert brief["content_md"] == original["content_md"] and original["preview"]
    facts = brief["facts"]
    assert "entries" not in facts and "sample" not in facts
    assert facts["period_count"] == summary["overview"]["entries"] == 107
    assert facts["total_entries"] == summary["usable_entries"] == 103 and facts["sample_size"] == 40
    assert facts["category_counts"] == {"work": 100, "study": 1, "exercise": 2}
    assert len(original["facts"]["entries"]) == 103
    sample = original["facts"]["sample"].splitlines()
    assert len(sample) == len(set(sample)) == 40
    assert sample[0] == "[work] 进度000" and sample[-1] == "[work] 年底总结" + "字" * 56
    for text in (sent[0], brief["content_md"], str(original)):
        assert "禁止" not in text
        assert all(key in text for key in ["进度000", "进度033", "进度066", "年底总结", "阅读提纲", "第一次晨跑", "最后一次晨跑"])
    assert "工作：100 条" in brief["content_md"] and "等 100 条" in brief["content_md"]
    assert "进度001" not in brief["content_md"]

    # A changed preference invalidates both the count and the samples without
    # rewriting entries or relying on a cached decision.
    async with db.SessionLocal() as session:
        session.add(PrivacySetting(user_id=uid, category="work", ai_allowed=False))
        await session.commit()
    after = await post(c, h, path, json={**body, "compact": True})
    assert after["facts"]["total_entries"] == after["facts"]["sample_size"] == 3
    assert "进度" not in sent[-1] and "进度" not in after["content_md"]


async def test_local_mode_sample_read_and_changed_payload_never_invoke_model(acceptance_client, monkeypatch):
    c = acceptance_client
    h = await register(c, "check-before-send")
    other = await register(c, "other-report")
    sent = []

    async def model(kind, system, message, *args):
        sent.append((kind, message))
        return {"report": "根据授权摘录得到的报告"}

    monkeypatch.setattr(llm, "generate_json", model)
    label = str(dt.date.today().year)
    root = "/api/timeline/reports/"
    report = root + "year/" + label
    preview = report + "/sample"
    body = {"period_type": "year", "period_key": label, "compact": True}
    first = await post(c, h, "/api/entries", json={
        "categories": ["work"], "title": "保存的第一个版本", "ai_allowed": True,
    })
    response = await c.get(preview, headers=h)
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    checked = response.json()
    assert checked["samples"] == [["work", "保存的第一个版本"]]
    assert checked["category_counts"] == {"work": 1} and checked["total_entries"] == 1
    assert await get(c, h, preview) == checked
    assert not (await get(c, h, report))["exists"] and not sent
    assert (await get(c, other, preview))["samples"] == []

    # The model is available. Even a caller trying to toggle the local route
    # to false must get a local report and no model activity.
    saved = await post(c, h, root + "local", json={**body, "local_only": False})
    assert saved["source"] == "local" and not saved["degraded"] and not sent
    data = {**body, "expected_sample": checked["revision"]}
    updated = await c.put("/api/entries/" + str(first["id"]), json={"title": "修订后的版本"}, headers=h)
    assert updated.status_code == 200
    stopped = await c.post(root + "generate", json=data, headers=h)
    assert stopped.status_code == 412 and not sent
    assert (await get(c, h, report))["content_md"] == saved["content_md"]
    reviewed = await get(c, h, preview)
    assert reviewed["revision"] != checked["revision"] and not sent
    data["expected_sample"] = reviewed["revision"]

    # An unrelated excluded row cannot change the reviewed text or enter it.
    await post(c, h, "/api/entries", json={"categories": ["work"], "title": "勿发送", "ai_allowed": False})
    result = await post(c, h, root + "generate", json=data)
    assert result["source"] == "ai" and result["preview"] and not result["degraded"]
    assert len(sent) == 1 and sent[0][0] == "report_year"
    assert "勿发送" not in sent[0][1] and "修订后的版本" in sent[0][1]
    assert (await get(c, h, report))["content_md"] == saved["content_md"]
    async with db.SessionLocal() as session:
        uid = await session.scalar(select(User.id).where(User.username == "check-before-send"))
        session.add(PrivacySetting(user_id=uid, category="work", ai_allowed=False))
        await session.commit()
    assert (await c.post(root + "generate", json=data, headers=h)).status_code == 412
    assert not (await get(c, h, preview))["samples"] and len(sent) == 1
    for invalid in ("year/9999", "month/2024-13", "week/2024-W00", "month/2024-02-extra", "day/2024-01-01"):
        assert (await c.get(root + invalid + "/sample", headers=h)).status_code in (400, 422)
