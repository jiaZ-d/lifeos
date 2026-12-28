"""LLM adapter: OpenAI-compatible endpoint, default Zhipu GLM (design §5).

Rules (P1-4): JSON parse failure -> retry with error feedback (max 2),
timeout 60s, cache 24h in llm_cache table, template fallback on failure.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import math
import time

from sqlalchemy import delete as sa_delete
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import load_llm_config, settings
from ..models import LLMCache
from . import prompts

log = logging.getLogger("lifeos.llm")

PROMPT_VERSION = "v2"
TEMPERATURE = 0.0


class LLMUnavailable(Exception):
    pass


def _runtime() -> dict:
    """Effective LLM settings: persisted config overrides defaults (model/base_url/api_key/thinking)."""
    cfg = load_llm_config()
    return {
        "base_url": cfg.get("base_url") or settings.llm_base_url,
        "model": cfg.get("model") or settings.llm_model,
        "api_key": cfg.get("api_key") or _API_KEY,
        "thinking": cfg.get("thinking") or "default",
    }


def _cache_key(func: str, payload: dict, messages: list[dict], owner: tuple) -> str:
    cfg = _runtime()
    raw = json.dumps(
        {"function": func, "payload": payload, "messages": messages, "owner": owner,
         "version": PROMPT_VERSION, "temperature": TEMPERATURE, "endpoint": cfg["base_url"],
         "model": cfg["model"], "thinking": cfg["thinking"]},
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(raw.encode()).hexdigest()


async def _cache_get(_db: AsyncSession, key: str) -> dict | None:
    """Uses its OWN short session so cache errors never poison the request session."""
    from ..db import SessionLocal

    async with SessionLocal() as db:
        row = (
            await db.execute(select(LLMCache).where(LLMCache.cache_key == key))
        ).scalar_one_or_none()
        if row is None:
            return None
        # models.utcnow() stores local wall time, including in SQLite's naive DateTime.
        created = row.created_at.astimezone(dt.timezone.utc)
        age = dt.datetime.now(dt.timezone.utc) - created
        if not dt.timedelta() <= age < dt.timedelta(hours=settings.llm_cache_hours):
            await db.delete(row)  # drop expired row so re-insert won't collide
            await db.commit()
            return None
        return json.loads(row.response)


async def _cache_put(_db: AsyncSession, key: str, response: dict) -> None:
    """Upsert into llm_cache using its OWN short session (never poisons the
    request session; concurrent/duplicate keys are handled by delete-then-insert)."""
    from ..db import SessionLocal

    async with SessionLocal() as db:
        try:
            await db.execute(sa_delete(LLMCache).where(LLMCache.cache_key == key))
            db.add(LLMCache(cache_key=key, response=json.dumps(response, ensure_ascii=False)))
            await db.commit()
        except Exception as exc:
            await db.rollback()
            log.warning("llm cache write failed: %s", type(exc).__name__)


async def _call_glm(messages: list[dict], force_json: bool) -> str:
    """Async openai-SDK call against the configured OpenAI-compatible endpoint."""
    from openai import APIStatusError, AsyncOpenAI

    cfg = _runtime()
    if not cfg["api_key"]:
        raise LLMUnavailable("LLM API key not configured (set it in Settings)")
    client = AsyncOpenAI(
        api_key=cfg["api_key"], base_url=cfg["base_url"], timeout=settings.llm_timeout_seconds
    )
    kwargs: dict = {"model": cfg["model"], "messages": messages, "temperature": TEMPERATURE}
    # 思考强度(智谱 GLM 混合推理/OpenAI 兼容端点,实测两种参数均生效):
    # off -> thinking.type=disabled;low/medium/high -> reasoning_effort
    thinking = cfg.get("thinking") or "default"
    if thinking == "off":
        kwargs["extra_body"] = {"thinking": {"type": "disabled"}}
    elif thinking in ("low", "medium", "high"):
        kwargs["reasoning_effort"] = thinking
    if force_json:
        kwargs["response_format"] = {"type": "json_object"}
    async with client:
        try:
            resp = await client.chat.completions.create(**kwargs)
        except APIStatusError as exc:
            # Some compatible reasoning models accept only their default temperature.
            if exc.status_code not in (400, 422) or "temperature" not in str(exc).lower():
                raise
            kwargs.pop("temperature")
            resp = await client.chat.completions.create(**kwargs)
    return resp.choices[0].message.content or ""


_API_KEY: str | None = None


def set_api_key(key: str | None) -> None:
    global _API_KEY
    _API_KEY = key


def _validate_plan(func: str, data: dict, payload: dict) -> None:
    """Normalize legacy list keys and validate plans before caching or persistence."""
    if func == "goal_next_step":
        title = data.get("action")
        if not isinstance(title, str) or not 1 <= len(title.strip()) <= 60:
            raise ValueError("action 需为 1 至 60 字的待办标题")
        if "references" in payload:
            refs = data.get("references")
            if (not isinstance(refs, list) or any(r not in payload["references"] for r in refs)
                    or len(set(refs)) != len(refs)):
                raise ValueError("references 只能列出本次 records 中实际使用的唯一 ref，无引用时返回空数组")
        return
    if func == "month_plan":
        field = "plan"
        items = data.get(field, data.get("tasks"))
        minimum = maximum = payload["m"]
    elif func == "gen_tasks":
        field = "tasks"
        items = data.get(field) or data.get("task_list") or data.get("items")
        minimum, maximum = 2, 4
    elif func == "gen_actions":
        field = "actions"
        items = data.get(field) or data.get("action_list") or data.get("items")
        minimum, maximum = 2, 6
    elif func == "goal_suggestions":
        field = "suggestions"
        items = data.get(field)
        minimum = maximum = 3
    else:
        return
    if not isinstance(items, list) or not minimum <= len(items) <= maximum:
        raise ValueError(f"{field} 的项数应在 {minimum} 至 {maximum} 之间")
    seen = set()
    for index, item in enumerate(items, 1):
        title = item.get("title") if isinstance(item, dict) else None
        if not isinstance(title, str) or not 1 <= len(title.strip()) <= 256 or title.strip() in seen:
            raise ValueError("标题不得为空、重复或超过 256 字")
        seen.add(title.strip())
        if func == "gen_actions":
            if type(item.get("minutes")) is not int or not 15 <= item["minutes"] <= 60:
                raise ValueError("minutes 需为 15 至 60 的整数")
        elif func in ("gen_tasks", "month_plan"):
            if type(item.get("priority")) is not int or item["priority"] not in (1, 2, 3):
                raise ValueError("priority 需为 1、2 或 3")
            hours = item.get("estimate_hours")
            if type(hours) not in (int, float) or not 0 < hours < math.inf:
                raise ValueError("estimate_hours 需为正数")
            offset = item.get("month_offset")
            if func == "month_plan" and (type(offset) is not int or offset != index):
                raise ValueError("month_offset 必须从 1 开始连续递增")
        elif func == "goal_suggestions":
            if item.get("dimension") not in ("growth", "career", "health", "finance", "relationship"):
                raise ValueError("dimension 需为约定的目标维度")
            if not isinstance(item.get("description"), str) or not item["description"].strip():
                raise ValueError("description 需给出验收条件")
    data[field] = items


async def generate_json(func: str, system: str, user: str, payload: dict, db: AsyncSession,
                        *, verify_scope=None) -> dict:
    """Cached, retrying JSON generation. Raises LLMUnavailable on final failure."""
    started = time.perf_counter()

    def trace(result):
        log.info("function=%s elapsed_ms=%d result=%s", func, round((time.perf_counter() - started) * 1000), result)

    messages = [
        {"role": "system", "content": prompts.RULES + "\n" + system},
        {"role": "user", "content": user},
    ]
    owner = db.info.get("llm_user")
    key = _cache_key(func, payload, messages, owner) if owner and _runtime()["api_key"] else None
    if key:
        try:
            cached = await _cache_get(db, key)
            if isinstance(cached, dict):
                _validate_plan(func, cached, payload)
                trace("cached")
                return {**cached, "_cached": True}
        except ValueError:
            trace("invalid_cache")
    last_error = "unavailable"
    original = messages[0]["content"]
    for _ in range(settings.llm_max_retries + 1):
        # A long generation or invalid output may outlive the user's permission.
        if verify_scope:
            await verify_scope()
        try:
            text = await _call_glm(messages, force_json=True)
        except LLMUnavailable:
            trace("unavailable")
            raise
        except Exception:
            last_error = "transport_error"
            trace(last_error)
            continue
        try:
            data = json.loads(text)
        except (TypeError, ValueError, RecursionError):
            last_error = "invalid_json"
            trace(last_error)
            messages = [{"role": "system", "content": original + "\n请修正格式。仅返回合法 JSON"}, messages[1]]
            continue
        try:
            if not isinstance(data, dict):
                raise ValueError("只输出一个 JSON 对象")
            _validate_plan(func, data, payload)
        except ValueError as exc:
            last_error = "invalid_schema"
            trace(last_error)
            reason = str(exc)
            messages = [{"role": "system", "content": original + "\n请修正格式。" + reason}, messages[1]]
            continue
        if verify_scope:
            await verify_scope()
        if key:
            await _cache_put(db, key, data)
        trace("generated")
        return {**data, "_cached": False}
    raise LLMUnavailable(f"LLM failed after retries: {last_error}")


# ---------- prompts ----------

GRANULARITY_CN = {"year": "年度", "month": "月度", "week": "周"}

# Granularity-specific guidance so year/month/week tasks differ in scope (issue #3)
GRANULARITY_GUIDE = {
    "year": "每项对应一项年度里程碑，不写日常动作",
    "month": "每项写本月可交付的阶段成果，不写每周重复事项",
    "week": "每项写本周能完成的具体交付物，以“完成”或“产出”开头",
}


async def generate_task_batch(
    db: AsyncSession,
    goal_title: str,
    goal_description: str,
    granularity: str,
    profile_summary: str,
    parent_context: str | None = None,
) -> tuple[list[dict], bool]:
    guide = GRANULARITY_GUIDE.get(granularity, "")
    system = prompts.tasks(GRANULARITY_CN.get(granularity, granularity), guide)
    parent_line = f"\n上级任务(拆解来源,子任务必须是对它的具体化展开,不得照抄):{parent_context}" if parent_context else ""
    user = f"目标:{goal_title}\n说明:{goal_description or '无'}\n粒度:{GRANULARITY_CN.get(granularity, granularity)}{parent_line}\n现状:{profile_summary or '无记录'}"
    data = await generate_json("gen_tasks", system, user, {"goal": goal_title, "g": granularity, "p": parent_context or ""}, db)
    return data["tasks"], bool(data.get("_cached"))


async def generate_tasks(
    db: AsyncSession,
    goal_title: str,
    goal_description: str,
    granularity: str,
    profile_summary: str,
    parent_context: str | None = None,
) -> list[dict]:
    tasks, _ = await generate_task_batch(db, goal_title, goal_description, granularity, profile_summary, parent_context)
    return tasks


async def generate_month_batch(
    db: AsyncSession, goal_title: str, parent_title: str, months: int, profile_summary: str
) -> tuple[list[dict], bool]:
    """Year task -> monthly PROGRESS PLAN from now to the expected completion,
    循序渐进: early months lay foundations (lower load), later months advance
    and sprint (higher load), cumulative progress tracking the timeline."""
    system = prompts.month_plan(months)
    user = f"目标:{goal_title}\n年度任务:{parent_title}\n月数:{months}(当前月=第1月,最后一个月=预期完成月)\n现状:{profile_summary or '无记录'}"
    data = await generate_json(
        "month_plan", system, user, {"goal": goal_title, "m": months}, db
    )
    return data["plan"], bool(data.get("_cached"))


async def generate_month_plan(
    db: AsyncSession, goal_title: str, parent_title: str, months: int, profile_summary: str
) -> list[dict]:
    plan, _ = await generate_month_batch(db, goal_title, parent_title, months, profile_summary)
    return plan


async def generate_goal_suggestions(db: AsyncSession, report: dict, horizon_years: int) -> list[dict]:
    """Based on a projection report, suggest goals the user could set (issue #2)."""
    system = prompts.goal_suggestions(horizon_years)
    user_msg = (
        f"改善路线:{report.get('improved', '')}\n"
        f"关键变量:{prompts.canonical(report.get('key_variables', []))}\n"
        f"外部趋势:{prompts.canonical(report.get('external_trends', {}))}\n"
        f"健康基线:{report.get('radar', {}).get('health', '')}"
    )
    data = await generate_json(
        "goal_suggestions", system, user_msg, {"h": horizon_years}, db
    )
    return data["suggestions"]


def fallback_goal_suggestions(report: dict, horizon_years: int) -> list[dict]:
    kvs = report.get("key_variables") or ["规律锻炼", "持续学习", "职业深耕"]
    dims = ["health", "growth", "career", "finance", "relationship"]
    out = []
    for i, kv in enumerate(kvs[:3]):
        out.append({
            "title": f"围绕「{kv}」建立长期习惯体系",
            "description": f"针对推演指出的关键变量「{kv}」,在 {horizon_years} 年内形成稳定习惯并逐年提升。",
            "dimension": dims[i % len(dims)],
        })
    return out


async def generate_action_batch(
    db: AsyncSession, task_title: str, preference: str
) -> tuple[list[dict], bool]:
    system = prompts.ACTIONS
    user = f"任务:{task_title}\n日程偏好:{preference or '无'}"
    data = await generate_json("gen_actions", system, user, {"task": task_title}, db)
    return data["actions"], bool(data.get("_cached"))


async def generate_actions(
    db: AsyncSession, task_title: str, preference: str
) -> list[dict]:
    actions, _ = await generate_action_batch(db, task_title, preference)
    return actions


def _first_string(data: dict, keys: list[str], min_len: int = 20) -> str | None:
    """模型偶尔不按 schema 输出键名(如 summary -> summary_md),按候选键
    与最长字符串值兜底提取;避免把整个 dict 的 repr 渲染进页面。"""
    for k in keys:
        v = data.get(k)
        if isinstance(v, str) and v.strip():
            return v
    best = None
    for v in data.values():
        if isinstance(v, str) and len(v) >= min_len and len(v) > len(best or ""):
            best = v
    return best


async def generate_daily_summary(
    db: AsyncSession, entries_text: str, facts: dict
) -> tuple[str, bool]:
    system = prompts.DAILY
    try:
        digest = hashlib.sha256(entries_text.encode()).hexdigest()[:16]
        data = await generate_json("daily_summary", system, entries_text, {"digest": digest}, db)
        text = _first_string(data, ["summary", "summary_md", "content_md", "content", "text"])
        return (text, True) if text else (local_daily_summary(facts), False)
    except LLMUnavailable:
        return local_daily_summary(facts), False


CATEGORY_CN = {
    "work": "工作", "routine": "生活作息", "diet": "饮食",
    "study": "学习", "exercise": "锻炼", "social": "社交",
}


def local_daily_summary(facts: dict) -> str:
    """Markdown digest of the day's structured facts; no model involved, and no
    raw category codes or prompt markup on screen."""
    todos = facts.get("todos") or {}
    done = facts.get("done_titles") or []
    entry_count = facts.get("entry_count", 0)
    done_count = todos.get("done", 0)
    parts = [
        f"今天完成 {done_count} 项待办，留下 {entry_count} 条记录。" if done_count or entry_count
        else "今天还没有待办和记录。"
    ]
    if done:
        parts += ["", "**已完成**", "", *(f"- {title}" for title in done[:8])]
        if len(done) > 8:
            parts.append(f"- 共 {len(done)} 项")
    if facts.get("debt_count"):
        parts += ["", f"另有 {facts['debt_count']} 项欠账待处理。"]
    elif facts.get("open_count"):
        parts += ["", f"还有 {facts['open_count']} 项待办未完成。"]
    grouped: dict[str, list[str]] = {}
    for category, title in facts.get("entries") or []:
        grouped.setdefault(CATEGORY_CN.get(category, category), []).append(title)
    if grouped:
        parts += ["", "**记录**", ""]
        for label, titles in grouped.items():
            shown = "；".join(titles[:3])
            more = f" 等 {len(titles)} 条" if len(titles) > 3 else ""
            parts.append(f"- {label}：{shown}{more}")
    return "\n".join(parts)


def local_period_report(label: str, facts: dict) -> str:
    """Markdown weekly/monthly/yearly report built from structured facts."""
    total = facts.get("period_count", facts["total_entries"])
    parts = [
        f"## {label} · {facts['period_label']}", "",
        f"这段时期共 {total} 条记录，本次摘要可用 {facts['total_entries']} 条，完成 {facts['done_actions']} 项待办"
        + (f"，预计用时共 {facts['estimated_minutes']} 分钟。" if facts.get("estimated_minutes") else "。"),
    ]
    if facts.get("recorded_actions"):
        parts.append(f"其中 {facts['recorded_actions']} 项已记录实际用时，合计 {facts['actual_minutes']} 分钟。")
    grouped: dict[str, list[str]] = {}
    for category, title in facts.get("entries") or []:
        grouped.setdefault(category, []).append(title)
    if grouped:
        counts = facts.get("category_counts") or {}
        parts += ["", "**各分类记录**", ""]
        for key, titles in grouped.items():
            parts.append(f"- {CATEGORY_CN.get(key, key)}：{counts.get(key, len(titles))} 条")
        parts += ["", "**记录摘录**", ""]
        for key, titles in grouped.items():
            shown = "；".join(titles[:4])
            count = counts.get(key, len(titles))
            more = f" 等 {count} 条" if count > 4 else ""
            parts.append(f"- {CATEGORY_CN.get(key, key)}：{shown}{more}")
    else:
        parts += ["", "本次没有获准汇总的记录，已保留原有隐私设置。" if total else "这段时期还没有可汇总的记录。"]
    return "\n".join(parts)


def fallback_tasks(goal_title: str, granularity: str) -> list[dict]:
    """Degraded template tasks when LLM is unavailable (design §5)."""
    label = GRANULARITY_CN.get(granularity, granularity)
    return [
        {"title": f"[{label}]规划「{goal_title}」的第一步", "priority": 1, "estimate_hours": 1, "due_hint": "本周"},
        {"title": f"[{label}]执行「{goal_title}」核心练习 3 次", "priority": 2, "estimate_hours": 3, "due_hint": "本周内"},
        {"title": f"[{label}]回顾「{goal_title}」进展并调整", "priority": 3, "estimate_hours": 0.5, "due_hint": "周末"},
    ]


def fallback_actions(title: str) -> list[dict]:
    return [
        {"title": f"第一步:{title[:20]} 准备", "minutes": 20},
        {"title": f"执行:{title[:20]}", "minutes": 45},
        {"title": f"回顾:{title[:20]} 结果", "minutes": 15},
    ]
