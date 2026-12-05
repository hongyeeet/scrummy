"""Synthetic seed data for ScrumMaster Agent (1 project, 2 sprints, 3 members, 5 tasks)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.models import (
    Blocker,
    Member,
    MemoryAuthor,
    MemoryEntry,
    Project,
    ResolutionOption,
    Sprint,
    Task,
)
from app.store.memory_store import Store


def seed_if_empty(store: Store) -> None:
    if store.list("projects"):
        return

    now = datetime.now(timezone.utc)
    deadline = (now + timedelta(hours=4)).isoformat()

    project = Project(
        id="proj_justbuildlah",
        name="JustBuildLah — ScrumMaster Agent",
        type="hackathon",
        goal="Ship a Gemini 4 powered ScrumMaster Agent with live voice facilitation, MCP coding-agent integration, and shared memory on Cloud Run.",
        deadline=deadline,
        timezone="Asia/Singapore",
    )
    store.put("projects", project.id, project.model_dump())

    sprint1 = Sprint(
        id="spr_1",
        project_id=project.id,
        name="Sprint 1 — Core Platform & Voice Scrum Master",
        start=now.isoformat(),
        end=(now + timedelta(hours=2)).isoformat(),
        goal="Shared memory, Gemini 4 Live meeting room, live knowledge graph, and MCP server.",
    )
    sprint2 = Sprint(
        id="spr_2",
        project_id=project.id,
        name="Sprint 2 — Matching & Final Demo",
        start=(now + timedelta(hours=2)).isoformat(),
        end=deadline,
        goal="Team matching heatmap, Cloud Run deploy, and 3-min demo.",
    )
    store.put("sprints", sprint1.id, sprint1.model_dump())
    store.put("sprints", sprint2.id, sprint2.model_dump())

    members = [
        Member(
            id="mem_ben",
            name="Ben",
            skills=["python", "fastapi", "cloud-run", "mcp", "gemini-live", "websockets"],
            preferred_scope=["backend", "platform", "voice-agent", "mcp"],
            availability_min=240,
            notes="Owns Cloud Run deployment, shared memory, MCP server, and Gemini 4 Live voice pipeline.",
        ),
        Member(
            id="mem_sarah",
            name="Sarah",
            skills=["python", "gemini-api", "algorithms", "frontend", "react", "testing"],
            preferred_scope=["matching", "frontend", "evaluation"],
            availability_min=240,
            notes="Owns Decision 1 matching and UI components.",
        ),
        Member(
            id="mem_alex",
            name="Alex",
            skills=["ux", "svg", "css", "documentation", "demo", "qa"],
            preferred_scope=["ui", "knowledge-graph", "demo-script", "qa"],
            availability_min=180,
            notes="Focuses on knowledge graph visualization, demo script, and end-to-end QA.",
        ),
    ]
    for m in members:
        store.put("members", m.id, m.model_dump())

    tasks = [
        Task(
            id="task_memory",
            project_id=project.id,
            sprint_id=sprint1.id,
            title="Event-sourced Shared Memory & Store",
            description="Implement append-only MemoryEntry store with optimistic concurrency and JSON snapshot.",
            owner_id="mem_ben",
            status="done",
            estimate_min=30,
            actual_min=25,
            deps=[],
            required_skills=["python", "fastapi"],
            done_criteria=[
                "Append-only memory writes increment version",
                "Stale base_version raises conflict and merges cleanly",
                "Snapshot persists across restarts",
            ],
            created_by="planner",
        ),
        Task(
            id="task_live_voice",
            project_id=project.id,
            sprint_id=sprint1.id,
            title="Gemini 4 Live Voice Scrum Master",
            description="Stream browser audio to gemini-4-live with silent-by-default interjection gate and speaker memory.",
            owner_id="mem_ben",
            status="in_progress",
            estimate_min=45,
            deps=["task_memory"],
            required_skills=["gemini-live", "websockets", "python"],
            done_criteria=[
                "Identifies speakers from self-intro like 'This is Ben speaking'",
                "Stays silent unless addressed or CRITICAL flag p>=0.90",
                "Answers backlog questions via read-only tools in <=15s",
            ],
            created_by="planner",
        ),
        Task(
            id="task_mcp",
            project_id=project.id,
            sprint_id=sprint1.id,
            title="Authenticated MCP Server at /mcp",
            description="Expose streamable HTTP FastMCP tools and resources protected by Bearer MCP_TOKEN.",
            owner_id="mem_ben",
            status="todo",
            estimate_min=35,
            deps=["task_memory"],
            required_skills=["mcp", "fastapi", "python"],
            done_criteria=[
                "Unauthenticated requests return HTTP 401",
                "Coding agent can claim_task, report_progress, flag_blocker",
                "Dependency cycles are rejected",
            ],
            created_by="planner",
        ),
        Task(
            id="task_matching",
            project_id=project.id,
            sprint_id=sprint2.id,
            title="Decision 1 Team Matching & Fairness",
            description="Score member-task fit with gemini-decision-1 and balance workload within ratio <=1.25.",
            owner_id="mem_sarah",
            status="in_progress",
            estimate_min=40,
            deps=["task_memory"],
            required_skills=["gemini-api", "algorithms"],
            done_criteria=[
                "Fit heatmap renders for all members and tasks",
                "Workload evenness ratio <= 1.25 on seed data",
                "Human overrides are logged as decisions in memory",
            ],
            created_by="planner",
        ),
        Task(
            id="task_deploy_demo",
            project_id=project.id,
            sprint_id=sprint2.id,
            title="Cloud Run Deploy & 3-Min Demo Video",
            description="Deploy container with Secret Manager to asia-southeast1 and record 6-beat demo video.",
            owner_id="mem_alex",
            status="todo",
            estimate_min=35,
            deps=["task_live_voice", "task_mcp"],
            required_skills=["cloud-run", "demo", "qa"],
            done_criteria=[
                "Live Cloud Run /healthz returns 200",
                "Public GitHub repo has README and MIT LICENSE",
            ],
            created_by="planner",
        ),
    ]
    for t in tasks:
        store.put("tasks", t.id, t.model_dump())

    # Seed one realistic blocker so the Live Scrum Master has immediate rich context to trace
    blocker = Blocker(
        id="blk_seed_1",
        task_id="task_deploy_demo",
        blocked_by_task_id="task_live_voice",
        severity="HIGH",
        description="Final Cloud Run demo recording waits on Gemini 4 Live voice pipeline and MCP server completion.",
        resolution_options=[
            ResolutionOption(
                action="parallel_prep",
                description="Draft demo script while Ben finishes Live WebSocket.",
                estimated_min_saved=20,
            ),
            ResolutionOption(
                action="transcript_fallback",
                description="Record transcript-mode fallback clip first as insurance.",
                estimated_min_saved=15,
            ),
        ],
    )
    store.put("blockers", blocker.id, blocker.model_dump())

    # Initial memory entries (provenance-tracked)
    seed_entries = [
        MemoryEntry(
            type="decision",
            text="Use Gemini 4 Live (gemini-4-live) for speech-to-speech, Gemini Decision 1 for calibrated flag detection, and Gemini 4 Argon for reasoning.",
            structured={"category": "architecture", "models": ["gemini-4-live", "gemini-decision-1", "gemini-4-argon"]},
            refs=[project.id, "task_live_voice"],
            author=MemoryAuthor(kind="human", name="Ben"),
            source="seed",
        ),
        MemoryEntry(
            type="decision",
            text="Use in-memory + JSON snapshot store on Cloud Run (min=1, max=1) with Secret Manager for GEMINI_API_KEY and MCP_TOKEN.",
            structured={"category": "platform"},
            refs=[project.id, "task_deploy_demo"],
            author=MemoryAuthor(kind="human", name="Ben"),
            source="seed",
        ),
        MemoryEntry(
            type="blocker",
            text=blocker.description,
            structured={"blocker_id": blocker.id, "task_id": blocker.task_id, "blocked_by_task_id": blocker.blocked_by_task_id, "severity": blocker.severity},
            refs=[blocker.id, blocker.task_id, "task_live_voice"],
            author=MemoryAuthor(kind="agent", name="planner"),
            source="seed",
        ),
    ]
    for e in seed_entries:
        store.append_memory(e.model_dump())
