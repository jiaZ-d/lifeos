"""Preview and explicitly commit a generated plan, or undo unchanged members."""
import datetime as dt
from typing import Literal

from fastapi import Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..route_group import RouteGroup
from ..auth import get_current_user
from ..db import get_db
from ..models import PlanBatch, User
from ..services import decomposition, plan_receipts as receipts
from . import plan_writes

router = RouteGroup(prefix="/api/plans", tags=["plan-decisions"])


class Preview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_id: int = Field(gt=0, strict=True)
    kind: Literal["year", "month", "week", "action"]
    local: bool = False


class Choice(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    position: int = Field(ge=0, lt=12, strict=True)
    title: str = Field(min_length=1, max_length=256)
    minutes: int | None = Field(default=None, ge=1, le=240, strict=True)
    estimate_hours: float | None = Field(default=None, gt=0, le=8760, allow_inf_nan=False)
    priority: int | None = Field(default=None, ge=1, le=3, strict=True)


class Confirm(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ticket: str = Field(max_length=65536)
    items: list[Choice] = Field(min_length=1, max_length=12)


@router.post("/preview")
async def preview(body: Preview, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    day = dt.date.today()
    source, goal = await receipts.source_rows(db, user.id, body.kind, body.source_id)
    revision = receipts.revision(source, goal)
    items, origin = await decomposition.propose(db, source, goal, body.kind, day, local=body.local)
    source, goal = await receipts.source_rows(db, user.id, body.kind, body.source_id)
    if day != dt.date.today() or revision != receipts.revision(source, goal):
        raise HTTPException(409, "日期或来源已经变化，请重新预览。")
    rows = [decomposition.make_row(source, body.kind, item) for item in items]
    duplicates = await plan_writes.duplicate_flags(db, rows)
    key, ticket = receipts.ticket(user, kind=body.kind, source_id=source.id, revision=revision,
                                  day=day.isoformat(), items=items, origin=origin)
    return {"ticket": ticket, "batch_key": key, "kind": body.kind, "source_title": source.title,
            "day": day, "origin": origin, "items": [{**item, "duplicate": duplicate}
                                                    for item, duplicate in zip(items, duplicates)]}


def _selection(claims, items):
    selected = []
    seen = set()
    for item in items:
        if item.position >= len(claims["items"]) or item.position in seen:
            raise HTTPException(422, "只能选择预览中不同的项目。")
        if (claims["kind"] == "action" and (item.estimate_hours is not None or item.priority is not None)
                or claims["kind"] != "action" and item.minutes is not None):
            raise HTTPException(422, "待办使用分钟，任务使用小时和优先级。")
        seen.add(item.position)
        selected.append({**claims["items"][item.position], **item.model_dump(exclude_none=True)})
    return sorted(selected, key=lambda item: item["position"])


@router.post("/confirm")
async def confirm(body: Confirm, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    claims = receipts.unpack(body.ticket, user)
    if claims.get("kind") not in {"year", "month", "week", "action"}:
        raise HTTPException(422, "请选择拆解预览。")
    await plan_writes.lock_account(db, user.id)
    # A lost response, another window or an edited retry must return the original outcome.
    prior = await receipts.lookup(db, user.id, claims["key"])
    if prior:
        return receipts.describe(prior, replay=True)
    source, goal = await receipts.source_rows(db, user.id, claims["kind"], claims["source_id"])
    if claims["day"] != dt.date.today().isoformat() or claims["revision"] != receipts.revision(source, goal):
        raise HTTPException(409, "日期或来源已经变化，请重新预览。")
    selected = _selection(claims, body.items)
    rows = [decomposition.make_row(source, claims["kind"], item) for item in selected]
    duplicates = await plan_writes.duplicate_flags(db, rows)
    return await receipts.commit_batch(db, user.id, claims, source.title, selected, rows, duplicates)


@router.get("/history")
async def history(page: int = Query(1, ge=1, le=100000), adjustments: bool = False,
                  user: User = Depends(get_current_user),
                  db: AsyncSession = Depends(get_db)):
    schedule = PlanBatch.kind.in_(("adjust", "schedule", "split"))
    purpose = schedule if adjustments else ~schedule
    batches = (await db.scalars(select(PlanBatch).where(PlanBatch.user_id == user.id, purpose)
                                .order_by(PlanBatch.id.desc()).offset(5 * (page - 1)).limit(6))).all()
    return {"items": [receipts.describe(batch) for batch in batches[:5]], "more": len(batches) > 5}


@router.post("/{key}/undo")
async def undo(key: str, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    await plan_writes.lock_account(db, user.id)
    batch = await receipts.lookup(db, user.id, key)
    if not batch:
        raise HTTPException(404, "未找到本账户的计划批次。")
    return await receipts.undo(db, user.id, batch)
