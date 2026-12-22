"""Auth helpers: JWT tokens + API tokens + current-user dependency."""
from __future__ import annotations

import datetime as dt
import hashlib
import secrets

import jwt
from fastapi import Cookie, Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .config import settings
from .db import get_db
from .models import User

_bearer = HTTPBearer(auto_error=False)

# 设置页生成的集成令牌前缀：MCP 鉴权按前缀区分 API 令牌与登录 JWT
API_TOKEN_PREFIX = "lfp_"


def generate_api_token() -> str:
    """生成一条 API 集成令牌明文；服务端只存哈希，明文仅创建时展示一次。"""
    return API_TOKEN_PREFIX + secrets.token_urlsafe(32)


def hash_api_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create_token(user_id: int) -> str:
    payload = {
        "sub": str(user_id),
        "exp": dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=settings.jwt_expire_hours),
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm="HS256")


def _session_error(detail: str) -> HTTPException:
    # 区分登录凭证失效和业务操作的 PIN 校验失败。
    return HTTPException(status.HTTP_401_UNAUTHORIZED, detail, headers={"WWW-Authenticate": "Bearer"})


def decode_token(token: str) -> int:
    try:
        payload = jwt.decode(token, settings.jwt_secret, algorithms=["HS256"])
        return int(payload["sub"])
    except Exception as exc:
        raise _session_error("Invalid or expired token") from exc


async def get_current_user(
    creds: HTTPAuthorizationCredentials | None = Depends(_bearer),
    db: AsyncSession = Depends(get_db),
) -> User:
    if creds is None:
        raise _session_error("Not authenticated")
    user_id = decode_token(creds.credentials)
    user = (await db.execute(select(User).where(User.id == user_id))).scalar_one_or_none()
    if user is None:
        raise _session_error("User not found")
    db.info["llm_user"] = (user.id, user.created_at.isoformat())
    return user


async def get_current_user_or_cookie(
    creds: HTTPAuthorizationCredentials | None = Depends(_bearer),
    lifeos_token: str | None = Cookie(default=None),
    db: AsyncSession = Depends(get_db),
) -> User:
    """Bearer 头优先,其次 lifeos_token Cookie——供 <img> 等无法携带
    Authorization 头的资源加载使用(前端登录时同步写该 Cookie)。"""
    token = creds.credentials if creds is not None else lifeos_token
    if not token:
        raise _session_error("Not authenticated")
    user_id = decode_token(token)
    user = (await db.execute(select(User).where(User.id == user_id))).scalar_one_or_none()
    if user is None:
        raise _session_error("User not found")
    return user


async def get_admin_user(user: User = Depends(get_current_user)) -> User:
    if not user.is_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Admin required")
    return user
