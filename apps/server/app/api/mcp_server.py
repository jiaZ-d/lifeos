"""LifeOS 的 MCP（Model Context Protocol）服务端。

通过 Streamable-HTTP 暴露一组只读为主、少量写入的工具。鉴权接受两类凭证：
登录 JWT 或设置页生成的 API 集成令牌（Authorization: Bearer <token>）。
每次 tools/call 都写入审计日志（未授权尝试也记录，user_id 为空）。
协议层是精简实现：支持 initialize / notifications/initialized / tools/list /
tools/call / ping，无会话状态，JSON 响应——满足 Streamable HTTP 规范中
"服务器可返回 application/json"的分支。
"""
from __future__ import annotations

import datetime as dt
import json
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy import func, select, update

from ..route_group import RouteGroup
from ..auth import API_TOKEN_PREFIX, decode_token, hash_api_token
from ..models import Action, ActionStatus, ApiToken, McpAuditLog, User

router = RouteGroup()

PROTOCOL_VERSION = "2025-06-18"

UNAUTH_MESSAGE = "未授权：请在 MCP 客户端配置 LifeOS 的登录令牌（Bearer token）"


class ToolError(Exception):
    """工具执行失败：文本直接返回给客户端（isError=true）。"""


def _tool_defs() -> list[dict[str, Any]]:
    return [
        {
            "name": "list_today_todos",
            "description": "列出指定日期（默认今天）的待办与欠账汇总。",
            "inputSchema": {
                "type": "object",
                "properties": {"date": {"type": "string", "description": "YYYY-MM-DD，缺省为今天"}},
            },
        },
        {
            "name": "add_todo",
            "description": "添加一条待办，完成后可按 recurrence 循环生成下一次。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "minutes": {"type": "integer", "description": "预计用时分钟，0 为不限时"},
                    "date": {"type": "string", "description": "YYYY-MM-DD，缺省为今天"},
                    "recurrence": {"type": "string", "enum": ["daily", "weekly", "monthly"]},
                },
                "required": ["title"],
            },
        },
        {
            "name": "complete_todo",
            "description": "完成一条待办（循环待办会自动生成下一次）。",
            "inputSchema": {
                "type": "object",
                "properties": {"action_id": {"type": "integer"}},
                "required": ["action_id"],
            },
        },
        {
            "name": "list_goals",
            "description": "列出全部目标及其进度。",
            "inputSchema": {"type": "object", "properties": {}},
        },
        {
            "name": "add_record",
            "description": "写一条公开生活记录（category：work/routine/diet/study/exercise/social）。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "category": {"type": "string", "enum": ["work", "routine", "diet", "study", "exercise", "social"]},
                    "title": {"type": "string"},
                    "content": {"type": "string"},
                },
                "required": ["category"],
            },
        },
        {
            "name": "search_records",
            "description": "全文搜索公开记录（中文建议至少三个字）。",
            "inputSchema": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
            },
        },
        {
            "name": "recent_notes",
            "description": "列出最近更新的知识库笔记。",
            "inputSchema": {
                "type": "object",
                "properties": {"limit": {"type": "integer", "description": "1-20，默认 5"}},
            },
        },
    ]


async def _user_from_auth(request: Request, db) -> tuple[User | None, ApiToken | None]:
    """解析 Bearer 凭证：lfp_ 开头视为 API 集成令牌（查哈希、须未吊销），
    其余按登录 JWT 处理。返回 (用户, 令牌记录)；令牌记录用于回写 last_used_at。"""
    header = request.headers.get("authorization", "")
    if not header.lower().startswith("bearer "):
        return None, None
    raw = header[7:].strip()
    if raw.startswith(API_TOKEN_PREFIX):
        row = (await db.execute(
            select(ApiToken).where(
                ApiToken.token_hash == hash_api_token(raw), ApiToken.revoked_at.is_(None)
            )
        )).scalar()
        if row is None:
            return None, None
        return await db.get(User, row.user_id), row
    try:
        user_id = decode_token(raw)
    except Exception:
        return None, None
    return await db.get(User, user_id), None


