"""LLM endpoints: task generation, action splitting, daily summary (M3)."""
from __future__ import annotations

import datetime as dt

from fastapi import Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..route_group import RouteGroup
from ..auth import get_admin_user, get_current_user
from ..db import get_db
from ..models import Goal, Granularity, Task, User
from ..services import llm, scope
from ..services.summaries import build_daily_summary_text, ensure_daily_summary
from . import plan_writes

router = RouteGroup(prefix="/api/llm", tags=["llm"])


class GenTasksIn(BaseModel):
    goal_id: int
    granularity: Granularity
    profile_summary: str | None = None
    force_refresh: bool = False
    apply: bool = False


class GenActionsIn(BaseModel):
    task_id: int
    preference: str | None = None
    apply: bool = False


async def _profile_summary(db: AsyncSession, user: User) -> str:
    """Context built only from AI-authorized entries (scope.py intersection)."""
    entries = await scope.ai_visible_entries(db, user.id)
    cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=90)
    lines = [
        f"[{e.primary_category.value}] {(e.title or e.content or '')[:80]}"
        for e in entries
        if e.created_at.replace(tzinfo=dt.timezone.utc) >= cutoff
    ]
    return "\n".join(lines[-50:])


@router.post("/generate-tasks")
async def generate_tasks(
    body: GenTasksIn, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    goal = (
        await db.execute(select(Goal).where(Goal.id == body.goal_id, Goal.user_id == user.id))
    ).scalar_one_or_none()
    if goal is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Goal not found")
    profile = body.profile_summary or await _profile_summary(db, user)
    try:
        tasks, cached = await llm.generate_task_batch(
            db, goal.title, goal.description or "", body.granularity.value, profile
        )
        result = {"tasks": tasks, "degraded": False, "cached": cached}
    except llm.LLMUnavailable as exc:
        tasks = llm.fallback_tasks(goal.title, body.granularity.value)
        result = {"tasks": tasks, "degraded": True, "cached": False, "error": str(exc)}
    if body.apply:
        batch = [Task(user_id=user.id, goal_id=goal.id, granularity=body.granularity,
                      title=item["title"].strip()[:256], priority=item["priority"],
                      estimate_hours=item["estimate_hours"]) for item in tasks]
        created = await plan_writes.save_tasks(db, goal, batch)
        result.update(created=len(created), skipped=len(batch) - len(created))
    return result


@router.post("/generate-actions")
async def generate_actions(
    body: GenActionsIn, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    task = (
        await db.execute(select(Task).where(Task.id == body.task_id, Task.user_id == user.id))
    ).scalar_one_or_none()
    if task is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Task not found")
    day = dt.date.today()
    try:
        actions = await llm.generate_actions(db, task.title, body.preference or "")
        degraded = False
    except llm.LLMUnavailable:
        actions = llm.fallback_actions(task.title)
        degraded = True
    result = {"actions": actions, "degraded": degraded}
    if body.apply:
        created = await plan_writes.save_actions(db, task, day, actions)
        result.update(created=created, skipped=len(actions) - created)
    return result


class SummaryIn(BaseModel):
    date: dt.date | None = None
    force_refresh: bool = False


class ReviewPreference(BaseModel):
    enabled: bool


@router.put("/auto-review")
async def set_auto_review(
    body: ReviewPreference, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    user.auto_ai_review = body.enabled
    await db.commit()
    return {"enabled": body.enabled}


@router.post("/daily-summary")
async def daily_summary(
    body: SummaryIn, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    day = body.date or dt.date.today()
    result = await ensure_daily_summary(db, user, day, force=body.force_refresh)
    if "todos" not in result:  # stored hit: recompute meta for UI
        _, meta = await build_daily_summary_text(db, user, day)
        result.update(meta)
    return result


class SummaryEditIn(BaseModel):
    content_md: str


@router.get("/daily-summary")
async def get_daily_summary(
    date: dt.date | None = None,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Stored-only lookup (no LLM call): for showing an existing summary by default."""
    from ..models import DailySummary

    day = date or dt.date.today()
    stored = (
        await db.execute(
            select(DailySummary).where(
                DailySummary.user_id == user.id, DailySummary.summary_date == day
            )
        )
    ).scalar_one_or_none()
    if stored is None:
        return {"auto_ai_review": user.auto_ai_review, "exists": False, "summary": "", "ai_generated": True}
    return {"auto_ai_review": user.auto_ai_review, "source": stored.source, "exists": True, "summary": stored.content_md, "ai_generated": stored.ai_generated}


@router.put("/daily-summary/{day}")
async def edit_daily_summary(
    day: dt.date, body: SummaryEditIn,
    user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    """User edits the summary in the UI; persists with ai_generated=False."""
    from ..models import DailySummary

    stored = (
        await db.execute(
            select(DailySummary).where(
                DailySummary.user_id == user.id, DailySummary.summary_date == day
            )
        )
    ).scalar_one_or_none()
    if stored is None:
        stored = DailySummary(user_id=user.id, summary_date=day, content_md=body.content_md, ai_generated=False)
        db.add(stored)
    else:
        stored.content_md = body.content_md
        stored.ai_generated = False
    stored.source = "edited"
    await db.commit()
    return {"ok": True, "ai_generated": stored.ai_generated}


@router.get("/models")
async def list_models(user: User = Depends(get_current_user)):
    """Model picker source: try the provider's OpenAI-compatible /models listing;
    fall back to a preset list of known Zhipu models."""
    import httpx

    from ..config import load_llm_config

    cfg = load_llm_config()
    base_url = (cfg.get("base_url") or "https://open.bigmodel.cn/api/paas/v4").rstrip("/")
    api_key = cfg.get("api_key")
    source = "preset"
    models: list[str] = []
    if api_key:
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                r = await client.get(f"{base_url}/models", headers={"Authorization": f"Bearer {api_key}"})
            if r.status_code == 200:
                data = r.json()
                items = data.get("data", data if isinstance(data, list) else [])
                models = sorted(
                    m.get("id") for m in items if isinstance(m, dict) and m.get("id")
                )
                if models:
                    source = "provider"
        except Exception:
            pass
    if not models:
        models = PRESET_MODELS
    return {"models": models, "source": source}


PRESET_MODELS = [
    "glm-5.3-flash",
    "glm-5.3",
    "glm-5.2",
    "glm-4.5",
    "glm-4.5-flash",
]


THINKING_LEVELS = ("default", "off", "low", "medium", "high")
THINKING_LEVELS_CN = {"default": "默认", "off": "关闭", "low": "低", "medium": "中", "high": "高"}


class LLMConfigIn(BaseModel):
    base_url: str | None = Field(default=None, max_length=256)
    model: str | None = Field(default=None, max_length=64)
    api_key: str | None = Field(default=None, max_length=256)
    thinking: str | None = Field(default=None, max_length=8)


@router.get("/config")
async def get_config(user: User = Depends(get_current_user)):
    from ..config import load_llm_config

    cfg = load_llm_config()
    key = cfg.get("api_key") or ""
    masked = f"{'*' * max(6, len(key) - 4)}{key[-4:]}" if key else ""
    return {
        "base_url": cfg.get("base_url") or "https://open.bigmodel.cn/api/paas/v4",
        "model": cfg.get("model") or "glm-5.3-flash",
        "preset_models": PRESET_MODELS,
        "has_api_key": bool(key),
        "api_key_masked": masked,
        "thinking": cfg.get("thinking") if cfg.get("thinking") in THINKING_LEVELS else "default",
    }


@router.get("/config/reveal")
async def reveal_key(admin: User = Depends(get_admin_user)):
    """Admin only: return the stored key so the owner can view it."""
    from ..config import load_llm_config

    return {"api_key": load_llm_config().get("api_key") or ""}


@router.put("/config")
async def set_config(body: LLMConfigIn, admin: User = Depends(get_admin_user)):
    """Admin only: persist LLM endpoint/model/key to config/llm_config.json."""
    from ..config import load_llm_config, save_llm_config
    from ..services import llm as llm_svc

    cfg = load_llm_config()
    if body.base_url is not None:
        cfg["base_url"] = body.base_url.strip()
    if body.model is not None:
        cfg["model"] = body.model.strip()
    if body.api_key is not None:
        cfg["api_key"] = body.api_key.strip()
    if body.thinking is not None:
        if body.thinking not in THINKING_LEVELS:
            raise HTTPException(
                422, "thinking must be default|off|low|medium|high"
            )
        cfg["thinking"] = body.thinking
    save_llm_config(cfg)
    llm_svc.set_api_key(cfg.get("api_key"))
    return {
        "ok": True,
        "model": cfg.get("model"),
        "base_url": cfg.get("base_url"),
        "thinking": cfg.get("thinking") or "default",
    }


@router.post("/test")
async def test_llm(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    """Connectivity test: returns real provider error when failing."""
    try:
        data = await llm.generate_json(
            "test", "你是回声服务。只输出 JSON:{\"ok\":true}", "ping", {"ping": True}, db
        )
        return {"ok": True, "cached": data.get("_cached", False)}
    except llm.LLMUnavailable as exc:
        return {"ok": False, "error": str(exc)}
