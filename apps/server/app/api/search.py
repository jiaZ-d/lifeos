"""One authenticated request for the command palette. No writes or retained results."""
import datetime as dt
import logging
from typing import Literal

from fastapi import Depends
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import func, select, tuple_
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from ..route_group import RouteGroup
from ..auth import get_current_user
from ..db import get_db
from ..models import Action, ActionStatus, Goal, User
from .entries import SearchIn, public_hits
from .knowledge import note_lookup
from .tasks import action_search_order, action_search_rank, action_text_match

router = RouteGroup(prefix="/api/search", tags=["search"])
PREVIEW = {"todos": 8, "goals": 5, "notes": 5, "entries": 5}
PAGE_SIZE = 12


class Position(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int = Field(ge=1, le=2**63 - 1, strict=True)
    stamp: dt.datetime | None = None
    first: bool | None = Field(default=None, strict=True)
    days: int | None = Field(default=None, ge=0, le=3652059, strict=True)


class QuickSearch(BaseModel):
    q: str = Field(default="", max_length=256)
    # Omitted by older clients, which expect all matching goals.
    scope: Literal["all", "todos", "goals", "notes", "entries"] | None = None
    after: Position | None = None

    @model_validator(mode="after")
    def check_position(self):
        if self.after is None:
            return self
        term = self.q.strip()
        expected = {
            "todos": {"id", "first", "days"} if term else {"id"},
            "goals": {"id", "stamp"},
            "notes": {"id", "stamp", "first"} if term else {"id", "stamp"},
            "entries": {"id"},
        }
        if set(self.after.model_dump(exclude_none=True)) != expected.get(self.scope):
            raise ValueError("请使用当前分类的翻页位置")
        return self


def _actions(uid, term, today, after):
    query = select(Action.id, Action.title, Action.date, Action.status).where(Action.user_id == uid)
    if not term:
        query = query.where(Action.date == today, Action.status.in_([ActionStatus.open, ActionStatus.done]))
        if after:
            query = query.where(Action.id > after.id)
        return query.order_by(Action.id)
    query = query.where(action_text_match(term))
    if after:
        opened, distance = action_search_rank(today)
        query = query.where(tuple_(opened, -distance, Action.id) < (after.first, -after.days, after.id))
    return query.order_by(*action_search_order(today))


def _goals(uid, term, after, include_position):
    query = select(Goal.id, Goal.title).where(Goal.user_id == uid)
    if include_position:
        query = query.add_columns(Goal.created_at)
    if term:
        column = func.lifeos_lower(Goal.title) if term.upper() != term.lower() else Goal.title
        query = query.where(func.instr(column, term.lower()) > 0)
    if after:
        query = query.where(tuple_(Goal.created_at, Goal.id) < (after.stamp, after.id))
    return query.order_by(Goal.created_at.desc(), Goal.id.desc())


def _position(key, row, term, today):
    position = {"id": row["id"]}
    if key == "goals":
        position["stamp"] = row["created_at"]
    elif key == "notes":
        position["stamp"] = row["updated_at"]
        if term:
            position["first"] = row["title_hit"]
    elif key == "todos" and term:
        position.update(first=row["status"] == ActionStatus.open, days=abs((row["date"] - today).days))
    return position


@router.post("/quick")
async def quick_search(body: QuickSearch, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)) -> dict:
    uid, term, today = user.id, body.q.strip(), dt.date.today()
    scope, after = body.scope, body.after
    preview = scope in (None, "all")
    result = {"today": today, "todos": [], "goals": [], "notes": [], "entries": [], "failed": False}
    if scope:
        result.update(more=[], next=None, unavailable=[])

    async def rows(query):
        return [dict(row) for row in (await db.execute(query)).mappings()]

    async def lookup(key, query, limit):
        try:
            items = await query
        except SQLAlchemyError:
            # Only log the section name. Search terms must not enter the log.
            logging.getLogger(__name__).warning("Quick search section unavailable: %s", key)
            await db.rollback()
            result["failed"] = True
            if scope:
                result["unavailable"].append(key)
            return
        if limit and len(items) > limit:
            items.pop()
            if scope:
                result["more"].append(key)
                if not preview:
                    result["next"] = _position(key, items[-1], term, today)
        if not preview and key in ("notes", "goals"):
            for item in items:
                for field in ("title_hit", "updated_at", "created_at"):
                    item.pop(field, None)
        result[key] = items

    if preview or scope == "todos":
        size = PREVIEW["todos"] if preview else PAGE_SIZE
        await lookup("todos", rows(_actions(uid, term, today, after).limit(size + 1)), size)
    if preview or scope == "goals":
        size = (PREVIEW["goals"] if preview else PAGE_SIZE) if scope else None
        goals = _goals(uid, term, after, not preview)
        await lookup("goals", rows(goals.limit(size + 1) if size else goals), size)
    if len(term) <= 120 and (preview or scope == "notes"):
        cursor = None
        if after:
            cursor = (after.first, after.stamp, after.id) if term else (after.stamp, after.id)
        size = PREVIEW["notes"] if preview else PAGE_SIZE
        notes = note_lookup(uid, term, size + 1, compact=True, cursor=cursor, include_position=not preview)
        await lookup("notes", rows(notes), size)
    if (preview or scope == "entries") and (1 if scope else 2) <= len(term) <= 120:
        size = PREVIEW["entries"] if preview else PAGE_SIZE
        hits = SearchIn(q=term, limit=size, compact=True, after_id=after.id if after else None)
        await lookup("entries", public_hits(db, uid, term, hits), size)
    return result
