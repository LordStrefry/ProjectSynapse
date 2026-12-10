"""Asking questions (streamed step by step) and managing conversations."""

from __future__ import annotations

import asyncio
import json
import queue
import threading

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from ...agents.registry import AGENTS, list_agents
from ...research.engine import MODES
from ..auth import Device
from ..deps import RateLimiter, core, require

router = APIRouter(prefix="/api", tags=["ask"])
ask_limiter = RateLimiter(limit=30, window=60.0)
LEVELS = ("beginner", "undergraduate", "graduate", "professional", "specialist")


class AskBody(BaseModel):
    question: str = Field(min_length=1, max_length=8000)
    conversation_id: str | None = Field(default=None, max_length=40)
    book_id: str | None = Field(default=None, pattern=r"^lib_[a-z0-9]+$", max_length=40)
    agent: str = "core"
    mode: str | None = None
    private: bool = False
    research: bool | None = None
    provider: str | None = None
    level: str | None = None
    project: str | None = None
    remember: bool = True
    allow_external_ai: bool | None = None
    sensitive_ok: bool = False
    # How much of the CORTEX investigation the question gets: auto, quick, standard or deep (None: the setting).
    reasoning: str | None = None
    stream: bool = True


def _validate(body: AskBody, app) -> dict:
    if body.agent not in AGENTS:
        raise HTTPException(400, f"Unknown agent '{body.agent}'")
    if body.mode is not None and body.mode not in MODES and body.mode != "auto":
        raise HTTPException(400, f"Unknown research mode '{body.mode}'")
    if body.level is not None and body.level not in LEVELS:
        raise HTTPException(400, f"Unknown explanation level '{body.level}'")
    if body.provider is not None and body.provider not in app.ai.providers:
        raise HTTPException(400, f"Unknown intelligence provider '{body.provider}'")
    if body.reasoning is not None and body.reasoning not in ("auto", "quick", "standard", "deep"):
        raise HTTPException(400, f"Unknown reasoning depth '{body.reasoning}' (auto, quick, standard or deep)")
    return body.model_dump(exclude={"question", "stream"})


def _sse(kind: str, data) -> str:
    return f"event: {kind}\ndata: {json.dumps(data, default=str, ensure_ascii=False)}\n\n"


@router.post("/ask")
async def ask(body: AskBody, app=Depends(core), dev: Device = Depends(require("ask"))):
    ask_limiter.check(dev.id)
    options = _validate(body, app)
    if body.allow_external_ai or body.sensitive_ok:
        app.sentinel.audit(dev.id, "ask-approval", body.conversation_id or "new",
                           f"allow_external_ai={body.allow_external_ai} sensitive_ok={body.sensitive_ok}")
    if not body.stream:
        def answer():
            with app.nocturne.interactive():
                return app.cortex.ask(body.question, **options)

        try:
            return await asyncio.to_thread(answer)
        except LookupError as exc:
            detail = "The selected book is no longer available." if body.book_id else (
                "That conversation no longer exists (private conversations end after 12 hours or when SYNAPSE restarts).")
            raise HTTPException(404, detail) from exc

    events: queue.Queue = queue.Queue()

    def run():
        try:
            with app.nocturne.interactive():  # background research gives way until this is answered
                app.cortex.ask(body.question, on_event=lambda kind, data: events.put((kind, data)), **options)
        except LookupError:
            detail = "The selected book is no longer available." if body.book_id else (
                "That conversation no longer exists (private conversations end after 12 hours or when SYNAPSE restarts).")
            events.put(("error", {"error": detail, "type": "not_found"}))
        except ValueError as exc:
            events.put(("error", {"error": str(exc), "type": "invalid"}))
        except Exception as exc:  # noqa: BLE001 - reported to the interface
            events.put(("error", {"error": f"{type(exc).__name__}: {exc}", "type": "internal"}))
        finally:
            events.put(None)

    threading.Thread(target=run, name="synapse-ask", daemon=True).start()

    async def stream():
        yield "retry: 0\n\n"
        while True:
            try:
                item = await asyncio.to_thread(events.get, True, 20.0)
            except queue.Empty:
                yield ": working\n\n"
                continue
            if item is None:
                break
            yield _sse(*item)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@router.get("/agents")
def agents(dev: Device = Depends(require("read"))):
    return {"agents": list_agents()}


@router.get("/modes")
def modes(app=Depends(core), dev: Device = Depends(require("read"))):
    return {"modes": app.research.modes(), "levels": list(LEVELS), "default_mode": app.config.research.default_mode,
            "default_level": app.config.learning.default_level}


# ---------------------------------------------------------------------------------------------- conversations
@router.get("/conversations")
def conversations(app=Depends(core), dev: Device = Depends(require("read")), limit: int = 50, offset: int = 0,
                  q: str | None = None, archived: bool = False):
    items = app.assistant.conversations.list(limit=max(1, min(limit, 200)), offset=max(0, offset),
                                             include_archived=archived, query=q or None)
    return {"conversations": items}


@router.get("/conversations/{cid}")
def conversation(cid: str, app=Depends(core), dev: Device = Depends(require("read"))):
    svc = app.assistant.conversations
    try:
        return {"conversation": svc.get(cid), "messages": svc.messages(cid)}
    except LookupError as exc:
        raise HTTPException(404, "No such conversation") from exc


class ConversationPatch(BaseModel):
    title: str | None = Field(default=None, max_length=120)
    archived: bool | None = None
    project_id: str | None = None


@router.patch("/conversations/{cid}")
def update_conversation(cid: str, body: ConversationPatch, app=Depends(core), dev: Device = Depends(require("write"))):
    svc = app.assistant.conversations
    try:
        svc.get(cid)
    except LookupError as exc:
        raise HTTPException(404, "No such conversation") from exc
    fields = {k: v for k, v in body.model_dump().items() if v is not None}
    if "archived" in fields:
        fields["archived"] = int(fields["archived"])
    svc.update(cid, **fields)
    return {"conversation": svc.get(cid)}


@router.delete("/conversations/{cid}")
def delete_conversation(cid: str, app=Depends(core), dev: Device = Depends(require("write"))):
    try:
        out = app.assistant.conversations.delete(cid)
    except LookupError as exc:
        raise HTTPException(404, "No such conversation") from exc
    app.sentinel.audit(dev.id, "delete-conversation-request", cid, "")
    return out
