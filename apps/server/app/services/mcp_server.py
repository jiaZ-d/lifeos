"""LifeOS 的 MCP（Model Context Protocol）服务端。

通过 Streamable-HTTP 暴露一组只读为主、少量写入的工具，鉴权复用登录 JWT
（Authorization: Bearer <token>）。协议层是精简实现：支持 initialize /
notifications/initialized / tools/list / tools/call / ping，无会话状态，
JSON 响应——满足 Streamable HTTP 规范中"服务器可返回 application/json"的分支。
"""
from __future__ import annotations

import datetime as dt
import json
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy import func, select

from ..auth import decode_token
from ..models import Action, ActionStatus, User

router = APIRouter()

PROTOCOL_VERSION = "2025-06-18"
SERVER_INFO = {"name": "LifeOS", "version": "1.0.0"}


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


async def _user_from_auth(request: Request, db) -> User | None:
    header = request.headers.get("authorization", "")
    if not header.lower().startswith("bearer "):
        return None
    try:
        user_id = decode_token(header[7:].strip())
    except Exception:
        return None
    return await db.get(User, user_id)


async def _run_tool(name: str, args: dict[str, Any], request: Request) -> Any:
    # 延迟引用 appdb：测试夹具会重绑 SessionLocal，模块级导入会绑死旧引擎
    from .. import db as appdb
    from ..api import entries as entries_router
    from ..api import knowledge as knowledge_router
    from ..api import tasks as tasks_router

    async with appdb.SessionLocal() as db:
        user = await _user_from_auth(request, db)
        if user is None:
            raise ToolError("未授权：请在 MCP 客户端配置 LifeOS 的登录令牌（Bearer token）")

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
            from ..api.entries import SearchIn  # SearchIn 定义在路由模块里，不是 schemas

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
            "serverInfo": SERVER_INFO,
        })
    if method == "ping":
        return _rpc(message_id, {})
    if method == "tools/list":
        return _rpc(message_id, {"tools": _tool_defs()})
    if method == "tools/call":
        params = body.get("params") or {}
        name = params.get("name", "")
        args = params.get("arguments") or {}
        try:
            result = await _run_tool(name, args, request)
        except ToolError as exc:
            return _rpc(message_id, {"content": [{"type": "text", "text": str(exc)}], "isError": True})
        except Exception as exc:  # noqa: BLE001 — 工具层异常统一转为 MCP 错误结果
            return _rpc(message_id, {"content": [{"type": "text", "text": f"执行失败：{exc}"}], "isError": True})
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
