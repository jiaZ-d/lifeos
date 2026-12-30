"""Daily jobs shared by exact-time invocation and application catch-up."""
from __future__ import annotations

import asyncio
import datetime as dt
import logging
from pathlib import Path

from sqlalchemy import delete as sa_delete, select

from .. import db as appdb
from ..config import SUMMARY_RECHECK_TIME, settings
from ..models import LLMCache, User
from . import backup_auto
from .planning import AUTO_PLAN_TIME, plan_candidates, run_auto_plan
from .summaries import ensure_daily_summary, summary_candidates

log = logging.getLogger("lifeos.scheduler")


def due_jobs(now: dt.datetime, *, catch_up: bool = False) -> list[str]:
    schedule = {
        "prev_summary": SUMMARY_RECHECK_TIME,
        "auto_plan": AUTO_PLAN_TIME,
        "auto_backup": dt.time(2, 30),
        "today_summary": settings.summary_time,
    }
    minute = now.time().replace(second=0, microsecond=0)
    return [job for job, at in schedule.items() if minute == at or (catch_up and minute > at)]


async def run_daily_jobs(now: dt.datetime, *, catch_up: bool = False) -> dict:
    jobs = due_jobs(now, catch_up=catch_up)
    if not jobs:
        return {}

    ran = {}
    if "auto_backup" in jobs:
        # 部署级任务：一次跑完所有账户并轮转；run_nightly 内部有当日防重
        try:
            result = await backup_auto.run_nightly(Path(settings.files_dir) / "knowledge")
            if result and not result.get("skipped"):
                ran["auto_backup"] = result
        except Exception:
            log.exception("auto backup failed")
        jobs = [job for job in jobs if job != "auto_backup"]
        if not jobs:
            return ran

    # Select each job after the preceding one commits: planning can create a
    # user's first activity of the day and make a summary eligible on this tick.
    for job in jobs:
        day = now.date() - dt.timedelta(days=job == "prev_summary")
        if job == "auto_plan":
            query = plan_candidates(day)
        else:
            query = summary_candidates(day) if catch_up else select(User.id)
        async with appdb.SessionLocal() as db:
            user_ids = (await db.scalars(query)).all()
        for user_id in user_ids:
            async with appdb.SessionLocal() as db:
                try:
                    user = await db.get(User, user_id)
                    if user is None:
                        continue
                    if job == "auto_plan":
                        result = await run_auto_plan(db, user, day=now.date())
                        changed = result["created"]
                    else:
                        result = await ensure_daily_summary(db, user, day, automatic=True, require_activity=catch_up)
                        changed = result["regenerated"]
                    if changed:
                        ran.setdefault(job, []).append(user_id)
                except Exception:
                    log.exception("daily job %s failed for user %s", job, user_id)
    if not catch_up or now.minute == 0:
        async with appdb.SessionLocal() as db:
            await db.execute(sa_delete(LLMCache).where(
                LLMCache.created_at < now.astimezone(dt.timezone.utc) - dt.timedelta(hours=settings.llm_cache_hours)
            ))
            await db.commit()
    return ran


async def daily_scheduler():
    while True:
        try:
            ran = await run_daily_jobs(dt.datetime.now(), catch_up=True)
            if ran:
                log.info("daily jobs: %s", ran)
        except Exception:
            log.exception("scheduler tick failed")
        await asyncio.sleep(60)
