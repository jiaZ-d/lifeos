"""Only explicit, account-matching browser captures may become business records."""
import datetime as dt
from typing import Literal

from fastapi import Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..route_group import RouteGroup
from ..auth import get_current_user
from ..db import get_db
from ..models import Action, CaptureReceipt, Entry, EntryCategory, Goal, KnowledgeFolder, KnowledgeNote, User
from ..services import entry_index
from .plan_writes import lock_account

router = RouteGroup(prefix="/api/inbox", tags=["inbox"])


class FileCapture(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    owner: int = Field(strict=True, gt=0)
    account_created_at: str = Field(max_length=48)
    request_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    text: str = Field(min_length=1, max_length=256)
    kind: Literal["action", "entry", "note"]
    goal_id: int | None = Field(default=None, gt=0, strict=True)
    folder_id: int | None = Field(default=None, gt=0, strict=True)
    category: EntryCategory = EntryCategory.routine
    date: dt.date | None = None
    minutes: int = Field(default=15, ge=0, le=240, strict=True)


def result(row, replayed):
    return {"kind": row.kind, "id": row.entry_id or row.action_id or row.note_id,
            "request_id": row.request_id, "replayed": replayed}


@router.post("/confirm")
async def confirm(body: FileCapture, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    if (body.owner, body.account_created_at) != (user.id, user.created_at.isoformat()):
        raise HTTPException(409, "账户已切换，请回到暂存时的账户处理。")
    await lock_account(db, user.id)
    receipt = await db.scalar(select(CaptureReceipt).where(
        CaptureReceipt.user_id == user.id, CaptureReceipt.request_id == body.request_id))
    if receipt:
        if receipt.kind == "todo":
            raise HTTPException(409, "此提交编号已用于待办，请核对原始内容。")
        return result(receipt, True)
    if body.goal_id and not await db.scalar(select(Goal.id).where(
            Goal.user_id == user.id, Goal.id == body.goal_id)):
        raise HTTPException(404, "关联目标不可用，请重新选择。")
    common = {"user_id": user.id, "goal_id": body.goal_id}
    if body.kind == "entry":
        row = Entry(**common, content=body.text, categories=[body.category.value],
                    primary_category=body.category, ai_allowed=False, is_private=False, attachments=[])
    elif body.kind == "note":
        if not await db.scalar(select(KnowledgeFolder.id).where(
                KnowledgeFolder.user_id == user.id, KnowledgeFolder.id == body.folder_id)):
            raise HTTPException(404, "请选择本账户的笔记文件夹。")
        row = KnowledgeNote(**common, folder_id=body.folder_id, title=body.text[:80], content_md=body.text)
    else:
        if not body.date or body.date < dt.date.today():
            raise HTTPException(409, "请为待办选择今天或未来的日期。")
        row = Action(**common, title=body.text, date=body.date, minutes=body.minutes)
    db.add(row)
    await db.flush()
    if body.kind == "entry":
        await entry_index.upsert(db, row.id, row)
    receipt = CaptureReceipt(user_id=user.id, kind=body.kind, request_id=body.request_id,
                             **{body.kind + "_id": row.id})
    db.add(receipt)
    await db.commit()
    return result(receipt, False)
