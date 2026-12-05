"""Shared workspace state and synchronization helpers between UI STATE and Store/SharedMemory."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from app.memory import SharedMemory
from app.models import Member, Project, Sprint, Task
from app.store import get_store

MEMBER_COLORS = [
    "#3B82F6",  # Blue
    "#8B5CF6",  # Violet
    "#14B8A6",  # Teal
    "#E5930B",  # Amber
    "#30A46C",  # Green
    "#EC4899",  # Pink
]

DEFAULT_COL_PROGRESS = {
    "todo": 10,
    "in_progress": 50,
    "review": 85,
    "done": 100,
}


def now_hhmm() -> str:
    return datetime.now().strftime("%H:%M")


def make_initials(name: str, existing: set[str] | None = None) -> str:
    parts = [p for p in name.strip().split() if p]
    if len(parts) >= 2:
        cand = (parts[0][0] + parts[-1][0]).upper()
    elif parts:
        cand = parts[0][:2].upper()
    else:
        cand = "TM"
    if existing and cand in existing:
        for i in range(2, 10):
            alt = f"{cand[0]}{i}"
            if alt not in existing:
                return alt
    return cand


def initial_state() -> dict[str, Any]:
    return {
        "hasStarted": False,
        "chat": [],
        "documents": [],
        "sprint": {
            "name": "Scrummy Build",
            "goal": "Ship a Gemini 4 powered ScrumMaster Agent with live standup facilitation, MCP coding-agent integration, and shared project memory.",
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
                    "Shared memory store (F4.2) is in review and unblocks F2.1 and F3.2. "
                    "Gemini Live audio relay (F2.1) is flagged HIGH."
                ),
            },
        },
        "seq": 1042,
        "people": [
            {
                "name": "Joely",
                "initials": "JL",
                "role": "",
                "bio": "",
                "resumeFilename": None,
                "resumeText": "",
                "resumeChars": 0,
                "skills": ["Frontend", "Decision 1", "UI/UX"],
                "focusAreas": [],
                "aiSummary": "",
                "strengths": [],
                "analyzed": False,
                "maxPoints": 26,
                "lockedPoints": 0,
                "todoPoints": 0,
                "assignedPoints": 0,
                "capacity": 72,
                "color": "#3B82F6",
            },
            {
                "name": "Hongyi",
                "initials": "HY",
                "role": "",
                "bio": "",
                "resumeFilename": None,
                "resumeText": "",
                "resumeChars": 0,
                "skills": ["Live API", "MCP", "Memory"],
                "focusAreas": [],
                "aiSummary": "",
                "strengths": [],
                "analyzed": False,
                "maxPoints": 28,
                "lockedPoints": 0,
                "todoPoints": 0,
                "assignedPoints": 0,
                "capacity": 84,
                "color": "#8B5CF6",
            },
        ],
        "lastAssignmentPlan": None,
        "fitMatrix": {},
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
                "notes": "Expose claim_task, report_progress, and flag_blocker MCP tools so coding agents update board progress automatically.",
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
                "dependsOn": ["F1.2", "F2.2", "F3.2"],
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
                "actor": "mcp",
                "blocked": False,
                "severity": None,
                "points": 5,
                "progress": 90,
                "dependsOn": ["F4.1"],
                "blocks": ["F2.1", "F3.2"],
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
                "notes": "Signal Lanes UI with percentage board, drag-and-drop Kanban, inline assignee switcher, and dependency hover.",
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
            {"initials": "JL", "title": "Assigned F1 Matching & Frontend to Joely", "reason": "Keeps Decision 1 scoring and Signal Lanes UI together", "time": "09:30"},
            {"initials": "HY", "title": "Grouped F2, F3 & F4 under Hongyi", "reason": "Shared Memory, MCP, and Live Meeting share the same backend store", "time": "09:10"},
        ],
        "meeting": {
            "micOn": True,
            "interjecting": False,
            "transcript": [
                {"speaker": "Joely", "text": "Signal Lanes frontend is done and I'm wiring F1 candidate screening next.", "highlight": None},
                {"speaker": "Hongyi", "text": "Shared memory store F4.2 is in review, and F2 live audio needs the WebSocket relay finished.", "highlight": "crit"},
                {"speaker": "Joely", "text": "Let's freeze features by Friday so we have time for Cloud Run deploy and demo prep.", "highlight": "acc"},
                {"speaker": "Hongyi", "text": "F3 MCP and F2 Meeting both depend on F4.2 landing first.", "highlight": "warn"},
            ],
            "detected": [
                {"category": "Decisions", "color": "acc", "text": "Feature freeze Fri 11 Dec for Cloud Run deploy"},
                {"category": "Deadlines", "color": "me", "text": "Fri 11 Dec · Scrummy Cloud Run demo"},
                {"category": "Dependencies", "color": "warn", "text": "F2.1 and F3.2 wait on F4.2"},
                {"category": "Blockers", "color": "crit", "text": "Live audio WebSocket relay for F2.1 (HIGH)"},
            ],
        },
        "memory": [
            {"seq": 1042, "type": "decision", "actor": "meet", "text": "Feature freeze on Fri 11 Dec for Cloud Run demo (F0.3)", "time": "10:14"},
            {"seq": 1041, "type": "blocker", "actor": "meet", "text": "F2.1 blocked: Gemini Live WebSocket audio relay pending (HIGH)", "time": "10:12"},
            {"seq": 1040, "type": "progress", "actor": "mcp", "text": "claude-1 reported F3.1 (/mcp + Bearer auth) at 70%", "time": "10:05"},
            {"seq": 1039, "type": "override", "actor": "human", "text": "Joely took F1 + Frontend; Hongyi took F2 + F3 + F4", "time": "09:30"},
            {"seq": 1038, "type": "progress", "actor": "human", "text": "Joely completed F0.2 Signal Lanes frontend SPA (100%)", "time": "09:22"},
            {"seq": 1037, "type": "decision", "actor": "human", "text": "F4.1 MemoryEntry schema locked as source of truth", "time": "09:02"},
        ],
        "agents": [
            {"id": "claude-1", "client": "Claude Code", "task": "F3.1", "heartbeat": "4s", "status": "ok"},
            {"id": "codex-2", "client": "Codex CLI", "task": "F1.1", "heartbeat": "12s", "status": "ok"},
            {"id": "cursor-3", "client": "Cursor", "task": "F2.1", "heartbeat": "2m", "status": "warn"},
        ],
        "toolCalls": [
            {"time": "10:05", "tool": "report_progress", "agent": "claude-1", "detail": "F3.1 · 70%"},
            {"time": "09:58", "tool": "flag_blocker", "agent": "cursor-3", "detail": "F2.1 · Live audio WS"},
            {"time": "09:22", "tool": "claim_task", "agent": "codex-2", "detail": "F1.1 · Fit scoring"},
        ],
    }


STATE: dict[str, Any] = initial_state()


def append_memory(
    entry_type: str,
    actor: str,
    text: str,
    source: str = "ui:board",
    refs: list[str] | None = None,
    structured: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Append an entry to UI STATE['memory'] and mirror to F4+ SharedMemory."""
    STATE["seq"] += 1
    entry = {
        "seq": STATE["seq"],
        "type": entry_type,
        "actor": actor,
        "text": text,
        "time": now_hhmm(),
    }
    STATE["memory"].insert(0, entry)
    mem_entry_id = None
    try:
        mem_type_map = {
            "decision": "decision",
            "blocker": "blocker",
            "progress": "task_event",
            "override": "decision",
            "fact": "fact",
            "profile": "profile",
        }
        saved = SharedMemory(get_store()).append(
            entry_type=mem_type_map.get(entry_type, "fact"),
            text=text,
            author_kind="human" if actor == "human" else "agent",
            author_name=actor,
            source=source,
            refs=refs or [],
            structured=structured or {},
            check_contradictions=entry_type in ("decision", "fact"),
        )
        mem_entry_id = saved.id
    except Exception:
        pass
    entry["memory_entry_id"] = mem_entry_id
    return entry


