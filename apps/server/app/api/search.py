"""One authenticated request for the command palette. No writes or retained results."""
import datetime as dt
import logging

from fastapi import Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from ..route_group import RouteGroup
from ..auth import get_current_user
from ..db import get_db
from ..models import Action, ActionStatus, Goal, User
from .entries import SearchIn, public_hits
from .knowledge import note_lookup
from .tasks import action_search_order, action_text_match

router = RouteGroup(prefix="/api/search", tags=["search"])


class QuickSearch(BaseModel):
    q: str = Field(default="", max_length=256)


@router.post("/quick")
async def quick_search(body: QuickSearch, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)) -> dict:
    uid, term, today = user.id, body.q.strip(), dt.date.today()
    result = {"today": today, "todos": [], "goals": [], "notes": [], "entries": [], "failed": False}

    actions = select(Action.id, Action.title, Action.date, Action.status).where(Action.user_id == uid)
    if term:
        actions = actions.where(action_text_match(term))
        actions = actions.order_by(*action_search_order(today))
    else:
        actions = actions.where(Action.date == today, Action.status.in_([ActionStatus.open, ActionStatus.done]))
        actions = actions.order_by(Action.id)

    async def lookup(key, query):
        try:
            result[key] = await query
        except SQLAlchemyError:
            # Keep navigation and the other sections usable. Never log the search text.
            logging.getLogger(__name__).warning("Quick search section unavailable: %s", key)
            await db.rollback()
            result["failed"] = True

    async def rows(query):
        return [dict(row) for row in (await db.execute(query)).mappings()]

    await lookup("todos", rows(actions.limit(8)))
    await lookup("goals", rows(select(Goal.id, Goal.title).where(Goal.user_id == uid).order_by(Goal.created_at.desc())))
    if term:
        folded = term.lower()
        result["goals"] = [g for g in result["goals"] if folded in g["title"].lower()]
    if len(term) <= 120:
        await lookup("notes", rows(note_lookup(uid, term, 5, compact=True)))
        if len(term) >= 2:
            hits = SearchIn(q=term, limit=5, compact=True)
            await lookup("entries", public_hits(db, uid, term, hits))
            result["entries"] = result["entries"][:5]
    return result
