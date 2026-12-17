from __future__ import annotations

import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal, Optional

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

load_dotenv()

from incidentlens.agent import detect_llm_provider, run_followup, run_triage
from incidentlens.fixtures import INCIDENTS
from incidentlens.tracing import init_sentry, is_sentry_configured

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_sentry()
    yield


app = FastAPI(
    title="IncidentLens",
    description="AI Incident Triage Agent with Sentry Agent Tracing",
    version="1.0.0",
    lifespan=lifespan,
)

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


class TriageRequest(BaseModel):
    incident_id: str = Field(..., description="Incident fixture ID")
    mode: Literal["buggy", "fixed"] = Field("buggy", description="Agent mode: buggy or fixed")
    conversation_id: Optional[str] = Field(None, description="Optional conversation ID")


class FollowupRequest(BaseModel):
    conversation_id: str = Field(..., description="Existing conversation ID to continue")
    message: str = Field(..., description="Follow-up user message")
    mode: Literal["buggy", "fixed"] = Field("fixed", description="Agent mode: buggy or fixed")
    prior_summary: str = Field("", description="Prior triage report summary")


@app.get("/", include_in_schema=False)
async def serve_index():
    index_path = STATIC_DIR / "index.html"
    if not index_path.exists():
        raise HTTPException(status_code=404, detail="static/index.html not found")
    return FileResponse(str(index_path))


@app.get("/api/health")
async def get_health():
    return {
        "sentry_configured": is_sentry_configured(),
        "llm_provider": detect_llm_provider(),
        "status": "ok",
    }


@app.get("/api/incidents")
async def get_incidents():
    items = []
    for inc_id, inc in INCIDENTS.items():
        items.append(
            {
                "id": inc.get("id", inc_id),
                "title": inc.get("title", inc_id),
                "severity": inc.get("severity", "SEV-1"),
                "service": inc.get("service", ""),
                "alert_summary": inc.get("alert_summary", ""),
                "description": inc.get("description", ""),
            }
        )
    return items


@app.post("/api/triage")
async def post_triage(req: TriageRequest):
    if req.incident_id not in INCIDENTS:
        raise HTTPException(
            status_code=404,
            detail=f"Unknown incident_id '{req.incident_id}'. Valid IDs: {list(INCIDENTS.keys())}",
        )
    try:
        result = await run_triage(
            incident_id=req.incident_id,
            mode=req.mode,
            conversation_id=req.conversation_id,
        )
        return result
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Triage execution failed: {exc}") from exc


@app.post("/api/followup")
async def post_followup(req: FollowupRequest):
    try:
        result = await run_followup(
            conversation_id=req.conversation_id,
            message=req.message,
            mode=req.mode,
            prior_summary=req.prior_summary,
        )
        return result
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Follow-up execution failed: {exc}") from exc
