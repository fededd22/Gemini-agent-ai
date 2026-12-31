#!/usr/bin/env python3
"""
gemini-agent web server — a small FastAPI app with a chat page.

    uvicorn server:app --host 127.0.0.1 --port 8000
or
    python server.py
"""

from __future__ import annotations

import os
import threading
import uuid
from pathlib import Path

import uvicorn
from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from agent import VERSION, WORKSPACE, Agent, gemini_key, ollama_ready, resolve_provider

BASE_DIR = Path(__file__).resolve().parent

app = FastAPI(title="Gemini Agent", version=VERSION)

_sessions: dict[str, dict] = {}
_sessions_lock = threading.Lock()


class ChatRequest(BaseModel):
    session_id: str = ""
    message: str


class ResetRequest(BaseModel):
    session_id: str = ""


def _session(session_id: str) -> dict:
    """Return the session record for this id, creating the agent on first use."""
    sid = session_id or uuid.uuid4().hex
    with _sessions_lock:
        record = _sessions.get(sid)
        if record is None:
            record = {"agent": Agent(), "lock": threading.Lock(), "id": sid}
            _sessions[sid] = record
        return record


@app.get("/")
def index() -> FileResponse:
    return FileResponse(BASE_DIR / "static" / "index.html")


@app.get("/api/health")
def health() -> dict:
    try:
        provider, model = resolve_provider()
        error = ""
    except RuntimeError as exc:
        provider, model, error = "none", "", str(exc)
    return {
        "version": VERSION,
        "provider": provider,
        "model": model,
        "ollama": ollama_ready(),
        "api_key": bool(gemini_key()),
        "workspace": str(WORKSPACE),
        "error": error,
    }


@app.post("/api/chat")
def chat(req: ChatRequest):
    message = (req.message or "").strip()
    if not message:
        return JSONResponse({"error": "empty message"}, status_code=400)
    try:
        record = _session(req.session_id)
    except RuntimeError as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)
    with record["lock"]:
        try:
            reply, trace = record["agent"].send(message)
        except Exception as exc:  # noqa: BLE001
            return JSONResponse(
                {"error": f"{type(exc).__name__}: {exc}", "session_id": record["id"]},
                status_code=502,
            )
    return {"reply": reply, "trace": trace, "session_id": record["id"],
            "provider": record["agent"].provider, "model": record["agent"].model}


@app.post("/api/reset")
def reset(req: ResetRequest) -> dict:
    with _sessions_lock:
        record = _sessions.pop(req.session_id, None)
    return {"ok": True, "cleared": record is not None}


if __name__ == "__main__":
    uvicorn.run(app, host=os.environ.get("HOST", "127.0.0.1"), port=int(os.environ.get("PORT", "8000")))
