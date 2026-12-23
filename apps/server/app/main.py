"""LifeOS FastAPI entry point."""
import asyncio
import contextlib
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse

from .db import init_db
from .config import settings
from .services import restore_files
from .api import auth as auth_router
from .api import entries as entries_router
from .api import growth as growth_router
from .api import knowledge as knowledge_router
from .api import llm as llm_router
from .api import projections as projections_router
from .api import stats as stats_router
from .api import tasks as tasks_router
from .api import reviews as reviews_router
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


app = FastAPI(title="LifeOS", version="2.1.0", lifespan=lifespan)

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
app.include_router(reviews_router.router)
app.include_router(llm_router.router)
app.include_router(projections_router.router)
app.include_router(stats_router.router)
app.include_router(timeline_router.router)
app.include_router(knowledge_router.router)
app.include_router(tokens_router.router)
app.include_router(mcp_server.router)


@app.get("/api/health")
async def health():
    return {"status": "ok", "app": "LifeOS", "version": "2.1.0"}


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
