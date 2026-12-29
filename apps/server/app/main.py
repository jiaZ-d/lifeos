"""LifeOS FastAPI entry point."""
import asyncio
import contextlib
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .db import init_db
from .static_assets import mount_frontend
from .config import settings
from .services import restore_files
from .api import adjustments as adjustments_router
from .api import auth as auth_router
from .api import entries as entries_router
from .api import search as search_router
from .api import exports as exports_router
from .api import focus as focus_router
from .api import growth as growth_router
from .api import inbox as inbox_router
from .api import knowledge as knowledge_router
from .api import llm as llm_router
from .api import period_reports as period_reports_router
from .api import plans as plans_router
from .api import daily_plan as daily_plan_router
from .api import continuity as continuity_router
from .api import projections as projections_router
from .api import stats as stats_router
from .api import tasks as tasks_router
from .api import reviews as reviews_router
from .api import timers as timers_router
from .api import timeline as timeline_router
from .api import tokens as tokens_router
from .api import mcp_server
from .services.backup_auto import migrate_settings
from .services.scheduler import daily_scheduler, due_jobs, run_daily_jobs

DIST_DIR = Path(__file__).resolve().parent.parent.parent / "web" / "dist"


@asynccontextmanager
async def lifespan(app: FastAPI):
    migrate_settings()
    await init_db()
    await restore_files.recover(settings.files_dir, stats_router.BACKUP_DIR)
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


app = FastAPI(title="LifeOS", version="2.12.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://127.0.0.1:5173", "http://localhost:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-LifeOS-Entry-Id", "X-LifeOS-Entry-State", "X-LifeOS-Note-Id", "X-LifeOS-Created-At"],
)

for module in (
    auth_router, adjustments_router, entries_router, search_router,
    growth_router, exports_router, focus_router, tasks_router,
    plans_router, daily_plan_router, continuity_router, reviews_router,
    llm_router, projections_router, stats_router, timers_router,
    timeline_router, period_reports_router, inbox_router, knowledge_router, tokens_router,
    mcp_server,
):
    module.router.register(app)


@app.get("/api/health")
async def health():
    return {"status": "ok", "app": "LifeOS", "version": app.version}


# Register the browser fallback only after all API routes.
if DIST_DIR.is_dir():
    mount_frontend(app, DIST_DIR)


if __name__ == "__main__":
    # python -m app.main — host/port come from config/server.json
    import uvicorn

    from .config import load_server_config

    _srv = load_server_config()
    uvicorn.run(app, host=_srv.get("host", "127.0.0.1"), port=int(_srv.get("port", 8000)))
