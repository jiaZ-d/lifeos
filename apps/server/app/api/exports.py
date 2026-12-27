"""Read-only, account-scoped download, separate from restore archives."""
import datetime as dt

from fastapi import Depends
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.background import BackgroundTask

from ..route_group import RouteGroup
from ..auth import get_current_user
from ..db import get_db
from ..models import User
from ..services import readable

router = RouteGroup(prefix="/api/goals", tags=["readable-export"])


@router.get("/{goal_id}/export")
async def export_goal(goal_id: int, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    stream = await readable.package(db, user.id, goal_id)

    def chunks():
        try:
            while chunk := stream.read(128 * 1024):
                yield chunk
        finally:
            stream.close()

    filename = f"LifeOS-goal-{goal_id}-{dt.date.today()}.zip"
    return StreamingResponse(chunks(), media_type="application/zip", background=BackgroundTask(stream.close),
                             headers={"Content-Disposition": f'attachment; filename="{filename}"',
                                      "Cache-Control": "private, no-store"})
