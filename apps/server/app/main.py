"""LifeOS FastAPI entry point."""
import asyncio
import contextlib
import datetime as dt
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from sqlalchemy import delete as sa_delete
from sqlalchemy import select

from .config import settings
from .db import init_db
from .api import auth as auth_router
from .api import entries as entries_router
from .api import growth as growth_router
from .api import knowledge as knowledge_router
from .api import llm as llm_router
from .api import projections as projections_router
from .api import stats as stats_router
from .api import tasks as tasks_router
from .api import timeline as timeline_router
from .api import tokens as tokens_router
from .models import User
from .services import mcp_server

log = logging.getLogger("lifeos.scheduler")

DIST_DIR = Path(__file__).resolve().parent.parent.parent / "web" / "dist"


def due_jobs(now: dt.datetime) -> list[str]:
    """Pure helper (P1-6): which daily jobs should run at `now`."""
    jobs = []
    if now.hour == 1 and now.minute == 0:
        jobs.append("prev_summary")
    if now.hour == 2 and now.minute == 0:
        jobs.append("auto_plan")
    if now.hour == 2 and now.minute == 30:
        jobs.append("auto_backup")
    if now.hour == settings.daily_summary_hour and now.minute == settings.daily_summary_minute:
        jobs.append("today_summary")
    return jobs


async def run_daily_jobs(now: dt.datetime, *, catch_up: bool = False) -> dict:
    from . import db as appdb
    from .api.llm import ensure_daily_summary
    from .models import LLMCache

    jobs = due_jobs(now)
    if catch_up:
        jobs = []
        if now.time() >= dt.time(1):
            jobs.append("prev_summary")
        if now.time() >= dt.time(2):
            jobs.append("auto_plan")
        if now.time() >= dt.time(2, 30):
            jobs.append("auto_backup")
        if now.time() >= dt.time(settings.daily_summary_hour, settings.daily_summary_minute):
            jobs.append("today_summary")
    if not jobs:
        return {}

    ran = {}
    if "auto_backup" in jobs:
        # 部署级任务：一次跑完所有账户并轮转；run_nightly 内部有当日防重
        try:
            from .api.knowledge import KNOWLEDGE_DIR
            from .services import backup_auto

            result = await backup_auto.run_nightly(KNOWLEDGE_DIR)
            if result and not result.get("skipped"):
                ran["auto_backup"] = result
        except Exception:
            log.exception("auto backup failed")
        jobs = [job for job in jobs if job != "auto_backup"]
        if not jobs:
            return ran

    async with appdb.SessionLocal() as db:
        user_ids = (await db.scalars(select(User.id))).all()
    for user_id in user_ids:
        for job in jobs:
            async with appdb.SessionLocal() as db:
                try:
                    user = await db.get(User, user_id)
                    if user is None:
                        continue
                    if job == "auto_plan":
                        result = await tasks_router.run_auto_plan(db, user, day=now.date())
                        changed = result["created"]
                    else:
                        day = now.date() - dt.timedelta(days=job == "prev_summary")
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


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    scheduler = asyncio.create_task(daily_scheduler())
    try:
        yield
    finally:
        # Wait for the scheduler to drop its session before the caller tears the
        # engine down: a cancelled-but-still-running task races the pool shutdown
        # and can leave a connection close that never completes.
        scheduler.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await scheduler


app = FastAPI(title="LifeOS", version="1.0.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://127.0.0.1:5173", "http://localhost:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth_router.router)
app.include_router(entries_router.router)
app.include_router(growth_router.router)
app.include_router(tasks_router.router)
app.include_router(llm_router.router)
app.include_router(projections_router.router)
app.include_router(stats_router.router)
app.include_router(timeline_router.router)
app.include_router(knowledge_router.router)
app.include_router(tokens_router.router)
app.include_router(mcp_server.router)


@app.get("/api/health")
async def health():
    return {"status": "ok", "app": "LifeOS", "version": "1.0.0"}


# Serve built frontend (single-port mode)
# 页面入口与 sw.js：可以缓存，但每次使用前必须向服务器重新验证
REVALIDATE = {"Cache-Control": "no-cache"}
if DIST_DIR.exists():
    app.mount("/assets", StaticFiles(directory=DIST_DIR / "assets"), name="assets")

    @app.get("/{full_path:path}")
    async def spa(full_path: str):
        # 未知的 /api/* 路径返回 404 JSON，而不是把 SPA 壳喂给 API 调用方
        if full_path == "api" or full_path.startswith("api/"):
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        target = DIST_DIR / full_path
        if full_path and target.is_file():
            # sw.js 每次都向服务器重新验证，浏览器才不会错过新版本
            return FileResponse(target, headers=REVALIDATE if full_path == "sw.js" else None)
        # 页面入口不带缓存头时浏览器会按启发式缓存，重新构建后可能继续打开旧页面
        return FileResponse(DIST_DIR / "index.html", headers=REVALIDATE)


if __name__ == "__main__":
    # python -m app.main — host/port come from config/server.json
    import uvicorn

    from .config import load_server_config

    _srv = load_server_config()
    uvicorn.run(app, host=_srv.get("host", "127.0.0.1"), port=int(_srv.get("port", 8000)))
