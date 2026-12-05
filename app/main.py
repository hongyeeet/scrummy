"""FastAPI server for ScrumMaster Agent (Signal Lanes frontend + in-memory API + MCP)."""

from __future__ import annotations

import os
import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.config import get_settings
from app.feature1 import (
    ProfileUpdateRequest,
    active_engine_name,
    analyze_teammate_profile,
    extract_text_from_upload,
    solve_even_todo_assignment,
)
from app.gemini_client import get_gemini_service
from app.mcp_server import build_mcp_http_app, mcp_server
from app.routers.chat_routes import router as chat_router
from app.routers.mcp_routes import router as mcp_router
from app.routers.meeting_routes import router as meeting_router
from app.routers.memory_routes import router as memory_router
from app.seed import sync_board_to_store
from app.state import (
    DEFAULT_COL_PROGRESS,
    STATE,
    append_memory,
    ensure_person_f1_fields,
    next_task_id,
    now_hhmm,
    rebuild_fit_matrix,
    recompute_blocks,
    sync_state_to_store,
)
from app.store import get_store

BASE_DIR = Path(__file__).resolve().parent
ROOT_DIR = BASE_DIR.parent
STATIC_DIR = BASE_DIR / "static"
settings = get_settings()


@asynccontextmanager
async def lifespan(_: FastAPI):
    rebuild_fit_matrix(reanalyze_profiles=False)
    sync_board_to_store(get_store(), STATE)
    # Warm the Gemini embedding client in the background so the first chat message isn't slow.
    asyncio.get_running_loop().run_in_executor(None, lambda: get_gemini_service().embed_text("warm up"))
    async with mcp_server.session_manager.run():
        yield


app = FastAPI(title="Scrummy", version="0.3.0", lifespan=lifespan)


class NormalizeMCPPathMiddleware:
    """Pure ASGI middleware (no BaseHTTPMiddleware buffering) to prevent 307 redirects on POST /mcp."""

    def __init__(self, asgi_app):
        self.asgi_app = asgi_app

    async def __call__(self, scope, receive, send):
        if scope.get("type") == "http" and scope.get("path") == "/mcp":
            scope = dict(scope)
            scope["path"] = "/mcp/"
        await self.asgi_app(scope, receive, send)


app.add_middleware(NormalizeMCPPathMiddleware)
app.include_router(chat_router)
app.include_router(memory_router)
app.include_router(meeting_router)
app.include_router(mcp_router)
app.mount("/mcp", build_mcp_http_app())
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

rebuild_fit_matrix(reanalyze_profiles=False)
class TaskCreate(BaseModel):
    title: str = Field(min_length=1, max_length=140)
    column: Literal["todo", "in_progress", "review", "done"] = "todo"
    assignee: str = "JL"
    blocked: bool = False
    points: int = Field(default=3, ge=1, le=20)
    progress: int | None = Field(default=None, ge=0, le=100)
    dependsOn: list[str] = Field(default_factory=list)
    notes: str = ""


class TaskUpdate(BaseModel):
    column: Literal["todo", "in_progress", "review", "done"] | None = None
    assignee: str | None = None
    blocked: bool | None = None
    progress: int | None = Field(default=None, ge=0, le=100)
    notes: str | None = None


class OverrideCreate(BaseModel):
    initials: str = Field(min_length=1, max_length=4)
    title: str = Field(default="", max_length=160)
    taskId: str | None = None
    newAssignee: str | None = None
    reason: str = Field(min_length=1, max_length=240)


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/meta")
def meta() -> dict[str, Any]:
    return {
        "service": "scrummaster-agent",
        "version": "0.3.0",
        "store_backend": settings.store_backend,
        "models": {
            "argon": settings.argon_model,
            "decision": settings.decision_model,
            "live": settings.live_model,
            "embedding": settings.embedding_model,
            "tts": settings.tts_model,
        },
        "configured": {
            "gemini_api_key": bool(settings.gemini_api_key),
            "mcp_token": bool(settings.mcp_token),
        },
    }


@app.get("/")
def serve_index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/state")
def get_state() -> dict[str, Any]:
    return STATE


