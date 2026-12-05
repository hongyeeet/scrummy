"""FastAPI server for ScrumMaster Agent (Signal Lanes frontend + in-memory API)."""

from __future__ import annotations

import os
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.config import get_settings
from app.mcp_server import build_mcp_http_app, mcp_server
from app.memory import SharedMemory
from app.routers.mcp_routes import router as mcp_router
from app.routers.meeting_routes import router as meeting_router
from app.routers.memory_routes import router as memory_router
from app.seed import seed_if_empty, sync_board_to_store
from app.store import get_store

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
settings = get_settings()

@asynccontextmanager
async def lifespan(_: FastAPI):
    sync_board_to_store(get_store(), STATE)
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
app.include_router(memory_router)
app.include_router(meeting_router)
app.include_router(mcp_router)
app.mount("/mcp", build_mcp_http_app())
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


def _now_hhmm() -> str:
    return datetime.now().strftime("%H:%M")


def _initial_state() -> dict[str, Any]:
    return {
        "sprint": {
            "name": "Scrummy Build",
            "ends": "Fri 11 Dec",
            "fairness": 0.92,
            "fairnessTarget": 0.80,
            "expectedPct": 50,
            "assigned": False,
            "digest": {
                "number": 12,
                "age": "1 hour ago",
                "range": "#1021 to #1042",
                "summary": (
                    "Core scaffold (F0.1), Signal Lanes UI (F0.2), and MemoryEntry schema (F4.1) are done. "
                    "Shared memory store (F4.2) is in review and unblocks F2.1, F3.2, and F5.1. "
                    "Gemini Live audio relay (F2.1) is flagged HIGH."
                ),
            },
        },
        "seq": 1042,
        "people": [
            {"name": "Joely", "initials": "JL", "skills": ["Frontend", "Decision 1", "Checker"], "capacity": 72, "color": "#3B82F6"},
            {"name": "Hongyi", "initials": "HY", "skills": ["Live API", "MCP", "Memory"], "capacity": 84, "color": "#8B5CF6"},
        ],
        "fitMatrix": {
            "tasks": ["F1.1 Scoring", "F2.1 Live Audio", "F3.1 MCP", "F4.2 Memory", "F5.1 Checker"],
            "scores": [
                [0.95, 0.48, 0.52, 0.58, 0.93],
                [0.54, 0.96, 0.94, 0.92, 0.50],
            ],
            "bestIndices": [0, 1, 1, 1, 0],
        },
        "tasks": [
            {
                "id": "F1.2",
                "title": "Even workload balancing & override UI",
                "column": "todo",
                "assignee": "JL",
                "actor": "human",
                "blocked": False,
                "severity": None,
                "points": 3,
                "progress": 15,
                "dependsOn": ["F0.2", "F1.1"],
                "blocks": ["F0.3"],
                "notes": "Balance assignments evenly across team capacity, display fairness score, and log human overrides into shared memory.",
            },
            {
                "id": "F2.2",
                "title": "Silent-mode meeting flags & interjection",
                "column": "todo",
                "assignee": "HY",
                "actor": "meet",
                "blocked": False,
                "severity": None,
                "points": 5,
                "progress": 10,
                "dependsOn": ["F0.2", "F2.1"],
                "blocks": ["F0.3"],
                "notes": "Keep Meeting Agent silent by default; detect deadlines, dependencies, and blockers and interject by voice only on CRITICAL/HIGH flags.",
            },
            {
                "id": "F3.2",
                "title": "MCP task progress & blocker tools",
                "column": "todo",
                "assignee": "HY",
                "actor": "mcp",
                "blocked": False,
                "severity": None,
                "points": 3,
                "progress": 15,
                "dependsOn": ["F3.1", "F4.2"],
                "blocks": ["F0.3"],
                "notes": "Expose claim_task, report_progress, flag_blocker, and request_check MCP tools so coding agents update board progress automatically.",
            },
            {
                "id": "F5.1",
                "title": "Rule-pack checker (3 reviewer lenses)",
                "column": "todo",
                "assignee": "JL",
                "actor": "human",
                "blocked": False,
                "severity": None,
                "points": 5,
                "progress": 10,
                "dependsOn": ["F4.2"],
                "blocks": ["F5.2"],
                "notes": "Extra feature: submit sample docs or scripts against fixed rules; LITERAL, STRICT, and SKEPTIC lenses grade pass/fail with Argon rationales.",
            },
            {
                "id": "F5.2",
                "title": "Hash-verified DoD approval gate",
                "column": "todo",
                "assignee": "JL",
                "actor": "human",
                "blocked": False,
                "severity": None,
                "points": 3,
                "progress": 0,
                "dependsOn": ["F5.1"],
                "blocks": ["F0.3"],
                "notes": "Extra feature: compute sha256 digest of reviewed work and record human Definition-of-Done approval attestation in shared memory.",
            },
            {
                "id": "F0.3",
                "title": "Cloud Run deploy & E2E demo",
                "column": "todo",
                "assignee": "JL",
                "actor": "human",
                "blocked": False,
                "severity": None,
                "points": 2,
                "progress": 0,
                "dependsOn": ["F1.2", "F2.2", "F3.2", "F5.2"],
                "blocks": [],
                "notes": "Deploy single FastAPI service to Cloud Run (asia-southeast1), verify /healthz, and rehearse end-to-end demo.",
            },
            {
                "id": "F1.1",
                "title": "Candidate fit-scoring (Decision 1)",
                "column": "in_progress",
                "assignee": "JL",
                "actor": "human",
                "blocked": False,
                "severity": None,
                "points": 5,
                "progress": 65,
                "dependsOn": ["F4.1"],
                "blocks": ["F1.2"],
                "notes": "Screen candidate profiles and compute calibrated fit scores per task using the Gemini Decision 1 model.",
            },
            {
                "id": "F3.1",
                "title": "MCP server (/mcp) + Bearer auth",
                "column": "in_progress",
                "assignee": "HY",
                "actor": "mcp",
                "blocked": False,
                "severity": None,
                "points": 5,
                "progress": 70,
                "dependsOn": ["F0.1", "F4.1"],
                "blocks": ["F3.2"],
                "notes": "Mount streamable HTTP FastMCP server at /mcp protected by Authorization: Bearer <MCP_TOKEN>.",
            },
            {
                "id": "F2.1",
                "title": "Gemini Live audio WebSocket relay",
                "column": "in_progress",
                "assignee": "HY",
                "actor": "meet",
                "blocked": True,
                "severity": "HIGH",
                "points": 8,
                "progress": 40,
                "dependsOn": ["F4.2"],
                "blocks": ["F2.2"],
                "notes": "Stream browser microphone audio over WebSocket to Gemini Live API (speech-to-speech) and return live transcript chunks.",
            },
            {
                "id": "F4.2",
                "title": "Shared memory store & Argon digests",
                "column": "review",
                "assignee": "HY",
                "actor": "check",
                "blocked": False,
                "severity": None,
                "points": 5,
                "progress": 90,
                "dependsOn": ["F4.1"],
                "blocks": ["F2.1", "F3.2", "F5.1"],
                "notes": "Pluggable memory/firestore Store backend with optimistic concurrency and periodic Gemini 4 Argon sprint digests.",
            },
            {
                "id": "F0.1",
                "title": "FastAPI & /healthz base scaffold",
                "column": "done",
                "assignee": "HY",
                "actor": "human",
                "blocked": False,
                "severity": None,
                "points": 2,
                "progress": 100,
                "dependsOn": [],
                "blocks": ["F0.2", "F3.1", "F4.1"],
                "notes": "Cloud Run 0.0.0.0:$PORT binding, GET /healthz returning HTTP 200, and .env configuration.",
            },
            {
                "id": "F0.2",
                "title": "Signal Lanes frontend SPA",
                "column": "done",
                "assignee": "JL",
                "actor": "human",
                "blocked": False,
                "severity": None,
                "points": 3,
                "progress": 100,
                "dependsOn": ["F0.1"],
                "blocks": ["F1.2", "F2.2"],
                "notes": "Six-view Signal Lanes UI with percentage board, drag-and-drop Kanban, inline assignee switcher, and dependency hover.",
            },
            {
                "id": "F4.1",
                "title": "Append-only MemoryEntry schema",
                "column": "done",
                "assignee": "HY",
                "actor": "mcp",
                "blocked": False,
                "severity": None,
                "points": 3,
                "progress": 100,
                "dependsOn": ["F0.1"],
                "blocks": ["F1.1", "F3.1", "F4.2"],
                "notes": "Pydantic event-sourced MemoryEntry schema with sequence numbers, provenance tags, and actor tracking.",
            },
        ],
        "overrides": [
            {"initials": "JL", "title": "Assigned F5 Checker (extra) to Joely", "reason": "Keeps F1 + F5 Gemini Decision 1 work together", "time": "09:30"},
            {"initials": "HY", "title": "Grouped F2, F3 & F4 under Hongyi", "reason": "Shared Memory, MCP, and Live Meeting share the same backend store", "time": "09:10"},
        ],
        "meeting": {
            "micOn": True,
            "interjecting": False,
            "transcript": [
                {"speaker": "Joely", "text": "Signal Lanes frontend is done and I'm wiring F1 candidate screening next.", "highlight": None},
                {"speaker": "Hongyi", "text": "Shared memory store SCR-3 is in review, and F2 live audio needs the WebSocket relay finished.", "highlight": "crit"},
                {"speaker": "Joely", "text": "Let's freeze features by Friday so we have time for F5 Checker and Cloud Run deploy.", "highlight": "acc"},
                {"speaker": "Hongyi", "text": "F3 MCP and F2 Meeting both depend on SCR-3 landing first.", "highlight": "warn"},
            ],
            "detected": [
                {"category": "Decisions", "color": "acc", "text": "Feature freeze Fri 11 Dec for F5 & deploy"},
                {"category": "Deadlines", "color": "me", "text": "Fri 11 Dec · Scrummy Cloud Run demo"},
                {"category": "Dependencies", "color": "warn", "text": "SCR-4, SCR-5, SCR-6, SCR-7 wait on SCR-3"},
                {"category": "Blockers", "color": "crit", "text": "Live audio WebSocket relay for SCR-6 (HIGH)"},
            ],
        },
        "memory": [
            {"seq": 1042, "type": "decision", "actor": "meet", "text": "Feature freeze on Fri 11 Dec for Cloud Run demo (F0.3)", "time": "10:14"},
            {"seq": 1041, "type": "blocker", "actor": "meet", "text": "F2.1 blocked: Gemini Live WebSocket audio relay pending (HIGH)", "time": "10:12"},
            {"seq": 1040, "type": "progress", "actor": "mcp", "text": "claude-1 reported F3.1 (/mcp + Bearer auth) at 70%", "time": "10:05"},
            {"seq": 1039, "type": "check", "actor": "check", "text": "F4.2 Shared memory store passed 4 of 4 rule checks", "time": "09:48"},
            {"seq": 1038, "type": "override", "actor": "human", "text": "Joely took F1 + F5; Hongyi took F2 + F3 + F4", "time": "09:30"},
            {"seq": 1037, "type": "progress", "actor": "human", "text": "Joely completed F0.2 Signal Lanes frontend SPA (100%)", "time": "09:22"},
            {"seq": 1036, "type": "decision", "actor": "human", "text": "F4.1 MemoryEntry schema locked as source of truth", "time": "09:02"},
        ],
        "agents": [
            {"id": "claude-1", "client": "Claude Code", "task": "F3.1", "heartbeat": "4s", "status": "ok"},
            {"id": "codex-2", "client": "Codex CLI", "task": "F1.1", "heartbeat": "12s", "status": "ok"},
            {"id": "cursor-3", "client": "Cursor", "task": "F2.1", "heartbeat": "2m", "status": "warn"},
        ],
        "toolCalls": [
            {"time": "10:05", "tool": "report_progress", "agent": "claude-1", "detail": "F3.1 · 70%"},
            {"time": "10:04", "tool": "request_check", "agent": "claude-1", "detail": "F4.2 · Shared memory"},
            {"time": "09:58", "tool": "flag_blocker", "agent": "cursor-3", "detail": "F2.1 · Live audio WS"},
            {"time": "09:22", "tool": "claim_task", "agent": "codex-2", "detail": "F1.1 · Fit scoring"},
        ],
        "checker": {
            "selectedKind": "PR",
            "targets": {
                "Artifact": {
                    "label": "scrummy-cloudrun.tar.gz",
                    "subtitle": "Backend rule pack v3",
                    "commit": "sha256 of scrummy-cloudrun.tar.gz @ 4e1a9c2",
                    "hash": "4a91d7c3f02b8e51a6c4d9e8f1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6e7f8a9b0",
                    "approver": "Joely",
                    "approved": False,
                    "approvedSeq": None,
                    "checks": [
                        {"label": "Container builds cleanly (Cloud Run)", "status": "pass"},
                        {"label": "GET /healthz returns 200 OK", "status": "pass"},
                        {"label": "No bundled .env or secret files", "status": "pass"},
                        {"label": "Gemini-only SDK check", "status": "pass"},
                    ],
                    "lenses": [
                        {"name": "LITERAL", "status": "pass", "rationale": "Artifact manifest matches all Cloud Run deployment requirements."},
                        {"name": "STRICT", "status": "pass", "rationale": "Image size within budget; non-root user configured."},
                        {"name": "SKEPTIC", "status": "pass", "rationale": "Verified cold-start binding on 0.0.0.0:$PORT under 1.2s."},
                    ],
                },
                "PR": {
                    "label": "PR #12 · F4 Shared Memory Store",
                    "subtitle": "Definition of Done rule pack",
                    "commit": "sha256 of PR #12 @ 4e1a9c2",
                    "hash": "9f2c1e7ab04d6c35e8f1a2b7c9d04e6f13a8b5c2d7e9f0a1b3c4d5e6f7a8b9c0",
                    "approver": "Joely",
                    "approved": False,
                    "approvedSeq": None,
                    "checks": [
                        {"label": "Append-only MemoryEntry schema valid", "status": "pass"},
                        {"label": "Optimistic concurrency tests passing", "status": "pass"},
                        {"label": "No secrets in diff", "status": "pass"},
                        {"label": "Snapshot persistence check", "status": "warn"},
                    ],
                    "lenses": [
                        {"name": "LITERAL", "status": "pass", "rationale": "Every acceptance criterion in SCR-3 maps to a passing test."},
                        {"name": "STRICT", "status": "warn", "rationale": "JSON snapshot flush interval is hard-coded; prefer env config."},
                        {"name": "SKEPTIC", "status": "pass", "rationale": "Concurrent writes from MCP + Meeting Agent tested without race conditions."},
                    ],
                },
                "Release": {
                    "label": "v1.0.0 · Scrummy Demo Release",
                    "subtitle": "Release readiness pack v2",
                    "commit": "sha256 of release v1.0.0 @ 8b3d1f0",
                    "hash": "7c4e9b2a1d6f8035e2a4b6c8d0e2f4a6b8c0d2e4f6a8b0c2d4e6f8a0b2c4d6e8",
                    "approver": "Hongyi",
                    "approved": False,
                    "approvedSeq": None,
                    "checks": [
                        {"label": "F1, F3, F4 core paths wired", "status": "pass"},
                        {"label": "F2 Live Meeting audio relay green", "status": "fail"},
                        {"label": "GET /healthz returns 200", "status": "pass"},
                        {"label": "Fairness score >= 0.80", "status": "pass"},
                    ],
                    "lenses": [
                        {"name": "LITERAL", "status": "fail", "rationale": "SCR-6 Live Meeting WebSocket audio relay is still flagged HIGH."},
                        {"name": "STRICT", "status": "warn", "rationale": "F5 Checker rule-pack UI is still in To do."},
                        {"name": "SKEPTIC", "status": "warn", "rationale": "Verify MCP Bearer token auth before public Cloud Run demo."},
                    ],
                },
            },
        },
    }


