"""An editable daily proposal, sealed for this account, day, capacity and set of tasks."""
from __future__ import annotations

import datetime as dt
import hashlib
import json

from fastapi import Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from ..route_group import RouteGroup
from ..auth import get_current_user
from ..db import get_db
from ..models import Action, ActionStatus, User
from ..services import plan_receipts as receipts, planning
from . import plan_writes

router = RouteGroup(prefix="/api/today/plan-preview", tags=["daily-plan"])


class Draft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ticket: str = Field(max_length=65536)


class Choice(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    position: int = Field(ge=0, lt=5, strict=True)
    title: str = Field(min_length=1, max_length=256)
    minutes: int = Field(ge=1, le=240, strict=True)


class Confirm(Draft):
    items: list[Choice] = Field(min_length=1, max_length=5)


def revision(selection):
    # Include candidate order, eligibility, source versions, calibration and available minutes.
    return hashlib.sha256(json.dumps(selection, sort_keys=True).encode()).hexdigest()


def proposal(user, day, selection, suggestions=None):
    items = []
    for position, slot in enumerate(selection["candidates"]):
        title, minutes, source = planning.proposed_action(slot, selection["budget"], suggestions or {})
        items.append({"position": position, "title": title, "minutes": minutes, "source": source})
    ai = sum(item["source"] == "ai" for item in items)
    origin = ("ai" if ai == len(items) else "mixed") if ai else ("rules" if suggestions is None else "fallback")
    key, token = receipts.ticket(user, kind="schedule", day=day.isoformat(), items=items,
                                 revision=revision(selection), origin=origin)
    return {**selection, "items": items, "ticket": token, "batch_key": key, "day": day, "origin": origin}


def unpack(body, user):
    claims = receipts.unpack(body.ticket, user)
    if claims.get("kind") != "schedule":
        raise HTTPException(422, "请使用添加未排任务的预览。")
    return claims


async def recheck(db, user, claims):
    day = dt.date.today()
    selection = await planning.preview(db, user.id, day)
    if day.isoformat() != claims["day"] or revision(selection) != claims["revision"]:
        raise HTTPException(409, "日期、任务或可用时间已变化，本次没有新增待办。请重新预览。")
    return day, selection


@router.get("")
async def preview(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    day = dt.date.today()
    return proposal(user, day, await planning.preview(db, user.id, day))


@router.post("/suggest")
async def suggest(body: Draft, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    claims = unpack(body, user)
    _, selection = await recheck(db, user, claims)
    suggestions = await planning.suggestions_for(db, selection["candidates"])
    db.expire_all()
    await db.refresh(user)
    day, selection = await recheck(db, user, claims)
    return proposal(user, day, selection, suggestions)


@router.post("/confirm")
async def confirm(body: Confirm, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    claims = unpack(body, user)
    await plan_writes.lock_account(db, user.id)
    prior = await receipts.lookup(db, user.id, claims["key"])
    if prior:
        return receipts.describe(prior, replay=True)
    day, selection = await recheck(db, user, claims)
    slots = selection["candidates"]
    positions = {item.position for item in body.items}
    if len(positions) != len(body.items) or max(positions) >= len(slots):
        raise HTTPException(422, "只能选择预览中不同的任务。")
    remaining = selection["budget"]["remaining"]
    if remaining is not None and sum(item.minutes for item in body.items) > remaining:
        raise HTTPException(422, "选择的时长超出剩余预算，请缩短或减少项目。")
    items = sorted(body.items, key=lambda item: item.position)
    rows = [Action(user_id=user.id, task_id=slots[item.position]["task_id"], title=item.title, minutes=item.minutes,
                   date=day, status=ActionStatus.open, session_only=True) for item in items]
    # A manual selection supersedes today's scheduled pass, even after undo.
    if await planning.authorized_goal_ids(db, user.id, effective_on=day):
        await planning.claim_day(db, user.id, day, 0)
    return await receipts.commit_batch(db, user.id, claims, f"{day} 添加未排任务",
                                       [item.model_dump() for item in items], rows, [False] * len(items))
