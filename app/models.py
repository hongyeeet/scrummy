"""Shared Pydantic v2 data models for ScrumMaster Agent (Section 7 + Live Knowledge Graph)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex[:8]}"


class Project(BaseModel):
    id: str = Field(default_factory=lambda: new_id("proj"))
    name: str
    type: Literal["hackathon", "sprint", "short"] = "hackathon"
    goal: str
    deadline: str  # ISO 8601
    timezone: str = "Asia/Singapore"


class Sprint(BaseModel):
    id: str = Field(default_factory=lambda: new_id("spr"))
    project_id: str
    name: str
    start: str
    end: str
    goal: str


class Member(BaseModel):
    id: str = Field(default_factory=lambda: new_id("mem"))
    name: str
    skills: list[str] = Field(default_factory=list)
    preferred_scope: list[str] = Field(default_factory=list)
    availability_min: int = 240
    estimate_multiplier: float = 1.0
    notes: str = ""


class EvidenceItem(BaseModel):
    type: Literal["commit", "url", "test_output", "file", "note"]
    value: str
    added_at: str = Field(default_factory=utc_now_iso)


class CriterionVerdict(BaseModel):
    criterion: str
    p: float = 0.0
    verdict: Literal["VERIFIED", "CONTRADICTED", "UNVERIFIED"] = "UNVERIFIED"
    note: str = ""


class TaskVerification(BaseModel):
    verdict: Literal["VERIFIED", "CONTRADICTED", "UNVERIFIED"] = "UNVERIFIED"
    per_criterion: list[CriterionVerdict] = Field(default_factory=list)


class Task(BaseModel):
    id: str = Field(default_factory=lambda: new_id("task"))
    project_id: str
    sprint_id: str
    parent_id: str | None = None
    title: str
    description: str = ""
    owner_id: str | None = None
    claimed_by_agent: str | None = None
    claimed_by_owner: str | None = None
    status: Literal["todo", "in_progress", "blocked", "review", "done"] = "todo"
    estimate_min: int = 30
    actual_min: int = 0
    deps: list[str] = Field(default_factory=list)
    required_skills: list[str] = Field(default_factory=list)
    done_criteria: list[str] = Field(default_factory=list)
    evidence: list[EvidenceItem] = Field(default_factory=list)
    verification: TaskVerification = Field(default_factory=TaskVerification)
    fit: dict[str, float] = Field(default_factory=dict)
    created_by: Literal["human", "planner", "agent", "checker"] = "human"
    updated_at: str = Field(default_factory=utc_now_iso)


class ResolutionOption(BaseModel):
    action: str
    description: str
    estimated_min_saved: int = 15


class Blocker(BaseModel):
    id: str = Field(default_factory=lambda: new_id("blk"))
    task_id: str
    blocked_by_task_id: str | None = None  # None or "external" if external
    severity: Literal["CRITICAL", "HIGH", "MEDIUM", "LOW"] = "MEDIUM"
    description: str
    resolution_options: list[ResolutionOption] = Field(default_factory=list)
    status: Literal["open", "resolved"] = "open"
    created_at: str = Field(default_factory=utc_now_iso)


class TranscriptEntry(BaseModel):
    id: str = Field(default_factory=lambda: new_id("utt"))
    speaker: str = "Unknown"
    member_id: str | None = None
    speaker_source: Literal["intro", "backlog_inferred", "manual", "agent", "unknown"] = "unknown"
    text: str
    timestamp: str = Field(default_factory=utc_now_iso)


class SpeakerProfile(BaseModel):
    speaker_name: str
    member_id: str | None = None
    introduced_at: str = Field(default_factory=utc_now_iso)
    intro_quote: str = ""
    owned_task_ids: list[str] = Field(default_factory=list)


class Flag(BaseModel):
    id: str = Field(default_factory=lambda: new_id("flg"))
    meeting_id: str
    type: Literal["dependency", "deadline", "blocker", "decision", "action", "risk"]
    text: str
    quote: str = ""
    speaker: str = "Unknown"
    task_id: str | None = None
    owner_id: str | None = None
    due: str | None = None
    needs_confirmation: bool = False
    depends_on_task_id: str | None = None
    severity: Literal["CRITICAL", "HIGH", "MEDIUM", "LOW"] = "MEDIUM"
    p: float = 0.0
    urgency: float = 0.0
    status: Literal["proposed", "confirmed", "dismissed"] = "proposed"
    auto: bool = False
    model_used: str = "gemini-decision-1"
    fallback: bool = False
    timestamp: str = Field(default_factory=utc_now_iso)


class Meeting(BaseModel):
    id: str = Field(default_factory=lambda: new_id("mtg"))
    project_id: str
    sprint_id: str
    title: str = "Live Standup"
    start: str = Field(default_factory=utc_now_iso)
    end: str | None = None
    status: Literal["active", "ended"] = "active"
    active_speaker: str = "Unknown"
    speaker_profiles: dict[str, SpeakerProfile] = Field(default_factory=dict)
    discussed_task_ids: list[str] = Field(default_factory=list)
    transcript: list[TranscriptEntry] = Field(default_factory=list)
    summary: dict[str, Any] = Field(default_factory=dict)


class MemoryAuthor(BaseModel):
    kind: Literal["human", "agent"]
    name: str


class MemoryEntry(BaseModel):
    id: str = Field(default_factory=lambda: new_id("mem_e"))
    type: Literal[
        "fact",
        "decision",
        "task_event",
        "blocker",
        "meeting_note",
        "profile",
        "rule",
        "check_result",
        "approval",
        "digest",
    ]
    text: str
    structured: dict[str, Any] = Field(default_factory=dict)
    refs: list[str] = Field(default_factory=list)
    author: MemoryAuthor
    source: str = "system"
    confidence: float = 1.0
    version: int = 1
    supersedes_id: str | None = None
    status: Literal["active", "superseded", "disputed"] = "active"
    embedding: list[float] = Field(default_factory=list)
    last_confirmed: str = Field(default_factory=utc_now_iso)
    created_at: str = Field(default_factory=utc_now_iso)


OntologyEntityType = Literal[
    "Member",
    "Task",
    "Decision",
    "Blocker",
    "Deadline",
    "Artifact",
    "Risk",
    "Speaker",
]

OntologyRelationType = Literal[
    "OWNS",
    "DEPENDS_ON",
    "BLOCKED_BY",
    "DECIDED_BY",
    "AFFECTS",
    "SUPERSEDES",
    "CONTRADICTS",
    "DUE_AT",
    "SPOKEN_AS",
]


class OntologyEntity(BaseModel):
    id: str
    entity_type: OntologyEntityType
    label: str
    status: str = "active"
    attributes: dict[str, Any] = Field(default_factory=dict)
    source_memory_ids: list[str] = Field(default_factory=list)


class OntologyTriple(BaseModel):
    id: str = Field(default_factory=lambda: new_id("tri"))
    subject_id: str
    subject_type: OntologyEntityType
    subject_label: str
    predicate: OntologyRelationType
    object_id: str
    object_type: OntologyEntityType
    object_label: str
    confidence: float = 1.0
    source_memory_id: str = ""
    status: Literal["active", "superseded", "disputed"] = "active"
    created_at: str = Field(default_factory=utc_now_iso)


class Rule(BaseModel):
    id: str
    text: str
    severity: Literal["must", "should"] = "must"
    method: Literal["llm", "deterministic", "attest"] = "llm"
    params: dict[str, Any] = Field(default_factory=dict)


class RulePack(BaseModel):
    id: str
    name: str
    rules: list[Rule] = Field(default_factory=list)


class LensResult(BaseModel):
    lens: Literal["LITERAL", "STRICT", "SKEPTIC"]
    p: float
    rationale: str = ""


class RuleCheckResult(BaseModel):
    rule_id: str
    lens_results: list[LensResult] = Field(default_factory=list)
    verdict: Literal["PASS", "FAIL", "UNCERTAIN"] = "UNCERTAIN"
    suggested_fix: str = ""


class Check(BaseModel):
    id: str = Field(default_factory=lambda: new_id("chk"))
    artifact_id: str
    artifact_hash: str
    rule_pack_id: str
    per_rule: list[RuleCheckResult] = Field(default_factory=list)
    overall: Literal["READY TO APPROVE", "NEEDS HUMAN REVIEW", "NOT READY"] = "NOT READY"
    created_at: str = Field(default_factory=utc_now_iso)


class Approval(BaseModel):
    id: str = Field(default_factory=lambda: new_id("apr"))
    check_id: str
    artifact_hash: str
    decision: Literal["approved", "changes_requested"]
    by: str
    at: str = Field(default_factory=utc_now_iso)


class Nudge(BaseModel):
    id: str = Field(default_factory=lambda: new_id("ndg"))
    task_id: str
    message: str
    reason: str
    created_at: str = Field(default_factory=utc_now_iso)


class ActivityEvent(BaseModel):
    id: str = Field(default_factory=lambda: new_id("act"))
    agent: str
    model: str = ""
    action: str
    summary: str
    refs: list[str] = Field(default_factory=list)
    timestamp: str = Field(default_factory=utc_now_iso)


class GraphNode(BaseModel):
    id: str
    kind: Literal["member", "task", "blocker", "decision", "deadline"]
    label: str
    status: str = "active"
    severity: str | None = None
    meta: dict[str, Any] = Field(default_factory=dict)


class GraphEdge(BaseModel):
    source: str
    target: str
    relation: Literal["OWNED_BY", "DEPENDS_ON", "BLOCKED_BY", "DECIDED_ON", "DUE_AT"]
    label: str = ""


class KnowledgeGraph(BaseModel):
    nodes: list[GraphNode] = Field(default_factory=list)
    edges: list[GraphEdge] = Field(default_factory=list)
    critical_path_ids: list[str] = Field(default_factory=list)
    slack_min: int | None = None


class MCPAuditEntry(BaseModel):
    """Immutable audit record of every external AI agent write or blocked attempt."""

    id: str = Field(default_factory=lambda: new_id("aud"))
    timestamp: str = Field(default_factory=utc_now_iso)
    owner_name: str  # Whose AI (human developer / owner)
    member_id: str | None = None
    agent_name: str  # Which AI harness / model (e.g. claude-code, cursor, antigravity)
    tool_name: str
    target_type: str = "project"
    target_id: str = ""
    outcome: Literal["applied", "rejected", "dry_run"] = "applied"
    reason: str = ""
    rejection_reason: str = ""
    before_state: dict[str, Any] = Field(default_factory=dict)
    after_state: dict[str, Any] = Field(default_factory=dict)
    memory_entry_id: str | None = None


class ConnectedAgent(BaseModel):
    """Tracks external AI agents that have pinged or interacted with /mcp."""

    id: str  # Normalized "<owner_name>::<agent_name>"
    owner_name: str
    member_id: str | None = None
    agent_name: str
    first_seen: str = Field(default_factory=utc_now_iso)
    last_seen: str = Field(default_factory=utc_now_iso)
    last_tool: str = "ping"
    total_calls: int = 0
    applied_writes: int = 0
    blocked_writes: int = 0