@app.post("/api/tasks")
def create_task(payload: TaskCreate) -> dict[str, Any]:
    task_id = next_task_id("T")
    assignee = payload.assignee.strip().upper()  # empty string = Unassigned
    progress = payload.progress if payload.progress is not None else DEFAULT_COL_PROGRESS[payload.column]
    deps = [d for d in payload.dependsOn if any(t["id"] == d for t in STATE["tasks"])]
    task = {
        "id": task_id,
        "title": payload.title.strip(),
        "column": payload.column,
        "assignee": assignee,
        "actor": "human",
        "blocked": payload.blocked,
        "severity": "HIGH" if payload.blocked else None,
        "points": payload.points,
        "progress": progress,
        "dependsOn": deps,
        "blocks": [],
        "notes": payload.notes.strip() or "Created from Project Home.",
    }
    STATE["tasks"].insert(0, task)
    recompute_blocks()
    rebuild_fit_matrix()
    sync_state_to_store(replace_workspace=False)
    append_memory("progress", "human", f"Created {task_id} · {task['title']} ({assignee})", refs=[task_id])
    return {"task": task, "state": STATE}


@app.patch("/api/tasks/{task_id}")
def update_task(task_id: str, payload: TaskUpdate) -> dict[str, Any]:
    task = next((t for t in STATE["tasks"] if t["id"] == task_id), None)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")

    changes: list[str] = []
    if payload.column is not None and payload.column != task["column"]:
        task["column"] = payload.column
        if payload.progress is None:
            task["progress"] = DEFAULT_COL_PROGRESS[payload.column]
        changes.append(f"moved to {payload.column.replace('_', ' ')}")
    if payload.progress is not None and payload.progress != task["progress"]:
        task["progress"] = payload.progress
        if payload.progress == 100 and task["column"] != "done":
            task["column"] = "done"
        changes.append(f"progress {payload.progress}%")
    if payload.assignee is not None and payload.assignee != task["assignee"]:
        task["assignee"] = payload.assignee.strip().upper()  # empty string = Unassigned
        changes.append(f"assigned to {task['assignee']}" if task["assignee"] else "marked Unassigned")
    if payload.blocked is not None and payload.blocked != task["blocked"]:
        task["blocked"] = payload.blocked
        task["severity"] = "HIGH" if payload.blocked else None
        changes.append("flagged as HIGH blocker" if payload.blocked else "blocker cleared")
    if payload.notes is not None:
        task["notes"] = payload.notes

    if changes:
        task["actor"] = "human"
        rebuild_fit_matrix()
        entry_type = "blocker" if (payload.blocked is True) else "progress"
        sync_state_to_store(replace_workspace=False)
        append_memory(entry_type, "human", f"{task_id} ({task['title']}): {', '.join(changes)}", refs=[task_id])

    return {"task": task, "state": STATE}


@app.put("/api/team/members/{initials}/profile")
def update_member_profile(initials: str, payload: ProfileUpdateRequest) -> dict[str, Any]:
    person = next((p for p in STATE["people"] if p["initials"].upper() == initials.upper()), None)
    if not person:
        raise HTTPException(status_code=404, detail="Teammate not found")
    ensure_person_f1_fields(person)
    person["bio"] = payload.bio.strip()
    if payload.maxPoints is not None:
        person["maxPoints"] = payload.maxPoints
    analyze_teammate_profile(person)
    rebuild_fit_matrix()
    sync_state_to_store(replace_workspace=False)
    append_memory(
        "profile",
        "human",
        f"Updated {person['name']}'s profile; extracted {', '.join(person['skills'][:3]) or 'background'}",
        source="ui:team_matching",
    )
    return {"member": person, "state": STATE}


@app.post("/api/team/members/{initials}/upload")
async def upload_member_resume(initials: str, file: UploadFile = File(...)) -> dict[str, Any]:
    person = next((p for p in STATE["people"] if p["initials"].upper() == initials.upper()), None)
    if not person:
        raise HTTPException(status_code=404, detail="Teammate not found")
    ensure_person_f1_fields(person)
    filename = file.filename or "profile.txt"
    raw = await file.read()
    if len(raw) > 5 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="File too large (max 5 MB)")
    try:
        extracted_text = extract_text_from_upload(filename, raw)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    person["resumeFilename"] = filename
    person["resumeText"] = extracted_text
    person["resumeChars"] = len(extracted_text)
    analyze_teammate_profile(person)
    rebuild_fit_matrix()
    sync_state_to_store(replace_workspace=False)
    append_memory(
        "profile",
        "human",
        f"Parsed {filename} ({len(extracted_text)} chars) for {person['name']}; identified {', '.join(person['skills'][:3]) or 'profile'}",
        source="ui:team_matching",
    )
    return {"member": person, "state": STATE}


