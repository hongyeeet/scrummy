"""Unified project seed & board-to-store sync for Scrummy (Joely & Hongyi + live board tasks)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from app.models import (
    Blocker,
    Member,
    MemoryAuthor,
    MemoryEntry,
    Project,
    ResolutionOption,
    Rule,
    RulePack,
    Sprint,
    Task,
)
from app.store.memory_store import Store

_INITIALS_TO_MEMBER_ID = {
    "JL": "mem_joely",
    "HY": "mem_hongyi",
}


def _default_people() -> list[dict[str, Any]]:
    return [
        {"name": "Joely", "initials": "JL", "skills": ["Frontend", "Decision 1", "Checker"], "capacity": 72},
        {"name": "Hongyi", "initials": "HY", "skills": ["Live API", "MCP", "Memory"], "capacity": 84},
    ]


def _default_tasks() -> list[dict[str, Any]]:
    return [
        {"id": "F0.1", "title": "Core FastAPI scaffold & /healthz", "column": "done", "assignee": "HY", "blocked": False, "points": 2, "dependsOn": [], "notes": "Cloud Run binding and /healthz."},
        {"id": "F0.2", "title": "Signal Lanes UI shell", "column": "done", "assignee": "JL", "blocked": False, "points": 3, "dependsOn": ["F0.1"], "notes": "Modern Signal Lanes frontend."},
        {"id": "F4.1", "title": "MemoryEntry schema & store", "column": "done", "assignee": "HY", "blocked": False, "points": 3, "dependsOn": ["F0.1"], "notes": "Event-sourced memory schema."},
        {"id": "F4.2", "title": "Shared memory store & Argon digests", "column": "review", "assignee": "HY", "blocked": False, "points": 5, "dependsOn": ["F4.1"], "notes": "Semantic recall, ontology graph, and Argon digests."},
        {"id": "F1.1", "title": "Team fit-scoring (Decision 1)", "column": "in_progress", "assignee": "JL", "blocked": False, "points": 5, "dependsOn": ["F4.1"], "notes": "Calibrated fit scores per task using Gemini Decision 1."},
        {"id": "F1.2", "title": "Even workload balancing & override UI", "column": "todo", "assignee": "JL", "blocked": False, "points": 3, "dependsOn": ["F0.2", "F1.1"], "notes": "Balance assignments evenly and log overrides."},
        {"id": "F2.1", "title": "Gemini Live audio WebSocket relay", "column": "in_progress", "assignee": "HY", "blocked": True, "severity": "HIGH", "points": 8, "dependsOn": ["F4.2"], "notes": "Stream mic audio over WebSocket to Gemini 4 Live."},
        {"id": "F2.2", "title": "Silent-mode meeting flags & interjection", "column": "todo", "assignee": "HY", "blocked": False, "points": 5, "dependsOn": ["F0.2", "F2.1"], "notes": "Detect deadlines, dependencies, blockers, decisions."},
        {"id": "F3.1", "title": "MCP server (/mcp) + Bearer auth", "column": "in_progress", "assignee": "HY", "blocked": False, "points": 5, "dependsOn": ["F0.1", "F4.1"], "notes": "Streamable HTTP FastMCP at /mcp."},
        {"id": "F3.2", "title": "MCP task progress & blocker tools", "column": "todo", "assignee": "HY", "blocked": False, "points": 3, "dependsOn": ["F3.1", "F4.2"], "notes": "claim_task, report_progress, flag_blocker, request_check."},
        {"id": "F5.1", "title": "Rule-pack checker (3 reviewer lenses)", "column": "todo", "assignee": "JL", "blocked": False, "points": 5, "dependsOn": ["F4.2"], "notes": "LITERAL, STRICT, SKEPTIC pass/fail checker."},
        {"id": "F5.2", "title": "Hash-verified DoD approval gate", "column": "todo", "assignee": "JL", "blocked": False, "points": 3, "dependsOn": ["F5.1"], "notes": "sha256 digest approval gate in memory."},
        {"id": "F0.3", "title": "Cloud Run deploy & E2E demo", "column": "todo", "assignee": "JL", "blocked": False, "points": 2, "dependsOn": ["F1.2", "F2.2", "F3.2", "F5.2"], "notes": "Deploy to Cloud Run (asia-southeast1) and demo."},
    ]


def _seed_rule_packs(store: Store) -> None:
    if store.list("rule_packs"):
        return
    packs = [
        RulePack(
            id="pack_a_demo",
            name="Pack A — Demo Script",
            rules=[
                Rule(id="R1", text="Within the first 25 words it says who it is for and what they get.", severity="must", method="llm"),
                Rule(id="R2", text="It shows one primary workflow end to end.", severity="must", method="llm"),
                Rule(id="R3", text="It states where Gemini helps (names the Gemini models used).", severity="must", method="llm"),
                Rule(id="R4", text="Maximum 450 words (about 3 minutes spoken).", severity="must", method="deterministic", params={"word_count_max": 450}),
                Rule(id="R5", text="Contains no API keys or tokens.", severity="must", method="deterministic", params={"regex_forbidden": r"(AIza[0-9A-Za-z\-_]{35}|sk-[0-9A-Za-z]{20,})"}),
                Rule(id="R6", text="It shows a coding agent updating the project over MCP.", severity="should", method="llm"),
                Rule(id="R7", text="It ends with a clear close.", severity="should", method="llm"),
            ],
        ),
        RulePack(
            id="pack_b_readme",
            name="Pack B — README",
            rules=[
                Rule(id="R1", text="Explains what the project is and who it is for.", severity="must", method="llm"),
                Rule(id="R2", text="Has run and deploy instructions.", severity="must", method="llm"),
                Rule(id="R3", text="Describes the architecture.", severity="must", method="llm"),
                Rule(id="R4", text="Explains how to connect a coding agent to the MCP server.", severity="must", method="llm"),
                Rule(id="R5", text="Contains no API keys or tokens.", severity="must", method="deterministic", params={"regex_forbidden": r"(AIza[0-9A-Za-z\-_]{35}|sk-[0-9A-Za-z]{20,})"}),
                Rule(id="R6", text="Mentions a LICENSE.", severity="should", method="deterministic", params={"contains_phrases": ["LICENSE"]}),
            ],
        ),
        RulePack(
            id="pack_c_release",
            name="Pack C — Release Readiness",
            rules=[
                Rule(id="R1", text="Live Cloud Run URL returns 200 on /healthz.", severity="must", method="deterministic", params={"url_reachable": "/healthz"}),
                Rule(id="R2", text="Repository includes LICENSE and README.md.", severity="must", method="deterministic", params={"file_exists": ["LICENSE", "README.md"]}),
                Rule(id="R3", text="No secrets in provided files.", severity="must", method="deterministic", params={"regex_forbidden": r"(AIza[0-9A-Za-z\-_]{35}|sk-[0-9A-Za-z]{20,})"}),
                Rule(id="R4", text="Uses only code, data, and assets we have rights to.", severity="must", method="attest"),
                Rule(id="R5", text="The app uses Gemini models for all AI features.", severity="must", method="llm"),
            ],
        ),
    ]
    for p in packs:
        store.put("rule_packs", p.id, p.model_dump())


def sync_board_to_store(store: Store, state: dict[str, Any] | None = None) -> None:
    """Keep MemorySnapshotStore 100% synced with the live Project Home people & tasks."""
    now = datetime.now(timezone.utc)
    deadline = (now + timedelta(hours=4)).isoformat()

    sprint_name = (state or {}).get("sprint", {}).get("name", "Scrummy Build")
    project = Project(
        id="proj_scrummy",
        name=sprint_name,
        type="hackathon",
        goal="Build Scrummy — an AI-native ScrumMaster Agent powered by Gemini 4 Live, Decision 1, Gemini 4 Argon, MCP, and Semantic/Ontology Shared Memory on Cloud Run.",
        deadline=deadline,
        timezone="Asia/Singapore",
    )
    store.put("projects", project.id, project.model_dump())

    if not store.list("sprints"):
        sprint = Sprint(
            id="spr_1",
            project_id=project.id,
            name=sprint_name,
            start=now.isoformat(),
            end=deadline,
            goal="Deliver F1–F5 end-to-end with live voice facilitation, MCP, and Cloud Run deploy.",
        )
        store.put("sprints", sprint.id, sprint.model_dump())

    people = (state or {}).get("people") or _default_people()
    initials_map: dict[str, str] = {}
    for p in people:
        initials = (p.get("initials") or p["name"][:2]).upper()
        mid = _INITIALS_TO_MEMBER_ID.get(initials, f"mem_{p['name'].lower()}")
        initials_map[initials] = mid
        member = Member(
            id=mid,
            name=p["name"],
            skills=p.get("skills", []),
            preferred_scope=[s.lower() for s in p.get("skills", [])],
            availability_min=int(p.get("capacity", 80) * 3),
            notes=f"{p['name']} ({initials}) — skills: {', '.join(p.get('skills', []))}",
        )
        store.put("members", member.id, member.model_dump())

    raw_tasks = (state or {}).get("tasks") or _default_tasks()
    for t in raw_tasks:
        assignee_init = (t.get("assignee") or "").upper()
        owner_id = initials_map.get(assignee_init)
        status = "blocked" if t.get("blocked") else t.get("column", "todo")
        if status not in ("todo", "in_progress", "blocked", "review", "done"):
            status = "todo"
        task_obj = Task(
            id=t["id"],
            project_id=project.id,
            sprint_id="spr_1",
            title=t["title"],
            description=t.get("notes", ""),
            owner_id=owner_id,
            status=status,  # type: ignore[arg-type]
            estimate_min=int(t.get("points", 3) * 10),
            deps=list(t.get("dependsOn", [])),
            created_by="human",
        )
        store.put("tasks", task_obj.id, task_obj.model_dump())

        if t.get("blocked"):
            blk_id = f"blk_{t['id']}"
            if not store.get("blockers", blk_id):
                dep_id = (t.get("dependsOn") or [None])[0]
                blocker = Blocker(
                    id=blk_id,
                    task_id=t["id"],
                    blocked_by_task_id=dep_id,
                    severity=t.get("severity") or "HIGH",  # type: ignore[arg-type]
                    description=f"{t['id']} ({t['title']}) is flagged blocked" + (f" waiting on {dep_id}" if dep_id else ""),
                    resolution_options=[
                        ResolutionOption(action="pair_unblock", description=f"Pair Joely & Hongyi to unblock {t['id']}.", estimated_min_saved=20),
                        ResolutionOption(action="stub_interface", description="Use interface contract so downstream tasks proceed in parallel.", estimated_min_saved=15),
                    ],
                )
                store.put("blockers", blk_id, blocker.model_dump())

    _seed_rule_packs(store)

    if not store.list_memory():
        seed_entries = [
            MemoryEntry(
                type="decision",
                text="Use Gemini 4 Live (gemini-4-live) for speech-to-speech, Gemini Decision 1 for calibrated flag detection, and Gemini 4 Argon for reasoning.",
                structured={"category": "architecture", "models": ["gemini-4-live", "gemini-decision-1", "gemini-4-argon"]},
                refs=[project.id, "F2.1", "F2.2"],
                author=MemoryAuthor(kind="human", name="Hongyi"),
                source="seed",
            ),
            MemoryEntry(
                type="decision",
                text="Use Signal Lanes UI with in-memory + JSON snapshot store on Cloud Run (min=1, max=1) and Secret Manager for GEMINI_API_KEY and MCP_TOKEN.",
                structured={"category": "platform"},
                refs=[project.id, "F0.2", "F0.3"],
                author=MemoryAuthor(kind="human", name="Joely"),
                source="seed",
            ),
            MemoryEntry(
                type="blocker",
                text="F2.1 (Gemini Live audio WebSocket relay) is flagged HIGH waiting on F4.2 (Shared memory store & Argon digests).",
                structured={"blocker_id": "blk_F2.1", "task_id": "F2.1", "blocked_by_task_id": "F4.2", "severity": "HIGH"},
                refs=["blk_F2.1", "F2.1", "F4.2"],
                author=MemoryAuthor(kind="agent", name="scrum-master"),
                source="seed",
            ),
        ]
        for e in seed_entries:
            store.append_memory(e.model_dump())


def seed_if_empty(store: Store) -> None:
    if not store.list("projects"):
        sync_board_to_store(store, None)