def _credential_label(request: Request, user: User | None, token_row: ApiToken | None) -> str:
    """审计用：这次调用出示的是哪种凭证。通过时记集成令牌的名称或「登录令牌」；
    未授权时记失败类别，方便在审计里区分「没带凭证」和「带了一个失效的令牌」。"""
    if user is not None:
        return token_row.name if token_row is not None else "登录令牌"
    header = request.headers.get("authorization", "")
    raw = header[7:].strip() if header.lower().startswith("bearer ") else ""
    if not raw:
        return "未提供凭证"
    if raw.startswith(API_TOKEN_PREFIX):
        return "无效或已吊销的集成令牌"
    return "无效或过期的登录令牌"


def _audit_summary(name: str, args: dict[str, Any]) -> str:
    try:
        text = json.dumps(args, ensure_ascii=False)
    except Exception:
        text = str(args)
    return text[:400]


async def _write_audit(
    user_id: int | None, tool: str, status: str, summary: str, request: Request, credential: str
) -> None:
    """每次 tools/call 落一条审计；失败只打日志，不影响调用本身。"""
    import logging

    from .. import db as appdb

    ip = request.client.host if request.client else "unknown"
    try:
        async with appdb.SessionLocal() as db:
            db.add(McpAuditLog(
                user_id=user_id, tool=tool[:64], status=status,
                args_summary=summary, client_ip=ip[:64], credential=credential[:64],
            ))
            await db.commit()
    except Exception as exc:  # noqa: BLE001 — 审计失败不阻断业务
        logging.getLogger("lifeos.mcp").warning("审计写入失败: %s", exc)


async def _run_tool(name: str, args: dict[str, Any], user: User) -> Any:
    # 延迟引用 appdb：测试夹具会重绑 SessionLocal，模块级导入会绑死旧引擎
    from .. import db as appdb
    from . import entries as entries_router
    from . import knowledge as knowledge_router
    from . import tasks as tasks_router

    async with appdb.SessionLocal() as db:
        if name == "list_today_todos":
            day = args.get("date") or dt.date.today()
            actions = (await db.execute(
                select(Action).where(
                    Action.user_id == user.id, Action.date == day,
                    Action.status.in_([ActionStatus.open, ActionStatus.done]),
                ).order_by(Action.id)
            )).scalars().all()
            debts = (await db.execute(
                select(func.count()).select_from(Action).where(
                    Action.user_id == user.id, Action.status == ActionStatus.debt)
            )).scalar()
            return {
                "date": str(day),
                "todos": [{
                    "id": a.id, "title": a.title, "minutes": a.minutes, "date": str(a.date),
                    "status": a.status.value, "recurrence": a.recurrence,
                } for a in actions],
                "debts": debts,
            }

        if name == "add_todo":
            day = args.get("date") or dt.date.today()
            out = await tasks_router.create_action(
                tasks_router.ActionIn(
                    title=str(args["title"])[:256],
                    minutes=int(args.get("minutes") or 0),
                    date=day, recurrence=args.get("recurrence"),
                ), user=user, db=db,
            )
            return {"id": out.id, "title": out.title, "date": str(out.date), "recurrence": out.recurrence}

        if name == "complete_todo":
            out = await tasks_router.complete_action(int(args["action_id"]), user=user, db=db)
            return {"id": out.id, "title": out.title, "status": out.status}

        if name == "list_goals":
            return await tasks_router.list_goals(user=user, db=db)

        if name == "add_record":
            from ..schemas import EntryIn

            entry = await entries_router.create_entry(
                EntryIn(
                    categories=[args["category"]],
                    title=(args.get("title") or None),
                    content=(args.get("content") or None),
                ), user=user, db=db,
            )
            return {"id": entry.id, "title": entry.title}

        if name == "search_records":
            from .entries import SearchIn  # SearchIn 定义在路由模块里，不是 schemas

            result = await entries_router.search_entries(
                SearchIn(q=str(args["query"])[:120]), user=user, db=db,
            )
            return {"results": result["results"]}

        if name == "recent_notes":
            limit = max(1, min(int(args.get("limit") or 5), 20))
            return await knowledge_router.recent_notes(limit=limit, user=user, db=db)

        raise ToolError(f"未知工具：{name}")