STATE: dict[str, Any] = _initial_state()


def _append_memory(entry_type: str, actor: str, text: str) -> dict[str, Any]:
    STATE["seq"] += 1
    entry = {
        "seq": STATE["seq"],
        "type": entry_type,
        "actor": actor,
        "text": text,
        "time": _now_hhmm(),
    }
    STATE["memory"].insert(0, entry)
    # Mirror board/team/checker events into F4+ Semantic & Ontology Shared Memory
    try:
        mem_type_map = {
            "decision": "decision",
            "blocker": "blocker",
            "progress": "task_event",
            "override": "decision",
            "check": "approval",
        }
        SharedMemory(get_store()).append(
            entry_type=mem_type_map.get(entry_type, "fact"),
            text=text,
            author_kind="human" if actor == "human" else "agent",
            author_name=actor,
            source="ui:board",
            check_contradictions=False,
        )
    except Exception:
        pass
    return entry


DEFAULT_COL_PROGRESS = {
    "todo": 10,
    "in_progress": 50,
    "review": 85,
    "done": 100,
}


class TaskCreate(BaseModel):
    title: str = Field(min_length=1, max_length=140)
    column: Literal["todo", "in_progress", "review", "done"] = "todo"
    assignee: str = "AL"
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
    title: str = Field(min_length=1, max_length=160)
    reason: str = Field(min_length=1, max_length=240)


