# -*- coding: utf-8 -*-
"""AI 助手 HTTP 端点 — 移植自 TSP assistant/routes.py。

POST /api/v1/assistant/chat      NDJSON 事件流(协议见 src/assistant/__init__.py)
GET  /api/v1/assistant/status    供应商配置状态与工具覆盖概况
GET  /api/v1/assistant/suggests  空会话快捷指令
GET  /api/v1/assistant/tools     当前可用工具清单
GET  /api/v1/assistant/sessions  会话历史(服务端, 跨设备)
PUT  /api/v1/assistant/sessions  会话历史整体保存(前端防抖写入)
POST /api/v1/assistant/actions/{call_id}/decision  动作确认/拒绝回调
"""
from __future__ import annotations

import asyncio
import contextlib
import json
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from src.assistant import actions as assistant_actions
from src.assistant import config as ai_config
from src.assistant import sessions as assistant_sessions
from src.assistant import tools as assistant_tools
from src.assistant.chat_service import chat_stream

router = APIRouter(tags=["AI Assistant"])


class HistoryMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=20000)
    reasoning_content: str | None = None
    reasoning_context: str | None = Field(default=None, max_length=64)


class AssistantContext(BaseModel):
    page: str = Field(default="", max_length=100)
    symbol: str = Field(default="", max_length=32)


class ChatRequest(BaseModel):
    messages: list[HistoryMessage] = Field(min_length=1, max_length=200)
    context: AssistantContext | None = None
    auto_approve: bool | None = Field(default=None, alias="autoApprove")

    model_config = {"populate_by_name": True}


class ActionDecisionRequest(BaseModel):
    approve: bool


class AssistantSessionsPayload(BaseModel):
    sessions: list[dict] = Field(max_length=assistant_sessions.MAX_SESSIONS)
    active_id: str = Field(default="", max_length=64, alias="activeId")

    model_config = {"populate_by_name": True}


def _heartbeat_stream(request: Request, req: ChatRequest) -> StreamingResponse:
    context = req.context.model_dump() if req.context else None

    async def generate():
        queue: asyncio.Queue = asyncio.Queue()

        async def produce() -> None:
            try:
                async for line in chat_stream(
                    history=[m.model_dump(exclude_none=True) for m in req.messages],
                    context=context,
                    request=request,
                    auto_approve=req.auto_approve,
                ):
                    await queue.put(line)
            except Exception as exc:  # noqa: BLE001
                await queue.put(json.dumps({
                    "type": "error", "kind": "model",
                    "message": f"{type(exc).__name__}: {exc}",
                }, ensure_ascii=False))
            finally:
                await queue.put(None)

        task = asyncio.create_task(produce())
        try:
            while True:
                try:
                    line = await asyncio.wait_for(queue.get(), timeout=15.0)
                except asyncio.TimeoutError:
                    yield '{"type":"ping"}\n'
                    continue
                if line is None:
                    break
                yield line + "\n"
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

    return StreamingResponse(
        generate(),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/chat")
async def chat(request: Request, req: ChatRequest):
    return _heartbeat_stream(request, req)


@router.get("/status")
def status() -> dict[str, Any]:
    configured = ai_config.ai_configured()
    native = assistant_tools.native_tool_schemas()
    return {
        "configured": configured,
        "provider": ai_config.current_ai_provider(),
        "model": ai_config.current_ai_model(),
        "supports_tools": configured,
        "auto_approve": ai_config.default_auto_approve(),
        "native_tools": len(native),
        "extra_tools": len(assistant_tools._extra_tool_schemas()),
    }


@router.get("/suggests")
def suggests() -> dict:
    return {"suggests": assistant_tools.QUICK_SUGGESTS}


@router.get("/tools")
def list_tools() -> dict:
    schemas = assistant_tools.build_tool_schemas()
    return {
        "total": len(schemas),
        "tools": [
            {"name": item["function"]["name"], "description": item["function"]["description"][:200]}
            for item in schemas
        ],
    }


@router.get("/sessions")
def get_sessions() -> dict:
    return assistant_sessions.load_sessions()


@router.put("/sessions")
def put_sessions(req: AssistantSessionsPayload) -> dict:
    n = assistant_sessions.save_sessions({"sessions": req.sessions, "activeId": req.active_id})
    return {"ok": True, "sessions": n}


@router.post("/actions/{call_id}/decision")
async def action_decision(call_id: str, req: ActionDecisionRequest) -> dict:
    action = await assistant_actions.registry.resolve(call_id, req.approve)
    if action is None:
        raise HTTPException(status_code=404, detail="确认请求不存在或已过期")
    return {"ok": True, "call_id": call_id, "decision": "approved" if req.approve else "denied"}