def recompute_blocks() -> None:
    """Keep each task's `blocks` list synchronized with all tasks' `dependsOn` lists."""
    by_id = {t["id"]: t for t in STATE["tasks"]}
    for t in STATE["tasks"]:
        t["dependsOn"] = [d for d in t.get("dependsOn", []) if d in by_id and d != t["id"]]
        t["blocks"] = []
    for t in STATE["tasks"]:
        for dep_id in t["dependsOn"]:
            if t["id"] not in by_id[dep_id]["blocks"]:
                by_id[dep_id]["blocks"].append(t["id"])


def ensure_person_f1_fields(person: dict[str, Any]) -> dict[str, Any]:
    """Ensure every teammate dict has all Feature 1 profiling & workload fields."""
    person.setdefault("role", "")
    person.setdefault("bio", "")
    person.setdefault("resumeFilename", None)
    person.setdefault("resumeText", "")
    person.setdefault("resumeChars", 0)
    person.setdefault("skills", [])
    person.setdefault("focusAreas", [])
    person.setdefault("aiSummary", "")
    person.setdefault("strengths", [])
    person.setdefault("analyzed", False)
    person.setdefault("profileEngine", None)
    person.setdefault("maxPoints", 26)
    person.setdefault("lockedPoints", 0)
    person.setdefault("todoPoints", 0)
    person.setdefault("assignedPoints", 0)
    person.setdefault("capacity", 0)
    return person


