"""F3 — Hardened Streamable HTTP MCP Server for External AI Agents.

Exposes ScrumMaster Agent's shared memory, board discovery contract, and guarded
task-execution tools over Streamable HTTP (/mcp) with Bearer-token authentication,
mandatory caller identity (owner_name + agent_name), anti-premature-done guardrails,
and immutable audit logging.
"""

from __future__ import annotations

import contextvars
import hmac
import json
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from app.config import get_settings
from app.memory import SharedMemory
from app.store import get_store
from app.tools import BOARD_INTERACTION_CONTRACT, ProjectTools

# Request-scoped caller identity extracted from HTTP headers (X-Agent-Owner / X-Agent-Name)
_ctx_agent_name: contextvars.ContextVar[str] = contextvars.ContextVar("mcp_agent_name", default="")
_ctx_owner_name: contextvars.ContextVar[str] = contextvars.ContextVar("mcp_owner_name", default="")

MCP_SERVER_INSTRUCTIONS = (
    "You are connected to ScrumMaster Agent's live project board and event-sourced Shared Memory. "
    "1) Start by calling ping() or reading scrummaster://guide and scrummaster://context to learn the current memory_version and board rules. "
    "2) Every write tool requires BOTH owner_name (the human teammate whose AI you are) AND agent_name (your AI harness name), plus a non-empty reason/summary. "
    "3) You CANNOT mark any task 'done'. To complete a task, attach concrete evidence (commit, test_output, file, or url) and call request_check(), which verifies done_criteria and moves the task to 'review' for human approval. "
    "4) Pass expected_memory_version on writes to avoid stale-context overwrites, or dry_run=true to preview diffs safely. "
    "5) Every write and every blocked attempt is permanently recorded in the AI Audit Log."
)

mcp_server = FastMCP(
    name="scrummaster-agent",
    instructions=MCP_SERVER_INSTRUCTIONS,
    streamable_http_path="/",
    stateless_http=True,
    json_response=True,
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
)


def _tools() -> ProjectTools:
    store = get_store()
    memory = SharedMemory(store)
    return ProjectTools(store, memory)


def _resolve_identity(agent_name: str = "", owner_name: str = "") -> tuple[str, str]:
    resolved_agent = (agent_name or "").strip() or _ctx_agent_name.get("").strip()
    resolved_owner = (owner_name or "").strip() or _ctx_owner_name.get("").strip()
    return resolved_agent, resolved_owner


# ---------------------------------------------------------------------------
# MCP DISCOVERY & READ TOOLS
# ---------------------------------------------------------------------------


@mcp_server.tool(
    name="ping",
    description=(
        "Ping the ScrumMaster Agent harness to verify connectivity, retrieve the current memory_version, "
        "see your recognized identity (owner_name + owned tasks), and read the full Board Interaction Contract "
        "(allowed transitions, evidence rules, and forbidden actions)."
    ),
)
def ping(agent_name: str = "", owner_name: str = "") -> dict[str, Any]:
    a, o = _resolve_identity(agent_name, owner_name)
    return _tools().ping_harness(agent_name=a or "external-agent", owner_name=o)


@mcp_server.tool(
    name="get_context",
    description=(
        "Read the current Shared Project Memory snapshot: project goal, deadline, memory_version, "
        "latest digest, active decisions, open blockers, and critical path."
    ),
)
def get_context(caller_name: str = "") -> dict[str, Any]:
    a, o = _resolve_identity("", caller_name)
    tools = _tools()
    if a or o:
        tools._touch_connected_agent(o or "unidentified", a or "external-agent", "get_context")
    return tools.get_context(caller_name=o or None)


@mcp_server.tool(
    name="get_task_brief",
    description=(
        "Read the full execution brief for a task (by task_id or title substring): description, status, "
        "done_criteria, attached evidence, verification status, upstream/downstream dependencies, "
        "open blockers, relevant recalled memory, and allowed_next_actions."
    ),
)
def get_task_brief(task_id_or_title: str) -> dict[str, Any]:
    a, o = _resolve_identity()
    tools = _tools()
    if a or o:
        tools._touch_connected_agent(o or "unidentified", a or "external-agent", "get_task_brief")
    return tools.get_task_brief(task_id_or_title)


