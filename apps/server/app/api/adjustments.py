"""Apply exactly the changes shown, after recomputing under a short write lock."""
import datetime as dt

from fastapi import Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from ..route_group import RouteGroup
from ..auth import get_current_user
from ..db import get_db
from ..models import Action, User
from ..services import adjustments, plan_receipts as receipts
from .plan_writes import lock_account

router = RouteGroup(prefix="/api/today/adjust", tags=["time-adjustments"])


class Dependency(BaseModel):
    id: int = Field(gt=0, strict=True)
    after: int = Field(gt=0, strict=True)


class Limits(BaseModel):
    model_config = ConfigDict(extra="forbid")
    date: dt.date
    remaining: int = Field(ge=0, le=1440, strict=True)
    override_today: bool = Field(default=False, strict=True)
    tomorrow_limit: int | None = Field(default=None, ge=0, le=1440, strict=True)
    locked: list[int] = Field(default_factory=list, max_length=500)
    preferred: list[int] = Field(default_factory=list, max_length=500)
    dependencies: list[Dependency] = Field(default_factory=list, max_length=500)


class Confirm(BaseModel):
    ticket: str = Field(max_length=131072)


@router.post("/preview")
async def preview(body: Limits, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    if body.date != dt.date.today():
        raise HTTPException(409, "日期已切换，请刷新今日页。")
    options = body.model_dump(exclude={"date"})
    result, _, revision = await adjustments.preview(db, user.id, body.date, options, show_history=True)
    for split in result["splits"]:
        key, token = receipts.ticket(user, kind="split", day=body.date.isoformat(), options=options,
                                     revision=revision, origin="rules", aid=split["id"])
        split.update(ticket=token, batch_key=key)
    if result["can_confirm"]:
        key, token = receipts.ticket(user, kind="adjust", day=body.date.isoformat(), options=options,
                                     revision=revision, origin="rules")
        result.update(ticket=token, batch_key=key)
    return result


@router.post("/confirm")
async def confirm(body: Confirm, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    claims = receipts.unpack(body.ticket, user)
    if claims.get("kind") not in ("adjust", "split"):
        raise HTTPException(422, "请选择时间调整预览。")
    await lock_account(db, user.id)
    prior = await receipts.lookup(db, user.id, claims["key"])
    if prior:
        return receipts.describe(prior, replay=True)
    day = dt.date.today()
    if claims["day"] != day.isoformat():
        raise HTTPException(409, "已跨日，请重新计算。")
    result, moving, revision = await adjustments.preview(db, user.id, day, claims["options"])
    if revision != claims["revision"]:
        raise HTTPException(409, "待办、时间预算或截止日已经变化，请重新计算。")
    if claims["kind"] == "split":
        split = next((item for item in result["splits"] if item["id"] == claims["aid"]), None)
        if not split:
            raise HTTPException(409, "无法保留明天的时间，请重新计算。")
        action = await db.get(Action, split["id"])
        if not action or action.user_id != user.id:
            raise HTTPException(404, "未找到这条待办。")
        before = {"position": 0, "title": action.title, "minutes": action.minutes, "date": result["day"]}
        claims["items"] = [before]
        action.minutes, action.reserve_minutes = split["first"], split["later"]
        action.reserve_date = day + dt.timedelta(days=1)
        action.auto_planned_on = None
        selected = [{**before, "minutes": action.minutes, "reserve_date": result["tomorrow"],
                     "reserve_minutes": action.reserve_minutes}]
        title = f"{day} · 今天先做 {action.minutes} 分钟，明天预留 {action.reserve_minutes} 分钟"
        return await receipts.commit_batch(db, user.id, claims, title, selected, [action], [False])
    if not result["can_confirm"]:
        raise HTTPException(409, "待办、时间预算或截止日已经变化，请重新计算。")
    claims["items"] = [{"position": item["position"], "title": item["title"], "minutes": item["minutes"],
                        "date": result["day"], "reason": item["reason"]} for item in result["items"]]
    selected = [{**row, "date": result["tomorrow"]} for row, item in zip(claims["items"], result["items"])
                if item["move"]]
    for action in moving:
        action.date = day + dt.timedelta(days=1)
        action.postpone_count += 1
        action.auto_planned_on = None
    title = f"{day.isoformat()} · 今天保留 {result['today_after']} 分钟，顺延 {result['shifted']} 分钟"
    return await receipts.commit_batch(db, user.id, claims, title, selected, moving, [False] * len(moving))
