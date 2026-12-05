"""FastAPI entrypoint for ScrumMaster Agent."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.config import get_settings
from app.routers.meeting_routes import router as meeting_router
from app.routers.memory_routes import router as memory_router
from app.seed import seed_if_empty
from app.store import get_store

settings = get_settings()
STATIC_DIR = Path(__file__).parent / "static"


@asynccontextmanager
async def lifespan(_: FastAPI):
    seed_if_empty(get_store())
    yield


app = FastAPI(
    title="ScrumMaster Agent",
    version="0.2.0",
    description="Gemini 4 Live + Gemini Decision 1 + Gemini 4 Argon + Event-Sourced Shared Memory",
    lifespan=lifespan,
)

app.include_router(memory_router)
app.include_router(meeting_router)

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/healthz")
async def healthz() -> JSONResponse:
    return JSONResponse({"status": "ok"})


@app.get("/api/meta")
async def meta() -> dict:
    return {
        "service": "scrummaster-agent",
        "version": "0.2.0",
        "store_backend": settings.store_backend,
        "models": {
            "argon": settings.argon_model,
            "decision": settings.decision_model,
            "live": settings.live_model,
            "tts": settings.tts_model,
        },
        "configured": {
            "gemini_api_key": bool(settings.gemini_api_key),
            "mcp_token": bool(settings.mcp_token),
        },
    }


@app.get("/")
async def root() -> FileResponse:
    return FileResponse(str(STATIC_DIR / "index.html"))