@mcp_server.tool(
    name="get_backlog_status",
    description="Read the full project board grouped by status (todo, in_progress, blocked, review, done) plus critical path and deadline slack.",
)
def get_backlog_status() -> dict[str, Any]:
    a, o = _resolve_identity()
    tools = _tools()
    if a or o:
        tools._touch_connected_agent(o or "unidentified", a or "external-agent", "get_backlog_status")
    return tools.get_backlog_status()


@mcp_server.tool(
    name="get_blockers",
    description="List all currently open blockers across the project, including severity and upstream task owners.",
)
def get_blockers() -> list[dict[str, Any]]:
    return _tools().get_blockers()


@mcp_server.tool(
    name="get_decisions",
    description="List active (non-superseded) project decisions from Shared Project Memory.",
)
def get_decisions(limit: int = 15) -> list[dict[str, Any]]:
    return _tools().get_decisions(limit=limit)


@mcp_server.tool(
    name="recall_memory",
    description="Semantically search Shared Project Memory (facts, decisions, task events, blockers, meeting notes) for relevant context.",
)
def recall_memory(query: str, top_k: int = 6) -> dict[str, Any]:
    return _tools().recall_memory(query=query, top_k=top_k)


@mcp_server.tool(
    name="query_ontology",
    description="Query the 1-hop typed ontology graph around any member, task, decision, blocker, or artifact.",
)
def query_ontology(entity_name: str) -> dict[str, Any]:
    return _tools().query_ontology(entity_name=entity_name)


# ---------------------------------------------------------------------------
# MCP GUARDED WRITE TOOLS (ALL REQUIRE IDENTITY, REASON & AUDIT LOGGING)
# ---------------------------------------------------------------------------