@app.delete("/api/team/members/{initials}/upload")
def clear_member_resume(initials: str) -> dict[str, Any]:
    person = next((p for p in STATE["people"] if p["initials"].upper() == initials.upper()), None)
    if not person:
        raise HTTPException(status_code=404, detail="Teammate not found")
    ensure_person_f1_fields(person)
    person["resumeFilename"] = None
    person["resumeText"] = ""
    person["resumeChars"] = 0
    analyze_teammate_profile(person)
    rebuild_fit_matrix()
    sync_state_to_store(replace_workspace=False)
    return {"member": person, "state": STATE}


@app.post("/api/team/analyze")
def reanalyze_all_profiles() -> dict[str, Any]:
    rebuild_fit_matrix(reanalyze_profiles=True)
    sync_state_to_store(replace_workspace=False)
    names = " & ".join(p["name"] for p in STATE["people"][:4]) or "the team"
    append_memory(
        "decision",
        "human",
        f"Re-analyzed {names}'s backgrounds and re-scored {len(STATE['fitMatrix'].get('taskIds', []))} To do tasks ({active_engine_name()})",
        source="ui:team_matching",
    )
    return {"state": STATE}


@app.post("/api/team/auto-assign")
def auto_assign() -> dict[str, Any]:
    plan = solve_even_todo_assignment(STATE["people"], STATE["tasks"], fit_matrix=STATE.get("fitMatrix"))
    STATE["sprint"]["assigned"] = True
    STATE["lastAssignmentPlan"] = plan
    rebuild_fit_matrix()
    sync_state_to_store(replace_workspace=False)
    names = " & ".join(p["name"] for p in STATE["people"][:4]) or "the team"
    append_memory(
        "decision",
        "human",
        f"Distributed {len(plan['assignments'])} To do tasks evenly across {names} ({plan['engine']}); avg fit {plan['avgFit']:.2f}, fairness {plan['fairnessBefore']:.2f} -> {plan['fairnessAfter']:.2f}",
        source="ui:team_matching",
    )
    return {"plan": plan, "state": STATE}


@app.post("/api/team/override")
def add_override(payload: OverrideCreate) -> dict[str, Any]:
    title = payload.title.strip()
    if payload.taskId and payload.newAssignee:
        task = next((t for t in STATE["tasks"] if t["id"] == payload.taskId), None)
        if task:
            old_p = next((p["name"] for p in STATE["people"] if p["initials"] == task["assignee"]), task["assignee"])
            new_p = next((p["name"] for p in STATE["people"] if p["initials"] == payload.newAssignee), payload.newAssignee)
            task["assignee"] = payload.newAssignee
            task["actor"] = "human"
            if not title:
                title = f"Reassigned {task['id']} from {old_p} to {new_p}"
            rebuild_fit_matrix()
            sync_state_to_store(replace_workspace=False)

    if not title:
        title = "Manual assignment override"

    item = {
        "initials": payload.initials.upper(),
        "title": title,
        "reason": payload.reason.strip(),
        "time": now_hhmm(),
    }
    STATE["overrides"].insert(0, item)
    append_memory("override", "human", f"{item['title']}: {item['reason']}")
    return {"state": STATE}


@app.post("/api/meeting/flag")
def simulate_meeting_flag() -> dict[str, Any]:
    STATE["meeting"]["micOn"] = True
    STATE["meeting"]["interjecting"] = True
    interjection = {
        "speaker": "Scrummy",
        "text": "HIGH: F2.1 (Live Meeting WebSocket) blocks F0.3 Cloud Run demo. Should we stub the WebSocket relay first?",
        "highlight": "agent",
    }
    if not any(line.get("highlight") == "agent" for line in STATE["meeting"]["transcript"]):
        STATE["meeting"]["transcript"].append(interjection)
    append_memory("blocker", "meet", "HIGH flag: F2.1 blocks F0.3, Meeting Agent interjected")
    return {"state": STATE}


if __name__ == "__main__":
    import uvicorn

    port = int(os.environ.get("PORT", "8080"))
    uvicorn.run("app.main:app", host="0.0.0.0", port=port, reload=False)
