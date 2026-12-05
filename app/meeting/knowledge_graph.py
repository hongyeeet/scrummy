"""Live Knowledge Graph & Backlog Coverage builder for the Scrum Master Agent."""

from __future__ import annotations

from typing import Any

from app.memory import SharedMemory
from app.models import GraphEdge, GraphNode, KnowledgeGraph, Meeting
from app.store.memory_store import Store
from app.tools import ProjectTools


def build_knowledge_graph(
    store: Store,
    memory: SharedMemory,
    tools: ProjectTools,
    meeting_id: str | None = None,
) -> KnowledgeGraph:
    """Materialize Members, Tasks, Blockers, Decisions, and Deadlines into a live graph."""
    nodes: list[GraphNode] = []
    edges: list[GraphEdge] = []
    seen_nodes: set[str] = set()

    def add_node(node: GraphNode) -> None:
        if node.id not in seen_nodes:
            seen_nodes.add(node.id)
            nodes.append(node)

    members = store.list("members")
    tasks = store.list("tasks")
    blockers = store.list("blockers")
    flags = store.list("flags")
    cp_ids, _, slack_min = tools.compute_critical_path()

    # 1. Members
    for m in members:
        add_node(
            GraphNode(
                id=m["id"],
                kind="member",
                label=m["name"],
                status="active",
                meta={"skills": m.get("skills", [])},
            )
        )

    # 2. Tasks + OWNED_BY + DEPENDS_ON
    for t in tasks:
        add_node(
            GraphNode(
                id=t["id"],
                kind="task",
                label=t["title"],
                status=t["status"],
                severity="CRITICAL" if t["id"] in cp_ids else None,
                meta={
                    "estimate_min": t.get("estimate_min", 30),
                    "owner_id": t.get("owner_id"),
                    "on_critical_path": t["id"] in cp_ids,
                },
            )
        )
        if t.get("owner_id"):
            edges.append(GraphEdge(source=t["id"], target=t["owner_id"], relation="OWNED_BY", label="owner"))
        for dep_id in t.get("deps", []):
            edges.append(GraphEdge(source=t["id"], target=dep_id, relation="DEPENDS_ON", label="depends on"))

    # 3. Open Blockers
    for b in blockers:
        if b.get("status") != "open":
            continue
        add_node(
            GraphNode(
                id=b["id"],
                kind="blocker",
                label=b["description"][:48] + ("..." if len(b["description"]) > 48 else ""),
                status="open",
                severity=b.get("severity", "MEDIUM"),
                meta={"full_description": b["description"], "task_id": b["task_id"]},
            )
        )
        edges.append(GraphEdge(source=b["task_id"], target=b["id"], relation="BLOCKED_BY", label="blocked by"))
        if b.get("blocked_by_task_id") and b["blocked_by_task_id"] != "external":
            edges.append(
                GraphEdge(source=b["id"], target=b["blocked_by_task_id"], relation="DEPENDS_ON", label="waiting on")
            )

    # 4. Active Decisions from Shared Memory
    decisions = memory.list_entries(entry_type="decision", include_superseded=False, limit=12)
    for d in decisions:
        add_node(
            GraphNode(
                id=d.id,
                kind="decision",
                label=d.text[:48] + ("..." if len(d.text) > 48 else ""),
                status="confirmed",
                meta={"full_text": d.text, "author": d.author.name, "version": d.version},
            )
        )
        linked_task = next((r for r in d.refs if r.startswith("task_")), None)
        if linked_task and linked_task in seen_nodes:
            edges.append(GraphEdge(source=d.id, target=linked_task, relation="DECIDED_ON", label="decided on"))

    # 5. Deadlines (Project deadline + meeting deadline flags)
    projects = store.list("projects")
    if projects:
        dl_id = "dl_project"
        add_node(
            GraphNode(
                id=dl_id,
                kind="deadline",
                label=f"Project Deadline ({projects[0]['deadline'][:16].replace('T', ' ')})",
                status="critical" if (slack_min is not None and slack_min < 30) else "active",
                severity="CRITICAL" if (slack_min is not None and slack_min < 30) else "HIGH",
                meta={"due": projects[0]["deadline"], "slack_min": slack_min},
            )
        )
        if cp_ids:
            edges.append(GraphEdge(source=cp_ids[-1], target=dl_id, relation="DUE_AT", label="due"))

    for f in flags:
        if f.get("type") == "deadline" and f.get("status") != "dismissed":
            if meeting_id and f.get("meeting_id") != meeting_id:
                continue
            dl_node_id = f"dl_{f['id']}"
            add_node(
                GraphNode(
                    id=dl_node_id,
                    kind="deadline",
                    label=(f.get("due") or f["text"])[:42],
                    status=f["status"],
                    severity=f.get("severity", "HIGH"),
                    meta={"full_text": f["text"], "due": f.get("due"), "speaker": f.get("speaker")},
                )
            )
            if f.get("task_id") and f["task_id"] in seen_nodes:
                edges.append(GraphEdge(source=f["task_id"], target=dl_node_id, relation="DUE_AT", label="due by"))

    return KnowledgeGraph(
        nodes=nodes,
        edges=edges,
        critical_path_ids=cp_ids,
        slack_min=slack_min,
    )


def compute_backlog_coverage(store: Store, meeting: Meeting) -> dict[str, Any]:
    """Compare active sprint/project backlog against what has been discussed so far."""
    members = {m["id"]: m["name"] for m in store.list("members")}
    tasks = [t for t in store.list("tasks") if t.get("status") != "done"]
    discussed_set = set(meeting.discussed_task_ids)

    discussed = []
    missing = []
    for t in tasks:
        item = {
            "id": t["id"],
            "title": t["title"],
            "owner": members.get(t.get("owner_id"), "Unassigned"),
            "status": t["status"],
            "deps": t.get("deps", []),
        }
        if t["id"] in discussed_set:
            discussed.append(item)
        else:
            missing.append(item)

    heard_speakers = {u.speaker.lower() for u in meeting.transcript if u.speaker != "Unknown"}
    silent_members = [m["name"] for m in store.list("members") if m["name"].lower() not in heard_speakers]

    return {
        "discussed_count": len(discussed),
        "missing_count": len(missing),
        "discussed_tasks": discussed,
        "missing_tasks": missing,
        "silent_members": silent_members,
    }