def rebuild_fit_matrix(reanalyze_profiles: bool = False) -> None:
    """Rebuild Team Matching workloads, fairness, and F1 fitMatrix from current people & To-do tasks."""
    from app.feature1 import (
        analyze_teammate_profile,
        compute_todo_fit_matrix,
        recalculate_workloads_and_fairness,
    )

    for person in STATE.get("people", []):
        ensure_person_f1_fields(person)
        if reanalyze_profiles:
            analyze_teammate_profile(person)

    STATE["sprint"]["fairness"] = recalculate_workloads_and_fairness(
        STATE.get("people", []), STATE.get("tasks", [])
    )
    STATE["fitMatrix"] = compute_todo_fit_matrix(
        STATE.get("people", []), STATE.get("tasks", [])
    )


def next_task_id(prefix: str = "T") -> str:
    """Generate the next sequential task ID like T-1, T-2, ... or F6.1."""
    nums = []
    for t in STATE["tasks"]:
        tid = str(t.get("id", ""))
        if tid.startswith(f"{prefix}-") and tid.split("-", 1)[1].isdigit():
            nums.append(int(tid.split("-", 1)[1]))
        elif tid.startswith(f"{prefix}.") and tid.split(".", 1)[1].isdigit():
            nums.append(int(tid.split(".", 1)[1]))
    nxt = (max(nums) + 1) if nums else 1
    sep = "." if prefix.startswith("F") else "-"
    return f"{prefix}{sep}{nxt}"


def sync_state_to_store(replace_workspace: bool = False) -> None:
    """Sync UI STATE (sprint, people, tasks) into Store so Meeting Room & SharedMemory stay aligned."""
    store = get_store()
    now = datetime.now(timezone.utc)
    proj_id = "proj_active"
    spr_id = "spr_active"

    if replace_workspace:
        for col in ("projects", "sprints", "members", "tasks"):
            for item in list(store.list(col)):
                store.delete(col, item["id"])

    existing_projects = store.list("projects")
    if existing_projects and not replace_workspace:
        proj_id = existing_projects[0]["id"]
    existing_sprints = store.list("sprints")
    if existing_sprints and not replace_workspace:
        spr_id = existing_sprints[0]["id"]

    sprint_meta = STATE["sprint"]
    project = Project(
        id=proj_id,
        name=sprint_meta.get("name", "Scrummy Project"),
        type="sprint",
        goal=sprint_meta.get("goal", sprint_meta.get("name", "")),
        deadline=sprint_meta.get("ends") or (now + timedelta(days=7)).isoformat(),
    )
    store.put("projects", project.id, project.model_dump())

    sprint = Sprint(
        id=spr_id,
        project_id=proj_id,
        name=sprint_meta.get("name", "Active Sprint"),
        start=now.isoformat(),
        end=sprint_meta.get("ends") or (now + timedelta(days=7)).isoformat(),
        goal=sprint_meta.get("goal", ""),
    )
    store.put("sprints", sprint.id, sprint.model_dump())

    initials_to_member_id: dict[str, str] = {}
    for p in STATE.get("people", []):
        mid = f"mem_{p['initials'].lower()}"
        initials_to_member_id[p["initials"]] = mid
        member = Member(
            id=mid,
            name=p["name"],
            skills=p.get("skills", []),
            availability_min=int(p.get("capacity", 80) * 3),
            notes=f"Initials: {p['initials']}",
        )
        store.put("members", member.id, member.model_dump())

    col_to_status = {
        "todo": "todo",
        "in_progress": "in_progress",
        "review": "review",
        "done": "done",
    }
    for t in STATE.get("tasks", []):
        status = "blocked" if t.get("blocked") else col_to_status.get(t.get("column", "todo"), "todo")
        task_obj = Task(
            id=t["id"],
            project_id=proj_id,
            sprint_id=spr_id,
            title=t["title"],
            description=t.get("notes", ""),
            owner_id=initials_to_member_id.get(t.get("assignee", "")),
            status=status,  # type: ignore[arg-type]
            estimate_min=int(t.get("points", 3)) * 15,
            deps=list(t.get("dependsOn", [])),
            created_by="planner" if t.get("actor") != "human" else "human",
        )
        store.put("tasks", task_obj.id, task_obj.model_dump())