class ApprovalRequest(BaseModel):
    kind: Literal["Artifact", "PR", "Release"]


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/meta")
def meta() -> dict[str, Any]:
    return {
        "service": "scrummaster-agent",
        "version": "0.2.0",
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
    existing_nums = [
        int(t["id"].split(".")[1])
        for t in STATE["tasks"]
        if t["id"].startswith("F6.") and t["id"].split(".")[1].isdigit()
    ]
    next_num = (max(existing_nums) + 1) if existing_nums else 1
    task_id = f"F6.{next_num}"
    assignee = payload.assignee.strip().upper() or STATE["people"][0]["initials"]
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
    for dep_id in deps:
        dep_task = next((t for t in STATE["tasks"] if t["id"] == dep_id), None)
        if dep_task and task_id not in dep_task["blocks"]:
            dep_task["blocks"].append(task_id)

    STATE["tasks"].insert(0, task)
    sync_board_to_store(get_store(), STATE)
    _append_memory("progress", "human", f"Created {task_id} · {task['title']} ({assignee})")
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
        task["assignee"] = payload.assignee or STATE["people"][0]["initials"]
        changes.append(f"assigned to {task['assignee']}")
    if payload.blocked is not None and payload.blocked != task["blocked"]:
        task["blocked"] = payload.blocked
        task["severity"] = "HIGH" if payload.blocked else None
        changes.append("flagged as HIGH blocker" if payload.blocked else "blocker cleared")
    if payload.notes is not None:
        task["notes"] = payload.notes

    if changes:
        task["actor"] = "human"
        sync_board_to_store(get_store(), STATE)
        entry_type = "blocker" if (payload.blocked is True) else "progress"
        _append_memory(entry_type, "human", f"{task_id} ({task['title']}): {', '.join(changes)}")

    return {"task": task, "state": STATE}


@app.post("/api/team/auto-assign")
def auto_assign() -> dict[str, Any]:
    if not STATE["sprint"]["assigned"]:
        STATE["sprint"]["assigned"] = True
        STATE["sprint"]["fairness"] = 0.95
        _append_memory("decision", "human", "Auto-assigned F1–F5 between Joely & Hongyi via Decision 1; fairness 0.92 -> 0.95")
    return {"state": STATE}


@app.post("/api/team/override")
def add_override(payload: OverrideCreate) -> dict[str, Any]:
    item = {
        "initials": payload.initials.upper(),
        "title": payload.title.strip(),
        "reason": payload.reason.strip(),
        "time": _now_hhmm(),
    }
    STATE["overrides"].insert(0, item)
    _append_memory("override", "human", f"{item['title']}: {item['reason']}")
    return {"state": STATE}


@app.post("/api/meeting/flag")
def simulate_meeting_flag() -> dict[str, Any]:
    STATE["meeting"]["micOn"] = True
    STATE["meeting"]["interjecting"] = True
    interjection = {
        "speaker": "Scrummy",
        "text": "HIGH: SCR-6 (F2 Live Meeting) blocks SCR-8 Cloud Run demo. Hongyi, should we stub the WebSocket relay first?",
        "highlight": "agent",
    }
    if not any(line.get("highlight") == "agent" for line in STATE["meeting"]["transcript"]):
        STATE["meeting"]["transcript"].append(interjection)
    _append_memory("blocker", "meet", "HIGH flag: SCR-6 blocks SCR-8, Meeting Agent interjected")
    return {"state": STATE}


@app.post("/api/checker/approve")
def approve_target(payload: ApprovalRequest) -> dict[str, Any]:
    target = STATE["checker"]["targets"][payload.kind]
    if not target["approved"]:
        entry = _append_memory(
            "check",
            "human",
            f"Approved {target['label']} · sha256 {target['hash'][:8]}...",
        )
        target["approved"] = True
        target["approvedSeq"] = entry["seq"]
    return {"state": STATE}


if __name__ == "__main__":
    import uvicorn

    port = int(os.environ.get("PORT", "8080"))
    uvicorn.run("app.main:app", host="0.0.0.0", port=port, reload=False)
