"""Keep unfinished work, corrections and waiting decisions explicit and account-scoped."""
import datetime as dt
import hashlib

from fastapi import Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..route_group import RouteGroup
from ..auth import get_current_user
from ..db import get_db
from ..models import Action, ActionStatus, User, WorkSession, version_timestamp
from ..services import effort, planning, timers
from ..services.plan_receipts import version
from .plan_writes import lock_account

router = RouteGroup(prefix="/api/actions", tags=["continuity"])


class Change(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    version: str = Field(min_length=1, max_length=48)


class Pause(Change):
    check_on: dt.date | None = None
    reason: str | None = Field(default=None, max_length=256)


class Resume(Change):
    date: dt.date


class Remaining(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    timer_version: str = Field(pattern=r"^[a-f0-9]{32}$")
    minutes: int = Field(strict=True, ge=1, le=1440)
    remaining: int | None = Field(default=None, strict=True, ge=0, le=240)
    note: str | None = Field(default=None, max_length=256)
    resume_on: dt.date | None = None
    day: dt.date | None = None
    action_version: str | None = Field(default=None, min_length=1, max_length=48)


class ContinueReserved(Change):
    minutes: int | None = Field(default=None, ge=1, le=1440, strict=True)
    note: str | None = Field(default=None, max_length=256)


class EditSession(Change):
    minutes: int | None = Field(strict=True, ge=1, le=1440)
    day: dt.date | None = None
    note: str | None = Field(default=None, max_length=256)


async def owned(db, uid, aid, expected=None):
    item = await db.scalar(select(Action).where(Action.id == aid, Action.user_id == uid))
    if not item:
        raise HTTPException(404, "待办不存在。")
    if expected is not None and version(item) != expected:
        raise HTTPException(409, "待办已有变化，请先刷新。")
    return item


def future(date):
    if date and date < dt.date.today():
        raise HTTPException(422, "请选择今天或之后的日期。")


def recorded(day):
    if day and day > dt.date.today():
        raise HTTPException(422, "不能把用时记到未来。")


@router.get("/{aid}/sessions")
async def history(aid: int, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    item = await owned(db, user.id, aid)
    rows = (await db.execute(select(WorkSession.id, WorkSession.day, WorkSession.minutes, WorkSession.note)
                             .where(WorkSession.user_id == user.id, WorkSession.action_id == aid)
                             .order_by(WorkSession.day, WorkSession.id))).mappings().all()
    return {"version": version(item), "title": item.title, "items": rows, "total": item.recorded_minutes}


@router.post("/{aid}/sessions")
async def save_progress(aid: int, body: Remaining, user: User = Depends(get_current_user),
                        db: AsyncSession = Depends(get_db)):
    await lock_account(db, user.id)
    item = await owned(db, user.id, aid)
    # Changes to the intended resume date or estimate also change this submission.
    payload_key = hashlib.sha256(body.model_dump_json().encode()).hexdigest()
    prior = await db.scalar(select(WorkSession).where(WorkSession.user_id == user.id,
                                                     WorkSession.request_id == body.timer_version))
    if prior is not None:
        if prior.action_id != aid or prior.payload_key != payload_key:
            raise HTTPException(409, "这段用时已经保存，请从用时明细核对。")
        return {"ok": True, "replayed": True}
    timer = await timers.current(db, user.id)
    timers.check(timer, body.timer_version)
    if timer.action_id != aid or timer.started_ms is not None or item.status != ActionStatus.open:
        raise HTTPException(409, "请先暂停这条待办的计时。")
    if body.action_version and body.action_version != version(item):
        raise HTTPException(409, "待办已变化，请刷新后重新核对。计时仍为暂停。")
    future(body.resume_on)
    recorded(body.day)
    if item.reserve_date and (not body.resume_on or body.remaining is None):
        raise HTTPException(409, "请确认继续日期与剩余时间。")
    if body.resume_on and body.resume_on != item.date:
        limit, days = await planning.day_loads(db, user.id, body.resume_on, body.resume_on, exclude=aid)
        if limit is not None:
            used = days[body.resume_on]
            remaining = item.minutes if body.remaining is None else body.remaining
            if remaining > max(0, limit - used):
                raise HTTPException(409, f"所选日期仅余 {max(0, limit - used)} 分钟，请调整日期或预计用时。计时仍暂停。")
    db.add(WorkSession(user_id=user.id, action_id=aid, day=body.day or dt.date.today(),
                       minutes=body.minutes, note=body.note or None, request_id=body.timer_version,
                       payload_key=payload_key))
    if body.remaining is not None:
        item.minutes = body.remaining
    if body.resume_on:
        item.date = body.resume_on
    item.clear_reservation()
    item.auto_planned_on = None
    item.updated_at = version_timestamp(item.updated_at)
    await db.delete(timer)
    await db.commit()
    return {"ok": True, "replayed": False}


@router.post("/{aid}/continue-reserved")
async def carry(aid: int, body: ContinueReserved, user: User = Depends(get_current_user),
                db: AsyncSession = Depends(get_db)):
    await lock_account(db, user.id)
    item = await owned(db, user.id, aid, body.version)
    timer = await timers.current(db, user.id)
    if timer and timer.action_id == aid:
        raise HTTPException(409, "请在计时栏核对这次用时。")
    if (item.status != ActionStatus.open or not item.reserve_date or not item.reserve_minutes
            or item.date != dt.date.today() or item.reserve_date <= item.date):
        raise HTTPException(409, "预留安排已变化，请刷新。")
    if body.minutes:
        db.add(WorkSession(user_id=user.id, action_id=aid, day=item.date, minutes=body.minutes,
                           note=body.note or None))
    elif body.note:
        raise HTTPException(422, "要记录续做提示，请同时填写实际用时。")
    item.date, item.minutes = item.reserve_date, item.reserve_minutes
    item.clear_reservation()
    await db.commit()
    return {"ok": True, "date": item.date}


@router.put("/{aid}/sessions/{session_id}")
async def correct(aid: int, session_id: int, body: EditSession, user: User = Depends(get_current_user),
                  db: AsyncSession = Depends(get_db)):
    await lock_account(db, user.id)
    action = await owned(db, user.id, aid, body.version)
    session = await db.scalar(select(WorkSession).where(WorkSession.user_id == user.id,
                             WorkSession.action_id == aid, WorkSession.id == session_id))
    if not session:
        raise HTTPException(404, "未找到这段用时。")
    if body.minutes is None:
        await db.delete(session)
    else:
        recorded(body.day)
        session.payload_key = None  # An edited segment no longer matches its original confirmation.
        session.minutes = body.minutes
        if body.day:
            session.day = body.day
        if "note" in body.model_fields_set:
            session.note = body.note or None
    await effort.sync_total(db, action)
    await db.commit()
    return {"ok": True}


@router.post("/{aid}/wait")
async def wait_for_input(aid: int, body: Pause, user: User = Depends(get_current_user),
                         db: AsyncSession = Depends(get_db)):
    await lock_account(db, user.id)
    action = await owned(db, user.id, aid, body.version)
    timer = await timers.current(db, user.id)
    if timer and timer.action_id == aid:
        raise HTTPException(409, "请先保存或放弃这段计时。")
    if action.status not in (ActionStatus.open, ActionStatus.debt, ActionStatus.waiting):
        raise HTTPException(409, "请选择尚未完成的待办。")
    future(body.check_on)
    action.clear_reservation(merge=True)
    action.wait_reason, action.check_on = body.reason or None, body.check_on
    action.status = ActionStatus.waiting
    action.auto_planned_on = None
    await db.commit()
    return {"ok": True}


@router.post("/{aid}/resume")
async def resume(aid: int, body: Resume, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    await lock_account(db, user.id)
    action = await owned(db, user.id, aid, body.version)
    if action.status not in (ActionStatus.waiting, ActionStatus.debt):
        raise HTTPException(409, "这条待办已重新安排或已结束。")
    future(body.date)
    action.wait_reason, action.check_on = None, None
    action.date, action.status = body.date, ActionStatus.open
    action.auto_planned_on = None
    action.rollover_count = 0
    await db.commit()
    return {"ok": True, "date": action.date}