def _rpc(message_id, result) -> JSONResponse:
    return JSONResponse({"jsonrpc": "2.0", "id": message_id, "result": result})


def _rpc_error(message_id, code: int, message: str) -> JSONResponse:
    return JSONResponse({"jsonrpc": "2.0", "id": message_id,
                         "error": {"code": code, "message": message}})


@router.post("/mcp")
async def mcp_endpoint(request: Request):
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"jsonrpc": "2.0", "id": None,
                             "error": {"code": -32700, "message": "invalid JSON"}}, status_code=400)
    if not isinstance(body, dict):
        # Process one envelope at a time. A batch must never run partially.
        return JSONResponse({"jsonrpc": "2.0", "id": None,
                             "error": {"code": -32600, "message": "expected one request object"}}, status_code=400)
    method = body.get("method", "")
    message_id = body.get("id")

    # 通知没有 id，不返回响应体
    if message_id is None:
        return Response(status_code=202)

    if method == "initialize":
        requested = (body.get("params") or {}).get("protocolVersion", PROTOCOL_VERSION)
        return _rpc(message_id, {
            "protocolVersion": requested or PROTOCOL_VERSION,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": request.app.title, "version": request.app.version},
        })
    if method == "ping":
        return _rpc(message_id, {})
    if method == "tools/list":
        return _rpc(message_id, {"tools": _tool_defs()})
    if method == "tools/call":
        params = body.get("params") or {}
        name = params.get("name", "")
        args = params.get("arguments") or {}
        summary = _audit_summary(name, args)
        from .. import db as appdb

        async with appdb.SessionLocal() as auth_db:
            user, token_row = await _user_from_auth(request, auth_db)
        credential = _credential_label(request, user, token_row)
        if user is None:
            await _write_audit(None, name, "denied", summary, request, credential)
            return _rpc(message_id, {"content": [{"type": "text", "text": UNAUTH_MESSAGE}], "isError": True})
        if token_row is not None:
            try:
                async with appdb.SessionLocal() as udb:
                    await udb.execute(
                        update(ApiToken).where(ApiToken.id == token_row.id)
                        .values(last_used_at=dt.datetime.now().astimezone())
                    )
                    await udb.commit()
            except Exception:  # noqa: BLE001 — 统计失败不影响调用
                pass
        try:
            result = await _run_tool(name, args, user)
        except ToolError as exc:
            await _write_audit(user.id, name, "error", summary, request, credential)
            return _rpc(message_id, {"content": [{"type": "text", "text": str(exc)}], "isError": True})
        except Exception as exc:  # noqa: BLE001 — 工具层异常统一转为 MCP 错误结果
            await _write_audit(user.id, name, "error", summary, request, credential)
            return _rpc(message_id, {"content": [{"type": "text", "text": f"执行失败：{exc}"}], "isError": True})
        await _write_audit(user.id, name, "ok", summary, request, credential)
        return _rpc(message_id, {
            "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False, default=str)}],
            "isError": False,
        })
    return _rpc_error(message_id, -32601, f"method not found: {method}")


@router.get("/mcp")
async def mcp_get():
    """本实现为无状态 JSON 响应，不提供 SSE 流。"""
    return JSONResponse(
        {"jsonrpc": "2.0", "id": None, "error": {"code": -32000, "message": "GET not supported"}},
        status_code=405,
    )