@mcp_server.tool(
    name="claim_task",
    description=(
        "Claim a 'todo' task to begin working on it (transitions todo -> in_progress). "
        "Requires owner_name (human owner) and agent_name (or X-Agent-Owner / X-Agent-Name headers) and a reason. "
        "Cannot steal an in_progress task already claimed by another owner."
    ),
)
def claim_task(
    task_id: str,
    reason: str,
    agent_name: str = "",
    owner_name: str = "",
    expected_memory_version: int | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    a, o = _resolve_identity(agent_name, owner_name)
    return _tools().mcp_claim_task(
        task_id=task_id,
        agent_name=a,
        owner_name=o,
        reason=reason,
        expected_memory_version=expected_memory_version,
        dry_run=dry_run,
    )


@mcp_server.tool(
    name="report_progress",
    description=(
        "Report implementation progress and attach evidence (commit, test_output, file, url, note) to a task. "
        "Optional status may ONLY be 'in_progress' or 'blocked'. "
        "Setting status='done' or status='review' is FORBIDDEN here — call request_check() with concrete evidence to submit for human review."
    ),
)
def report_progress(
    task_id: str,
    summary: str,
    evidence: list[dict[str, str]] | None = None,
    status: str | None = None,
    actual_min: int | None = None,
    agent_name: str = "",
    owner_name: str = "",
    expected_memory_version: int | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    a, o = _resolve_identity(agent_name, owner_name)
    return _tools().mcp_report_progress(
        task_id=task_id,
        summary=summary,
        evidence=evidence,
        status=status,
        actual_min=actual_min,
        agent_name=a,
        owner_name=o,
        expected_memory_version=expected_memory_version,
        dry_run=dry_run,
    )


@mcp_server.tool(
    name="request_check",
    description=(
        "Submit a task for verification and human approval. "
        "Requires at least one concrete evidence item (type in: commit, test_output, file, url). "
        "Evaluates evidence against done_criteria and moves the task to 'review' — NEVER 'done'. "
        "Only a human reviewer can approve 'review -> done'."
    ),
)
def request_check(
    task_id: str,
    summary: str,
    evidence: list[dict[str, str]],
    agent_name: str = "",
    owner_name: str = "",
    expected_memory_version: int | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    a, o = _resolve_identity(agent_name, owner_name)
    return _tools().mcp_request_check(
        task_id=task_id,
        summary=summary,
        evidence=evidence,
        agent_name=a,
        owner_name=o,
        expected_memory_version=expected_memory_version,
        dry_run=dry_run,
    )


@mcp_server.tool(
    name="flag_blocker",
    description="Flag a blocker on a task, automatically computing critical-path severity and moving the task to 'blocked'.",
)
def flag_blocker(
    task_id: str,
    description: str,
    blocked_by_task_id: str | None = None,
    agent_name: str = "",
    owner_name: str = "",
    expected_memory_version: int | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    a, o = _resolve_identity(agent_name, owner_name)
    return _tools().mcp_flag_blocker(
        task_id=task_id,
        description=description,
        blocked_by_task_id=blocked_by_task_id,
        agent_name=a,
        owner_name=o,
        expected_memory_version=expected_memory_version,
        dry_run=dry_run,
    )


@mcp_server.tool(
    name="add_dependency",
    description="Add a dependency edge (task_id depends on depends_on_task_id) with cycle detection and audit logging.",
)
def add_dependency(
    task_id: str,
    depends_on_task_id: str,
    reason: str,
    agent_name: str = "",
    owner_name: str = "",
    expected_memory_version: int | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    a, o = _resolve_identity(agent_name, owner_name)
    return _tools().mcp_add_dependency(
        task_id=task_id,
        depends_on_task_id=depends_on_task_id,
        reason=reason,
        agent_name=a,
        owner_name=o,
        expected_memory_version=expected_memory_version,
        dry_run=dry_run,
    )


@mcp_server.tool(
    name="log_decision",
    description=(
        "Append a project/technical decision to Shared Project Memory. "
        "Append-only: if it conflicts with an existing decision, the old entry is flagged 'disputed' for human review instead of silently overwritten."
    ),
)
def log_decision(
    text: str,
    rationale: str,
    task_id: str | None = None,
    agent_name: str = "",
    owner_name: str = "",
    expected_memory_version: int | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    a, o = _resolve_identity(agent_name, owner_name)
    return _tools().mcp_log_decision(
        text=text,
        rationale=rationale,
        task_id=task_id,
        agent_name=a,
        owner_name=o,
        expected_memory_version=expected_memory_version,
        dry_run=dry_run,
    )


@mcp_server.tool(
    name="append_memory_note",
    description="Append a fact or meeting_note to Shared Project Memory (append-only; cannot edit or delete existing entries).",
)
def append_memory_note(
    text: str,
    entry_type: str = "fact",
    refs: list[str] | None = None,
    agent_name: str = "",
    owner_name: str = "",
    expected_memory_version: int | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    a, o = _resolve_identity(agent_name, owner_name)
    return _tools().mcp_append_memory_note(
        text=text,
        entry_type=entry_type,
        refs=refs,
        agent_name=a,
        owner_name=o,
        expected_memory_version=expected_memory_version,
        dry_run=dry_run,
    )


# ---------------------------------------------------------------------------
# MCP RESOURCES & ONBOARDING PROMPT
# ---------------------------------------------------------------------------


@mcp_server.resource("scrummaster://guide")
def resource_guide() -> str:
    """Machine- and LLM-readable Board Interaction Contract & guardrails."""
    return json.dumps(BOARD_INTERACTION_CONTRACT, indent=2)


@mcp_server.resource("scrummaster://context")
def resource_context() -> str:
    """Current Shared Project Memory snapshot, digest, blockers, and critical path."""
    return json.dumps(_tools().get_context(), indent=2)


@mcp_server.resource("scrummaster://backlog")
def resource_backlog() -> str:
    """Full board view grouped by task status with critical path metrics."""
    return json.dumps(_tools().get_backlog_status(), indent=2)


@mcp_server.resource("scrummaster://tasks/{task_id}")
def resource_task_brief(task_id: str) -> str:
    """Task execution brief including done_criteria, dependencies, blockers, and recalled memory."""
    return json.dumps(_tools().get_task_brief(task_id), indent=2)


@mcp_server.prompt(
    name="agent_onboarding",
    description="Step-by-step protocol for a newly connected AI coding agent to safely interact with ScrumMaster Agent.",
)
def agent_onboarding(owner_name: str = "<your_human_owner>", agent_name: str = "<your_agent_name>") -> str:
    return (
        f"You are operating as AI agent '{agent_name}' on behalf of teammate '{owner_name}'.\n"
        "Follow this exact protocol:\n"
        "1. Call ping(agent_name, owner_name) to check memory_version and read the Board Interaction Contract.\n"
        "2. Call get_task_brief(task_id) before editing code so you know all done_criteria, dependencies, and prior decisions.\n"
        "3. Call claim_task(task_id, reason=..., agent_name=..., owner_name=..., expected_memory_version=...) to start work.\n"
        "4. Call report_progress(...) as you make milestones, attaching concrete evidence (commit, test_output, file, url).\n"
        "5. Never try to mark a task 'done'. When finished, call request_check(...) with concrete evidence so a human can review and approve.\n"
        "6. Remember: every write and every blocked attempt is permanently logged in the AI Audit Log."
    )


# ---------------------------------------------------------------------------
# BEARER AUTH & CALLER IDENTITY ASGI MIDDLEWARE
# ---------------------------------------------------------------------------


class MCPBearerAuthMiddleware:
    """ASGI wrapper enforcing Bearer MCP_TOKEN auth and extracting caller identity headers."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        expected_token = (get_settings().mcp_token or "").strip()

        if not expected_token:
            resp = JSONResponse(
                {"error": "MCP_NOT_CONFIGURED", "detail": "MCP_TOKEN is not configured on the server."},
                status_code=401,
            )
            await resp(scope, receive, send)
            return

        auth_header = headers.get("authorization", "")
        if not auth_header.lower().startswith("bearer "):
            resp = JSONResponse(
                {"error": "UNAUTHORIZED", "detail": "Missing Authorization: Bearer <MCP_TOKEN> header."},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
            await resp(scope, receive, send)
            return

        provided_token = auth_header[7:].strip()
        if not provided_token or not hmac.compare_digest(provided_token, expected_token):
            resp = JSONResponse(
                {"error": "UNAUTHORIZED", "detail": "Invalid MCP bearer token."},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
            await resp(scope, receive, send)
            return

        # Populate request-scoped caller identity from optional headers
        t_agent = _ctx_agent_name.set(headers.get("x-agent-name", "").strip())
        t_owner = _ctx_owner_name.set(headers.get("x-agent-owner", "").strip())
        try:
            # Normalize sub-app path to "/" so both /mcp and /mcp/ work without 307 redirects
            normalized_scope = dict(scope)
            if not normalized_scope.get("path"):
                normalized_scope["path"] = "/"
            await self.app(normalized_scope, receive, send)
        finally:
            _ctx_agent_name.reset(t_agent)
            _ctx_owner_name.reset(t_owner)


def build_mcp_http_app() -> ASGIApp:
    """Return the Bearer-protected Streamable HTTP ASGI application for mounting at /mcp."""
    return MCPBearerAuthMiddleware(mcp_server.streamable_http_app())


MCP_TOOLS_CATALOG: list[dict[str, str]] = [
    {"name": "ping", "kind": "read", "summary": "Handshake, memory_version, recognized caller, and Board Interaction Contract"},
    {"name": "get_context", "kind": "read", "summary": "Project goal, digest, active decisions, blockers, and critical path"},
    {"name": "get_task_brief", "kind": "read", "summary": "Task details, done_criteria, evidence, dependencies, blockers, and memory hits"},
    {"name": "get_backlog_status", "kind": "read", "summary": "Full board grouped by status with critical path and slack"},
    {"name": "get_blockers", "kind": "read", "summary": "All open blockers with severity and owners"},
    {"name": "get_decisions", "kind": "read", "summary": "Active project decisions"},
    {"name": "recall_memory", "kind": "read", "summary": "Semantic + lexical search over Shared Project Memory"},
    {"name": "query_ontology", "kind": "read", "summary": "1-hop typed ontology graph lookup"},
    {"name": "claim_task", "kind": "write", "summary": "Claim a todo task -> in_progress (no stealing; audited)"},
    {"name": "report_progress", "kind": "write", "summary": "Attach evidence & progress (NEVER marks done; audited)"},
    {"name": "request_check", "kind": "write", "summary": "Submit concrete evidence -> verify criteria -> move to review for human approval"},
    {"name": "flag_blocker", "kind": "write", "summary": "Log blocker with critical-path severity -> blocked (audited)"},
    {"name": "add_dependency", "kind": "write", "summary": "Add task dependency with cycle rejection (audited)"},
    {"name": "log_decision", "kind": "write", "summary": "Append-only decision (conflicts flagged disputed; audited)"},
    {"name": "append_memory_note", "kind": "write", "summary": "Append-only fact or meeting_note to Shared Memory (audited)"},
]

MCP_RESOURCES_CATALOG: list[dict[str, str]] = [
    {"uri": "scrummaster://guide", "summary": "Board Interaction Contract & safety rules"},
    {"uri": "scrummaster://context", "summary": "Current Shared Project Memory snapshot"},
    {"uri": "scrummaster://backlog", "summary": "Board tasks grouped by status"},
    {"uri": "scrummaster://tasks/{task_id}", "summary": "Task execution brief & done_criteria"},
]
