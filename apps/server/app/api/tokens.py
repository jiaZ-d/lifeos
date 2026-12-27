"""API 集成令牌（MCP 等）管理与 MCP 审计日志查询。"""
from typing import Literal

from fastapi import Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..route_group import RouteGroup
from ..auth import generate_api_token, get_current_user, hash_api_token
from ..db import get_db
from ..models import ApiToken, McpAuditLog, User

router = RouteGroup(prefix="/api/tokens", tags=["tokens"])


class TokenIn(BaseModel):
    name: str = Field(min_length=1, max_length=64)


@router.get("")
async def list_tokens(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    rows = (await db.execute(
        select(ApiToken).where(ApiToken.user_id == user.id).order_by(ApiToken.id.desc())
    )).scalars().all()
    return [{
        "id": row.id,
        "name": row.name,
        "prefix": row.token_prefix,
        "created_at": row.created_at.isoformat(),
        "last_used_at": row.last_used_at.isoformat() if row.last_used_at else None,
        "revoked": row.revoked_at is not None,
    } for row in rows]


@router.post("")
async def create_token(
    body: TokenIn, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    plain = generate_api_token()
    row = ApiToken(
        user_id=user.id,
        name=body.name.strip(),
        token_hash=hash_api_token(plain),
        token_prefix=plain[:12],
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    # 明文只在这里返回一次，服务端此后只存哈希
    return {
        "id": row.id,
        "name": row.name,
        "token": plain,
        "prefix": row.token_prefix,
        "created_at": row.created_at.isoformat(),
    }


@router.delete("/{token_id}")
async def revoke_token(token_id: int, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    """未吊销的令牌：吊销（立即失效，记录保留）；已吊销的令牌：从列表删除记录。"""
    import datetime as dt

    row = await db.get(ApiToken, token_id)
    if row is None or row.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "令牌不存在")
    if row.revoked_at is not None:
        await db.delete(row)
        await db.commit()
        return {"ok": True, "deleted": True}
    row.revoked_at = dt.datetime.now().astimezone()
    await db.commit()
    return {"ok": True, "deleted": False}


@router.get("/audit")
async def audit_logs(
    status: Literal["ok", "denied", "error"] | None = None,
    before_id: int | None = None,
    limit: int = 50,
    user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    """本账户的 MCP 调用审计：按时间倒序，before_id 是游标（取比它更早的记录），status 按结果筛选。
    管理员额外可见未携带有效凭证的调用尝试（user_id 为空）；账户之间的正常调用互相不可见。"""
    capped = max(1, min(limit, 200))
    condition = McpAuditLog.user_id == user.id
    if user.is_admin:
        condition = or_(condition, McpAuditLog.user_id.is_(None))
    query = select(McpAuditLog).where(condition)
    if status:
        query = query.where(McpAuditLog.status == status)
    if before_id:
        query = query.where(McpAuditLog.id < before_id)
    rows = (await db.execute(query.order_by(McpAuditLog.id.desc()).limit(capped))).scalars().all()
    return [{
        "id": row.id,
        "tool": row.tool,
        "status": row.status,
        "credential": row.credential,
        "args_summary": row.args_summary,
        "client_ip": row.client_ip,
        "created_at": row.created_at.isoformat(),
        "user_id": row.user_id,
    } for row in rows]
