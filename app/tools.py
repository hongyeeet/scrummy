"""Shared Internal Tool Layer used by REST API, F2 Live Voice Agent, and F3 MCP Server."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.gemini_client import get_gemini_service
from app.memory import SharedMemory
from app.models import (
    Blocker,
    ConnectedAgent,
    CriterionVerdict,
    EvidenceItem,
    MCPAuditEntry,
    ResolutionOption,
    Task,
    TaskVerification,
    utc_now_iso,
)
from app.store.memory_store import Store

CONCRETE_EVIDENCE_TYPES = {"commit", "url", "test_output", "file"}
ALLOWED_AGENT_PROGRESS_STATUSES = {"in_progress", "blocked"}

BOARD_INTERACTION_CONTRACT: dict[str, Any] = {
    "protocol": "ScrumMaster Agent MCP Harness v1",
    "summary": (
        "You are connected to ScrumMaster Agent's live project board and event-sourced Shared Memory. "
        "Always read context first, identify both your agent_name AND the human owner_name you represent, "
        "and never attempt to mark a task 'done' directly."
    ),
    "required_identity_on_writes": {
        "owner_name": "Human teammate whose AI you are (e.g. 'Ben', 'Alice'). Can also be sent via X-Agent-Owner header.",
        "agent_name": "Your AI harness/model identifier (e.g. 'claude-code', 'cursor', 'antigravity'). Can also be sent via X-Agent-Name header.",
        "reason": "Short explicit explanation of why you are making this change (never silent).",
    },
    "recommended_workflow": [
        "1. Call ping() or read scrummaster://context to get project goal, memory_version, and open tasks.",
        "2. Call get_task_brief(task_id) before starting work to read done_criteria, dependencies, blockers, and recalled memory.",
        "3. Call claim_task(task_id, ...) to transition a 'todo' task to 'in_progress'.",
        "4. While building, call report_progress(task_id, summary, evidence=[...], ...) to attach commits/test outputs/files.",
        "5. If blocked, call flag_blocker(task_id, description, ...). If you discover a dependency, call add_dependency(...).",
        "6. When all done_criteria are satisfied with concrete evidence, call request_check(task_id, summary, evidence=[...], ...). "
        "This verifies your evidence and moves the task to 'review' for human approval.",
    ],
    "allowed_status_transitions_for_ai_agents": {
        "todo -> in_progress": "via claim_task",
        "in_progress -> blocked": "via flag_blocker or report_progress(status='blocked')",
        "blocked -> in_progress": "via report_progress(status='in_progress') once unblocked",
        "in_progress -> review": "ONLY via request_check with concrete evidence (commit, test_output, file, or url)",
    },
    "forbidden_actions": [
        "Marking any task 'done' (only a human reviewer can approve 'review -> done' after inspecting evidence).",
        "Submitting request_check without concrete evidence (commit, test_output, file, or url).",
        "Stealing an 'in_progress' task already claimed by another agent/owner.",
        "Deleting or silently overwriting existing tasks, decisions, or memory entries (contradictions are flagged 'disputed' for humans).",
        "Anonymous writes without owner_name and agent_name.",
    ],
    "safety_features": {
        "expected_memory_version": "Pass memory_version from get_context/ping to prevent stale-context writes.",
        "dry_run": "Set dry_run=true on any write tool to preview the exact diff without mutating state.",
        "audit_log": "Every write and every blocked attempt is permanently logged with owner_name, agent_name, and before/after diff.",
    },
}


class ProjectTools:
    """Single source of truth for reading and mutating project state through shared memory."""

    def __init__(self, store: Store, memory: SharedMemory) -> None:
        self._store = store
        self._memory = memory

    # ------------------------------------------------------------------
    # READ TOOLS (called by Gemini 4 Live function calling + MCP + UI)
    # ------------------------------------------------------------------

    def get_context(self, project_id: str | None = None, caller_name: str | None = None) -> dict[str, Any]:
        return self._memory.get_context(project_id=project_id, caller_name=caller_name)

    def get_backlog_status(self) -> dict[str, Any]:
        """Full snapshot of backlog tasks, owners, statuses, and overdue/unassigned items."""
        members = {m["id"]: m["name"] for m in self._store.list("members")}
        tasks = self._store.list("tasks")
        by_status: dict[str, list[dict[str, Any]]] = {
            "todo": [],
            "in_progress": [],
            "blocked": [],
            "review": [],
            "done": [],
        }
        for t in tasks:
            entry = {
                "id": t["id"],
                "title": t["title"],
                "owner": members.get(t.get("owner_id"), "Unassigned"),
                "status": t["status"],
                "estimate_min": t.get("estimate_min", 30),
                "deps": t.get("deps", []),
            }
            by_status.setdefault(t["status"], []).append(entry)

        cp_ids, cp_min, slack_min = self.compute_critical_path()
        return {
            "total_tasks": len(tasks),
            "by_status": by_status,
            "critical_path_task_ids": cp_ids,
            "remaining_critical_path_min": cp_min,
            "slack_min": slack_min,
        }

    def get_task(self, task_id_or_title: str) -> dict[str, Any]:
        """Look up a task by exact ID or fuzzy title substring."""
        tasks = self._store.list("tasks")
        members = {m["id"]: m["name"] for m in self._store.list("members")}
        needle = task_id_or_title.strip().lower()
        task = next(
            (t for t in tasks if t["id"].lower() == needle or needle in t["title"].lower()),
            None,
        )
        if not task:
            return {"error": f"Task '{task_id_or_title}' not found"}
        return {
            **task,
            "owner_name": members.get(task.get("owner_id"), "Unassigned"),
        }

    def get_task_dependencies(self, task_id_or_title: str) -> dict[str, Any]:
        """Trace upstream dependencies (who this task waits on) and downstream dependents."""
        task = self.get_task(task_id_or_title)
        if "error" in task:
            return task

        all_tasks = {t["id"]: t for t in self._store.list("tasks")}
        members = {m["id"]: m["name"] for m in self._store.list("members")}
        open_blockers = [b for b in self._store.list("blockers") if b.get("status") == "open"]

        upstream = []
        visited: set[str] = set()

        def walk_up(tid: str) -> None:
            t_obj = all_tasks.get(tid)
            if not t_obj:
                return
            for dep_id in t_obj.get("deps", []):
                if dep_id in visited:
                    continue
                visited.add(dep_id)
                dep = all_tasks.get(dep_id)
                if dep:
                    upstream.append(
                        {
                            "task_id": dep["id"],
                            "title": dep["title"],
                            "status": dep["status"],
                            "owner": members.get(dep.get("owner_id"), "Unassigned"),
                            "is_blocking": dep["status"] != "done",
                        }
                    )
                    walk_up(dep_id)

        walk_up(task["id"])

        downstream = [
            {
                "task_id": t["id"],
                "title": t["title"],
                "status": t["status"],
                "owner": members.get(t.get("owner_id"), "Unassigned"),
            }
            for t in all_tasks.values()
            if task["id"] in t.get("deps", [])
        ]

        related_blockers = [
            b for b in open_blockers if b["task_id"] == task["id"] or b.get("blocked_by_task_id") == task["id"]
        ]

        return {
            "task": {
                "id": task["id"],
                "title": task["title"],
                "status": task["status"],
                "owner": task["owner_name"],
            },
            "upstream_dependencies": upstream,
            "downstream_dependents": downstream,
            "open_blockers": related_blockers,
        }

    def get_blockers(self) -> list[dict[str, Any]]:
        tasks = {t["id"]: t for t in self._store.list("tasks")}
        members = {m["id"]: m["name"] for m in self._store.list("members")}
        result = []
        for b in self._store.list("blockers"):
            if b.get("status") != "open":
                continue
            t = tasks.get(b["task_id"], {})
            by_t = tasks.get(b.get("blocked_by_task_id") or "", {})
            result.append(
                {
                    **b,
                    "task_title": t.get("title", b["task_id"]),
                    "task_owner": members.get(t.get("owner_id"), "Unassigned"),
                    "blocked_by_title": by_t.get("title", b.get("blocked_by_task_id") or "external"),
                    "blocked_by_owner": members.get(by_t.get("owner_id"), "External"),
                }
            )
        return result

    def get_decisions(self, limit: int = 15) -> list[dict[str, Any]]:
        entries = self._memory.list_entries(entry_type="decision", include_superseded=False, limit=limit)
        return [
            {
                "id": e.id,
                "version": e.version,
                "text": e.text,
                "author": e.author.name,
                "refs": e.refs,
                "created_at": e.created_at,
            }
            for e in entries
        ]

    def get_deadlines(self) -> dict[str, Any]:
        projects = self._store.list("projects")
        sprints = self._store.list("sprints")
        cp_ids, cp_min, slack_min = self.compute_critical_path()
        flags = [
            f for f in self._store.list("flags")
            if f.get("type") == "deadline" and f.get("status") != "dismissed"
        ]
        return {
            "project_deadline": projects[0]["deadline"] if projects else None,
            "timezone": projects[0]["timezone"] if projects else "Asia/Singapore",
            "sprints": [{"id": s["id"], "name": s["name"], "end": s["end"]} for s in sprints],
            "meeting_deadlines": flags,
            "slack_min": slack_min,
            "remaining_critical_path_min": cp_min,
        }

    def get_member_tasks(self, member_name: str) -> dict[str, Any]:
        members = self._store.list("members")
        needle = member_name.strip().lower()
        member = next((m for m in members if m["name"].lower() == needle or needle in m["name"].lower()), None)
        if not member:
            return {"error": f"Member '{member_name}' not found", "known_members": [m["name"] for m in members]}
        tasks = [t for t in self._store.list("tasks") if t.get("owner_id") == member["id"]]
        return {
            "member": member["name"],
            "member_id": member["id"],
            "tasks": [
                {
                    "id": t["id"],
                    "title": t["title"],
                    "status": t["status"],
                    "estimate_min": t.get("estimate_min", 30),
                    "deps": t.get("deps", []),
                }
                for t in tasks
            ],
        }

    def recall_memory(self, query: str, top_k: int = 6) -> dict[str, Any]:
        """Semantic recall over Shared Project Memory + linked ontology triples."""
        hits = self._memory.recall(query=query, top_k=top_k)
        return {"query": query, "hits": hits, "count": len(hits)}

    def query_ontology(self, entity_name: str) -> dict[str, Any]:
        """Walk 1-hop typed ontology graph around any member, task, decision, blocker, or artifact."""
        return self._memory.ontology.query_entity(entity_name)

    # ------------------------------------------------------------------
    # CRITICAL PATH & CYCLE DETECTION
    # ------------------------------------------------------------------

    def has_dependency_cycle(self, task_id: str, depends_on_task_id: str) -> bool:
        if task_id == depends_on_task_id:
            return True
        all_tasks = {t["id"]: t for t in self._store.list("tasks")}
        stack = [depends_on_task_id]
        visited: set[str] = set()
        while stack:
            curr = stack.pop()
            if curr == task_id:
                return True
            if curr in visited:
                continue
            visited.add(curr)
            t = all_tasks.get(curr)
            if t:
                stack.extend(t.get("deps", []))
        return False

    def compute_critical_path(self) -> tuple[list[str], int, int | None]:
        """Compute longest remaining path in adjusted minutes and deadline slack."""
        tasks = {t["id"]: t for t in self._store.list("tasks")}
        members = {m["id"]: m for m in self._store.list("members")}
        memo: dict[str, tuple[int, list[str]]] = {}

        def task_remaining_min(t: dict[str, Any]) -> int:
            if t.get("status") == "done":
                return 0
            mult = members.get(t.get("owner_id") or "", {}).get("estimate_multiplier", 1.0)
            return int(round(t.get("estimate_min", 30) * mult))

        def longest_to(tid: str, visiting: set[str]) -> tuple[int, list[str]]:
            if tid in memo:
                return memo[tid]
            if tid in visiting or tid not in tasks:
                return 0, []
            visiting.add(tid)
            t = tasks[tid]
            best_dep_cost = 0
            best_dep_path: list[str] = []
            for dep_id in t.get("deps", []):
                c, p = longest_to(dep_id, visiting)
                if c > best_dep_cost:
                    best_dep_cost, best_dep_path = c, p
            visiting.remove(tid)
            total = best_dep_cost + task_remaining_min(t)
            path = best_dep_path + [tid]
            memo[tid] = (total, path)
            return total, path

        best_cost = 0
        best_path: list[str] = []
        for tid in tasks:
            c, p = longest_to(tid, set())
            if c > best_cost:
                best_cost, best_path = c, p

        slack_min: int | None = None
        projects = self._store.list("projects")
        if projects and projects[0].get("deadline"):
            try:
                dl = datetime.fromisoformat(projects[0]["deadline"].replace("Z", "+00:00"))
                now = datetime.now(timezone.utc)
                remaining_wall_min = int((dl - now).total_seconds() // 60)
                slack_min = remaining_wall_min - best_cost
            except Exception:
                slack_min = None

        return best_path, best_cost, slack_min

    # ------------------------------------------------------------------
    # WRITE TOOLS (all mutate state + write provenance MemoryEntry)
    # ------------------------------------------------------------------

    def add_dependency(
        self,
        task_id: str,
        depends_on_task_id: str,
        reason: str,
        author_name: str = "scrum-master",
        author_kind: str = "agent",
    ) -> dict[str, Any]:
        task = self._store.get("tasks", task_id)
        dep = self._store.get("tasks", depends_on_task_id)
        if not task or not dep:
            return {"error": "task_not_found"}
        if self.has_dependency_cycle(task_id, depends_on_task_id):
            return {"error": "cycle"}

        deps = list(task.get("deps", []))
        if depends_on_task_id not in deps:
            deps.append(depends_on_task_id)
            task["deps"] = deps
            task["updated_at"] = utc_now_iso()
            self._store.put("tasks", task_id, task)

        entry = self._memory.append(
            entry_type="task_event",
            text=f"Dependency added: '{task['title']}' depends on '{dep['title']}'. Reason: {reason}",
            author_kind=author_kind,
            author_name=author_name,
            source="tool:add_dependency",
            structured={"task_id": task_id, "depends_on_task_id": depends_on_task_id, "reason": reason},
            refs=[task_id, depends_on_task_id],
        )
        self._memory.log_activity(
            agent=author_name,
            action="add_dependency",
            summary=f"{task['title']} -> depends on {dep['title']}",
            refs=[task_id, depends_on_task_id, entry.id],
        )
        return {"ok": True, "task_id": task_id, "depends_on_task_id": depends_on_task_id, "memory_entry_id": entry.id}

    def flag_blocker(
        self,
        task_id: str,
        description: str,
        blocked_by_task_id: str | None = None,
        author_name: str = "scrum-master",
        author_kind: str = "agent",
    ) -> dict[str, Any]:
        task = self._store.get("tasks", task_id)
        if not task:
            return {"error": "task_not_found"}

        cp_ids, _, slack_min = self.compute_critical_path()
        all_tasks = self._store.list("tasks")
        downstream_count = sum(1 for t in all_tasks if task_id in t.get("deps", []))

        if task_id in cp_ids or (slack_min is not None and slack_min < 30):
            severity = "CRITICAL"
        elif downstream_count >= 2:
            severity = "HIGH"
        elif downstream_count == 1:
            severity = "MEDIUM"
        else:
            severity = "LOW"

        options = [
            ResolutionOption(
                action="reassign_or_pair",
                description=f"Pair an available teammate on '{task['title']}' or its upstream dependency to unblock immediately.",
                estimated_min_saved=20,
            ),
            ResolutionOption(
                action="workaround_stub",
                description=f"Define a mock/interface contract so downstream work can proceed in parallel.",
                estimated_min_saved=25,
            ),
        ]
        blocker = Blocker(
            task_id=task_id,
            blocked_by_task_id=blocked_by_task_id,
            severity=severity,  # type: ignore[arg-type]
            description=description,
            resolution_options=options,
        )
        self._store.put("blockers", blocker.id, blocker.model_dump())

        task["status"] = "blocked"
        task["updated_at"] = utc_now_iso()
        self._store.put("tasks", task_id, task)

        refs = [blocker.id, task_id]
        if blocked_by_task_id and blocked_by_task_id != "external":
            refs.append(blocked_by_task_id)

        entry = self._memory.append(
            entry_type="blocker",
            text=f"[{severity}] Blocker on '{task['title']}': {description}",
            author_kind=author_kind,
            author_name=author_name,
            source="tool:flag_blocker",
            structured=blocker.model_dump(),
            refs=refs,
        )
        self._memory.log_activity(
            agent=author_name,
            action="flag_blocker",
            summary=f"[{severity}] {task['title']}: {description[:80]}",
            refs=refs + [entry.id],
        )
        return {
            "blocker": blocker.model_dump(),
            "severity": severity,
            "resolution_options": [o.model_dump() for o in options],
            "memory_entry_id": entry.id,
        }

    def log_decision(
        self,
        text: str,
        rationale: str = "",
        task_id: str | None = None,
        author_name: str = "scrum-master",
        author_kind: str = "agent",
    ) -> dict[str, Any]:
        # Deduplicate near-identical active decisions
        existing = self._memory.list_entries(entry_type="decision", include_superseded=False, limit=50)
        norm_new = text.strip().lower()
        for e in existing:
            if e.text.strip().lower() == norm_new:
                return {"decision_id": e.id, "deduplicated": True}

        refs = [task_id] if task_id else []
        entry = self._memory.append(
            entry_type="decision",
            text=text.strip(),
            author_kind=author_kind,
            author_name=author_name,
            source="tool:log_decision",
            structured={"rationale": rationale, "task_id": task_id},
            refs=refs,
        )
        self._memory.log_activity(
            agent=author_name,
            action="log_decision",
            summary=text[:90],
            refs=refs + [entry.id],
        )
        return {"decision_id": entry.id, "deduplicated": False}

    def register_speaker(
        self,
        speaker_name: str,
        intro_quote: str,
        meeting_id: str,
    ) -> dict[str, Any]:
        """Persist speaker identity -> member/task mapping into Shared Project Memory."""
        members = self._store.list("members")
        matched = next(
            (m for m in members if m["name"].lower() == speaker_name.strip().lower()),
            None,
        )
        member_id = matched["id"] if matched else None
        owned_task_ids = (
            [t["id"] for t in self._store.list("tasks") if t.get("owner_id") == member_id]
            if member_id
            else []
        )
        entry = self._memory.append(
            entry_type="profile",
            text=f"Speaker identified as {speaker_name} (member_id={member_id or 'guest'}) via intro: \"{intro_quote}\"",
            author_kind="agent",
            author_name="speaker-memory",
            source=f"meeting:{meeting_id}",
            structured={
                "speaker_name": speaker_name,
                "member_id": member_id,
                "owned_task_ids": owned_task_ids,
                "intro_quote": intro_quote,
            },
            refs=[meeting_id] + ([member_id] if member_id else []) + owned_task_ids,
        )
        self._memory.log_activity(
            agent="speaker-memory",
            action="register_speaker",
            summary=f"Identified speaker: {speaker_name} ({len(owned_task_ids)} tasks)",
            refs=[meeting_id, entry.id],
        )
        return {
            "speaker_name": speaker_name,
            "member_id": member_id,
            "owned_task_ids": owned_task_ids,
            "memory_entry_id": entry.id,
        }

    def claim_task(self, task_id: str, agent_name: str) -> dict[str, Any]:
        task = self._store.get("tasks", task_id)
        if not task:
            return {"error": "task_not_found"}
        if task.get("status") == "todo":
            task["status"] = "in_progress"
        task["updated_at"] = utc_now_iso()
        self._store.put("tasks", task_id, task)
        self._memory.append(
            entry_type="task_event",
            text=f"Task '{task['title']}' claimed by {agent_name}.",
            author_kind="agent",
            author_name=agent_name,
            source="tool:claim_task",
            structured={"task_id": task_id, "status": task["status"]},
            refs=[task_id],
        )
        return {"task": task, "dependencies": self.get_task_dependencies(task_id)}

    def append_evidence(self, task_id: str, summary: str, evidence: list[dict[str, str]], author_name: str) -> dict[str, Any]:
        task = self._store.get("tasks", task_id)
        if not task:
            return {"error": "task_not_found"}
        items = [EvidenceItem(type=e["type"], value=e["value"]).model_dump() for e in evidence]  # type: ignore[arg-type]
        task.setdefault("evidence", []).extend(items)
        task["updated_at"] = utc_now_iso()
        self._store.put("tasks", task_id, task)
        self._memory.append(
            entry_type="task_event",
            text=f"Progress on '{task['title']}': {summary}",
            author_kind="agent",
            author_name=author_name,
            source="tool:report_progress",
            structured={"task_id": task_id, "summary": summary, "evidence_count": len(items)},
            refs=[task_id],
        )
        return {"task": task, "evidence_added": len(items)}

    # ------------------------------------------------------------------
    # F3 HARDENED MCP HARNESS TOOLS, GUARDRAILS & AUDIT LOG
    # ------------------------------------------------------------------

    def _resolve_member(self, owner_name: str) -> dict[str, Any] | None:
        needle = (owner_name or "").strip().lower()
        if not needle:
            return None
        for m in self._store.list("members"):
            if m["name"].lower() == needle or needle in m["name"].lower():
                return m
        return None

    def _touch_connected_agent(
        self,
        owner_name: str,
        agent_name: str,
        tool_name: str,
        write_outcome: str | None = None,
    ) -> dict[str, Any]:
        clean_owner = (owner_name or "unknown").strip() or "unknown"
        clean_agent = (agent_name or "unknown-agent").strip() or "unknown-agent"
        agent_key = f"{clean_owner.lower()}::{clean_agent.lower()}"
        member = self._resolve_member(clean_owner)
        existing = self._store.get("mcp_agents", agent_key)
        now = utc_now_iso()
        if existing:
            rec = ConnectedAgent.model_validate(existing)
            rec.last_seen = now
            rec.last_tool = tool_name
            rec.total_calls += 1
            if member and not rec.member_id:
                rec.member_id = member["id"]
        else:
            rec = ConnectedAgent(
                id=agent_key,
                owner_name=clean_owner,
                member_id=member["id"] if member else None,
                agent_name=clean_agent,
                first_seen=now,
                last_seen=now,
                last_tool=tool_name,
                total_calls=1,
            )
        if write_outcome == "applied":
            rec.applied_writes += 1
        elif write_outcome == "rejected":
            rec.blocked_writes += 1
        return self._store.put("mcp_agents", rec.id, rec.model_dump())

    def _record_mcp_audit(
        self,
        *,
        owner_name: str,
        agent_name: str,
        tool_name: str,
        target_type: str,
        target_id: str,
        outcome: str,
        reason: str = "",
        rejection_reason: str = "",
        before_state: dict[str, Any] | None = None,
        after_state: dict[str, Any] | None = None,
        memory_entry_id: str | None = None,
    ) -> dict[str, Any]:
        clean_owner = (owner_name or "anonymous").strip() or "anonymous"
        clean_agent = (agent_name or "anonymous").strip() or "anonymous"
        member = self._resolve_member(clean_owner)
        entry = MCPAuditEntry(
            owner_name=clean_owner,
            member_id=member["id"] if member else None,
            agent_name=clean_agent,
            tool_name=tool_name,
            target_type=target_type,
            target_id=target_id,
            outcome=outcome,  # type: ignore[arg-type]
            reason=reason,
            rejection_reason=rejection_reason,
            before_state=before_state or {},
            after_state=after_state or {},
            memory_entry_id=memory_entry_id,
        )
        saved = self._store.put("mcp_audit", entry.id, entry.model_dump())
        self._touch_connected_agent(
            clean_owner,
            clean_agent,
            tool_name,
            write_outcome=outcome if outcome in ("applied", "rejected") else None,
        )
        if outcome in ("applied", "rejected"):
            status_tag = "APPLIED" if outcome == "applied" else "BLOCKED"
            detail = reason if outcome == "applied" else rejection_reason
            self._memory.log_activity(
                agent=f"{clean_agent} ({clean_owner})",
                action=f"mcp:{tool_name}:{status_tag.lower()}",
                summary=f"[{status_tag}] {target_type}:{target_id} — {detail[:100]}",
                refs=[r for r in [target_id, memory_entry_id, entry.id] if r],
            )
        return saved

    def _validate_mcp_write(
        self,
        *,
        owner_name: str,
        agent_name: str,
        reason: str,
        tool_name: str,
        target_type: str,
        target_id: str,
        expected_memory_version: int | None = None,
    ) -> dict[str, Any] | None:
        """Validate identity, explicit reason, and optional OCC memory_version before any MCP mutation."""
        if not (owner_name or "").strip() or not (agent_name or "").strip():
            msg = "IDENTITY_REQUIRED: Both owner_name (whose AI) and agent_name (which AI) are required for all write operations."
            audit = self._record_mcp_audit(
                owner_name=owner_name or "anonymous",
                agent_name=agent_name or "anonymous",
                tool_name=tool_name,
                target_type=target_type,
                target_id=target_id,
                outcome="rejected",
                reason=reason,
                rejection_reason=msg,
            )
            return {"ok": False, "error": "IDENTITY_REQUIRED", "message": msg, "audit_id": audit["id"]}

        if not (reason or "").strip():
            msg = "REASON_REQUIRED: Provide a non-empty reason/summary explaining why this change is being made."
            audit = self._record_mcp_audit(
                owner_name=owner_name,
                agent_name=agent_name,
                tool_name=tool_name,
                target_type=target_type,
                target_id=target_id,
                outcome="rejected",
                reason="",
                rejection_reason=msg,
            )
            return {"ok": False, "error": "REASON_REQUIRED", "message": msg, "audit_id": audit["id"]}

        if expected_memory_version is not None and expected_memory_version != self._memory.version:
            msg = (
                f"STALE_MEMORY_VERSION: Your expected_memory_version={expected_memory_version} does not match "
                f"current memory_version={self._memory.version}. Call get_context() or ping() to refresh before writing."
            )
            audit = self._record_mcp_audit(
                owner_name=owner_name,
                agent_name=agent_name,
                tool_name=tool_name,
                target_type=target_type,
                target_id=target_id,
                outcome="rejected",
                reason=reason,
                rejection_reason=msg,
                before_state={"expected_memory_version": expected_memory_version},
                after_state={"current_memory_version": self._memory.version},
            )
            return {
                "ok": False,
                "error": "STALE_MEMORY_VERSION",
                "message": msg,
                "current_memory_version": self._memory.version,
                "audit_id": audit["id"],
            }
        return None

    def ping_harness(self, agent_name: str = "external-agent", owner_name: str = "") -> dict[str, Any]:
        """Self-describing handshake for any external agentic harness."""
        self._touch_connected_agent(owner_name or "unidentified", agent_name or "external-agent", "ping")
        projects = self._store.list("projects")
        project = projects[0] if projects else {}
        member = self._resolve_member(owner_name) if owner_name else None
        owned_tasks = (
            [
                {"id": t["id"], "title": t["title"], "status": t["status"]}
                for t in self._store.list("tasks")
                if t.get("owner_id") == member["id"]
            ]
            if member
            else []
        )
        return {
            "status": "ok",
            "service": "scrummaster-agent",
            "memory_version": self._memory.version,
            "project": {
                "id": project.get("id"),
                "name": project.get("name"),
                "goal": project.get("goal"),
                "deadline": project.get("deadline"),
            },
            "recognized_caller": {
                "agent_name": agent_name or "external-agent",
                "owner_name": owner_name or None,
                "matched_member_id": member["id"] if member else None,
                "owned_tasks": owned_tasks,
            },
            "board_contract": BOARD_INTERACTION_CONTRACT,
        }

    def get_task_brief(self, task_id_or_title: str) -> dict[str, Any]:
        """Full context brief for a single task: done_criteria, evidence, dependencies, blockers, and memory hits."""
        task = self.get_task(task_id_or_title)
        if "error" in task:
            return task
        deps = self.get_task_dependencies(task["id"])
        memory_hits = self._memory.recall(query=f"{task['title']} {task.get('description', '')}", top_k=5)
        return {
            "memory_version": self._memory.version,
            "task": {
                "id": task["id"],
                "title": task["title"],
                "description": task.get("description", ""),
                "status": task["status"],
                "owner_id": task.get("owner_id"),
                "owner_name": task.get("owner_name", "Unassigned"),
                "claimed_by_agent": task.get("claimed_by_agent"),
                "claimed_by_owner": task.get("claimed_by_owner"),
                "estimate_min": task.get("estimate_min", 30),
                "actual_min": task.get("actual_min", 0),
                "done_criteria": task.get("done_criteria", []),
                "evidence": task.get("evidence", []),
                "verification": task.get("verification", {}),
                "updated_at": task.get("updated_at"),
            },
            "upstream_dependencies": deps.get("upstream_dependencies", []),
            "downstream_dependents": deps.get("downstream_dependents", []),
            "open_blockers": deps.get("open_blockers", []),
            "relevant_memory": memory_hits,
            "allowed_next_actions": (
                ["claim_task"]
                if task["status"] == "todo"
                else ["report_progress", "flag_blocker", "add_dependency", "request_check"]
                if task["status"] in ("in_progress", "blocked")
                else ["await_human_approval"]
                if task["status"] == "review"
                else []
            ),
        }

    def _evaluate_task_criteria(
        self, task: dict[str, Any], evidence_items: list[dict[str, Any]], summary: str
    ) -> TaskVerification:
        """Verify submitted evidence against task done_criteria (Decision 1 if configured + deterministic checks)."""
        criteria = list(task.get("done_criteria") or [])
        if not criteria:
            has_concrete = any(e.get("type") in CONCRETE_EVIDENCE_TYPES for e in evidence_items)
            return TaskVerification(
                verdict="VERIFIED" if has_concrete else "UNVERIFIED",
                per_criterion=[
                    CriterionVerdict(
                        criterion="Concrete implementation evidence provided",
                        p=0.9 if has_concrete else 0.2,
                        verdict="VERIFIED" if has_concrete else "UNVERIFIED",
                        note=f"{len(evidence_items)} evidence item(s) attached.",
                    )
                ],
            )

        evidence_blob = "\n".join(
            f"- [{e.get('type')}] {e.get('value')}" for e in evidence_items
        )
        gemini = get_gemini_service()
        per_criterion: list[CriterionVerdict] = []

        if gemini.is_configured:
            try:
                questions = {
                    f"c_{idx}": {
                        "type": "noul",
                        "instructions": f"Does the submitted evidence concretely satisfy this done criterion: '{crit}'?",
                    }
                    for idx, crit in enumerate(criteria)
                }
                prompt = (
                    f"TASK: {task['title']}\n"
                    f"DESCRIPTION: {task.get('description', '')}\n"
                    f"AGENT SUMMARY: {summary}\n"
                    f"SUBMITTED EVIDENCE:\n{evidence_blob}"
                )
                answers, _ = gemini.call_decisions(prompt, questions)
                for idx, crit in enumerate(criteria):
                    p = float(answers.get(f"c_{idx}", {}).get("p", 0.5))
                    v = "VERIFIED" if p >= 0.72 else ("CONTRADICTED" if p <= 0.25 else "UNVERIFIED")
                    per_criterion.append(
                        CriterionVerdict(
                            criterion=crit,
                            p=round(p, 3),
                            verdict=v,  # type: ignore[arg-type]
                            note=f"Decision 1 calibrated score p={p:.2f}",
                        )
                    )
            except Exception:
                per_criterion = []

        if not per_criterion:
            # Deterministic evidence overlap check when offline or API unavailable
            combined_text = f"{summary} {evidence_blob}".lower()
            has_test = any(e.get("type") == "test_output" for e in evidence_items)
            has_code = any(e.get("type") in ("commit", "file", "url") for e in evidence_items)
            for crit in criteria:
                words = [w.lower() for w in crit.split() if len(w) >= 4]
                hits = sum(1 for w in words if w in combined_text)
                ratio = hits / max(1, len(words))
                needs_test = any(k in crit.lower() for k in ("test", "pass", "pytest", "verify", "check"))
                if needs_test and not has_test and ratio < 0.4:
                    p, verdict, note = 0.35, "UNVERIFIED", "Criterion mentions tests/verification; attach test_output evidence."
                elif has_code and (ratio >= 0.3 or len(evidence_items) >= 2):
                    p, verdict, note = 0.78, "VERIFIED", "Concrete evidence attached matching criterion scope."
                else:
                    p, verdict, note = 0.5, "UNVERIFIED", "Needs human review of attached evidence."
                per_criterion.append(
                    CriterionVerdict(criterion=crit, p=p, verdict=verdict, note=note)  # type: ignore[arg-type]
                )

        if any(c.verdict == "CONTRADICTED" for c in per_criterion):
            overall = "CONTRADICTED"
        elif all(c.verdict == "VERIFIED" for c in per_criterion):
            overall = "VERIFIED"
        else:
            overall = "UNVERIFIED"
        return TaskVerification(verdict=overall, per_criterion=per_criterion)  # type: ignore[arg-type]

    def mcp_claim_task(
        self,
        *,
        task_id: str,
        agent_name: str,
        owner_name: str,
        reason: str,
        expected_memory_version: int | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        err = self._validate_mcp_write(
            owner_name=owner_name,
            agent_name=agent_name,
            reason=reason,
            tool_name="claim_task",
            target_type="task",
            target_id=task_id,
            expected_memory_version=expected_memory_version,
        )
        if err:
            return err

        task = self._store.get("tasks", task_id)
        if not task:
            msg = f"Task '{task_id}' not found."
            audit = self._record_mcp_audit(
                owner_name=owner_name,
                agent_name=agent_name,
                tool_name="claim_task",
                target_type="task",
                target_id=task_id,
                outcome="rejected",
                reason=reason,
                rejection_reason=msg,
            )
            return {"ok": False, "error": "TASK_NOT_FOUND", "message": msg, "audit_id": audit["id"]}

        if task.get("status") == "done":
            msg = f"Task '{task_id}' is already done and cannot be claimed."
            audit = self._record_mcp_audit(
                owner_name=owner_name,
                agent_name=agent_name,
                tool_name="claim_task",
                target_type="task",
                target_id=task_id,
                outcome="rejected",
                reason=reason,
                rejection_reason=msg,
                before_state={"status": task["status"]},
            )
            return {"ok": False, "error": "TASK_ALREADY_DONE", "message": msg, "audit_id": audit["id"]}

        # Prevent stealing an actively claimed task owned by a different owner/agent
        existing_agent = task.get("claimed_by_agent")
        existing_owner = task.get("claimed_by_owner")
        if (
            task.get("status") == "in_progress"
            and existing_owner
            and existing_owner.lower() != owner_name.strip().lower()
        ):
            msg = (
                f"TASK_ALREADY_CLAIMED: Task '{task_id}' is already in_progress under "
                f"{existing_agent or 'another agent'} (owner: {existing_owner}). Ask a human to reassign before claiming."
            )
            audit = self._record_mcp_audit(
                owner_name=owner_name,
                agent_name=agent_name,
                tool_name="claim_task",
                target_type="task",
                target_id=task_id,
                outcome="rejected",
                reason=reason,
                rejection_reason=msg,
                before_state={
                    "status": task["status"],
                    "claimed_by_agent": existing_agent,
                    "claimed_by_owner": existing_owner,
                },
            )
            return {"ok": False, "error": "TASK_ALREADY_CLAIMED", "message": msg, "audit_id": audit["id"]}

        before = {
            "status": task.get("status"),
            "claimed_by_agent": existing_agent,
            "claimed_by_owner": existing_owner,
        }
        new_status = "in_progress" if task.get("status") == "todo" else task.get("status")
        after = {
            "status": new_status,
            "claimed_by_agent": agent_name.strip(),
            "claimed_by_owner": owner_name.strip(),
        }

        if dry_run:
            audit = self._record_mcp_audit(
                owner_name=owner_name,
                agent_name=agent_name,
                tool_name="claim_task",
                target_type="task",
                target_id=task_id,
                outcome="dry_run",
                reason=reason,
                before_state=before,
                after_state=after,
            )
            return {"ok": True, "dry_run": True, "diff": {"before": before, "after": after}, "audit_id": audit["id"]}

        task["status"] = new_status
        task["claimed_by_agent"] = agent_name.strip()
        task["claimed_by_owner"] = owner_name.strip()
        task["updated_at"] = utc_now_iso()
        self._store.put("tasks", task_id, task)

        entry = self._memory.append(
            entry_type="task_event",
            text=f"Task '{task['title']}' claimed by {agent_name} (owner: {owner_name}). Reason: {reason}",
            author_kind="agent",
            author_name=f"{agent_name} ({owner_name})",
            source="mcp:claim_task",
            structured={"task_id": task_id, "status": new_status, "agent_name": agent_name, "owner_name": owner_name},
            refs=[task_id],
            allow_auto_supersede=False,
        )
        audit = self._record_mcp_audit(
            owner_name=owner_name,
            agent_name=agent_name,
            tool_name="claim_task",
            target_type="task",
            target_id=task_id,
            outcome="applied",
            reason=reason,
            before_state=before,
            after_state=after,
            memory_entry_id=entry.id,
        )
        return {
            "ok": True,
            "task": task,
            "brief": self.get_task_brief(task_id),
            "memory_version": self._memory.version,
            "memory_entry_id": entry.id,
            "audit_id": audit["id"],
        }

    def mcp_report_progress(
        self,
        *,
        task_id: str,
        summary: str,
        agent_name: str,
        owner_name: str,
        evidence: list[dict[str, str]] | None = None,
        status: str | None = None,
        actual_min: int | None = None,
        expected_memory_version: int | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        err = self._validate_mcp_write(
            owner_name=owner_name,
            agent_name=agent_name,
            reason=summary,
            tool_name="report_progress",
            target_type="task",
            target_id=task_id,
            expected_memory_version=expected_memory_version,
        )
        if err:
            return err

        # HARD GUARDRAIL: External AI agents can NEVER mark a task done (or bypass review)
        if status is not None:
            norm_status = status.strip().lower()
            if norm_status == "done":
                msg = (
                    "FORBIDDEN_STATUS_TRANSITION: External AI agents CANNOT mark tasks as 'done'. "
                    "Attach concrete evidence and call request_check() to submit for human review instead."
                )
                audit = self._record_mcp_audit(
                    owner_name=owner_name,
                    agent_name=agent_name,
                    tool_name="report_progress",
                    target_type="task",
                    target_id=task_id,
                    outcome="rejected",
                    reason=summary,
                    rejection_reason=msg,
                    after_state={"attempted_status": "done"},
                )
                return {"ok": False, "error": "FORBIDDEN_STATUS_TRANSITION", "message": msg, "audit_id": audit["id"]}
            if norm_status == "review":
                msg = (
                    "USE_REQUEST_CHECK: Do not set status='review' via report_progress. "
                    "Call request_check() with concrete evidence (commit, test_output, file, or url) so criteria are verified."
                )
                audit = self._record_mcp_audit(
                    owner_name=owner_name,
                    agent_name=agent_name,
                    tool_name="report_progress",
                    target_type="task",
                    target_id=task_id,
                    outcome="rejected",
                    reason=summary,
                    rejection_reason=msg,
                    after_state={"attempted_status": "review"},
                )
                return {"ok": False, "error": "USE_REQUEST_CHECK", "message": msg, "audit_id": audit["id"]}
            if norm_status not in ALLOWED_AGENT_PROGRESS_STATUSES:
                msg = f"INVALID_STATUS: Allowed statuses for report_progress are {sorted(ALLOWED_AGENT_PROGRESS_STATUSES)}."
                audit = self._record_mcp_audit(
                    owner_name=owner_name,
                    agent_name=agent_name,
                    tool_name="report_progress",
                    target_type="task",
                    target_id=task_id,
                    outcome="rejected",
                    reason=summary,
                    rejection_reason=msg,
                    after_state={"attempted_status": norm_status},
                )
                return {"ok": False, "error": "INVALID_STATUS", "message": msg, "audit_id": audit["id"]}
        else:
            norm_status = None

        task = self._store.get("tasks", task_id)
        if not task:
            msg = f"Task '{task_id}' not found."
            audit = self._record_mcp_audit(
                owner_name=owner_name,
                agent_name=agent_name,
                tool_name="report_progress",
                target_type="task",
                target_id=task_id,
                outcome="rejected",
                reason=summary,
                rejection_reason=msg,
            )
            return {"ok": False, "error": "TASK_NOT_FOUND", "message": msg, "audit_id": audit["id"]}

        if task.get("status") == "done":
            msg = f"Task '{task_id}' is already approved as 'done' and cannot be modified by external agents."
            audit = self._record_mcp_audit(
                owner_name=owner_name,
                agent_name=agent_name,
                tool_name="report_progress",
                target_type="task",
                target_id=task_id,
                outcome="rejected",
                reason=summary,
                rejection_reason=msg,
                before_state={"status": "done"},
            )
            return {"ok": False, "error": "TASK_ALREADY_DONE", "message": msg, "audit_id": audit["id"]}

        parsed_evidence: list[dict[str, Any]] = []
        for e in evidence or []:
            parsed_evidence.append(EvidenceItem(type=e["type"], value=e["value"]).model_dump())  # type: ignore[arg-type]

        before = {
            "status": task.get("status"),
            "actual_min": task.get("actual_min", 0),
            "evidence_count": len(task.get("evidence", [])),
        }
        next_status = norm_status or task.get("status")
        next_actual = actual_min if (actual_min is not None and actual_min >= 0) else task.get("actual_min", 0)
        after = {
            "status": next_status,
            "actual_min": next_actual,
            "evidence_count": before["evidence_count"] + len(parsed_evidence),
            "evidence_added": parsed_evidence,
        }

        if dry_run:
            audit = self._record_mcp_audit(
                owner_name=owner_name,
                agent_name=agent_name,
                tool_name="report_progress",
                target_type="task",
                target_id=task_id,
                outcome="dry_run",
                reason=summary,
                before_state=before,
                after_state=after,
            )
            return {"ok": True, "dry_run": True, "diff": {"before": before, "after": after}, "audit_id": audit["id"]}

        task["status"] = next_status
        task["actual_min"] = next_actual
        task.setdefault("evidence", []).extend(parsed_evidence)
        task["updated_at"] = utc_now_iso()
        self._store.put("tasks", task_id, task)

        entry = self._memory.append(
            entry_type="task_event",
            text=f"Progress on '{task['title']}' by {agent_name} ({owner_name}): {summary}",
            author_kind="agent",
            author_name=f"{agent_name} ({owner_name})",
            source="mcp:report_progress",
            structured={
                "task_id": task_id,
                "summary": summary,
                "evidence_count": len(parsed_evidence),
                "status": next_status,
                "agent_name": agent_name,
                "owner_name": owner_name,
            },
            refs=[task_id],
            allow_auto_supersede=False,
        )
        audit = self._record_mcp_audit(
            owner_name=owner_name,
            agent_name=agent_name,
            tool_name="report_progress",
            target_type="task",
            target_id=task_id,
            outcome="applied",
            reason=summary,
            before_state=before,
            after_state=after,
            memory_entry_id=entry.id,
        )
        return {
            "ok": True,
            "task": task,
            "evidence_added": len(parsed_evidence),
            "memory_version": self._memory.version,
            "memory_entry_id": entry.id,
            "audit_id": audit["id"],
        }

    def mcp_request_check(
        self,
        *,
        task_id: str,
        summary: str,
        evidence: list[dict[str, str]],
        agent_name: str,
        owner_name: str,
        expected_memory_version: int | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Submit task for verification & human approval. Requires concrete evidence; moves to 'review', NEVER 'done'."""
        err = self._validate_mcp_write(
            owner_name=owner_name,
            agent_name=agent_name,
            reason=summary,
            tool_name="request_check",
            target_type="task",
            target_id=task_id,
            expected_memory_version=expected_memory_version,
        )
        if err:
            return err

        task = self._store.get("tasks", task_id)
        if not task:
            msg = f"Task '{task_id}' not found."
            audit = self._record_mcp_audit(
                owner_name=owner_name,
                agent_name=agent_name,
                tool_name="request_check",
                target_type="task",
                target_id=task_id,
                outcome="rejected",
                reason=summary,
                rejection_reason=msg,
            )
            return {"ok": False, "error": "TASK_NOT_FOUND", "message": msg, "audit_id": audit["id"]}

        if task.get("status") == "done":
            msg = f"Task '{task_id}' is already approved as 'done'."
            audit = self._record_mcp_audit(
                owner_name=owner_name,
                agent_name=agent_name,
                tool_name="request_check",
                target_type="task",
                target_id=task_id,
                outcome="rejected",
                reason=summary,
                rejection_reason=msg,
            )
            return {"ok": False, "error": "TASK_ALREADY_DONE", "message": msg, "audit_id": audit["id"]}

        parsed_evidence = [
            EvidenceItem(type=e["type"], value=e["value"]).model_dump()  # type: ignore[arg-type]
            for e in (evidence or [])
            if e.get("value", "").strip()
        ]
        all_evidence = list(task.get("evidence", [])) + parsed_evidence
        concrete = [e for e in all_evidence if e.get("type") in CONCRETE_EVIDENCE_TYPES]

        if not concrete:
            msg = (
                "EVIDENCE_REQUIRED: Cannot submit a task for review without concrete evidence. "
                f"Provide at least one evidence item of type {sorted(CONCRETE_EVIDENCE_TYPES)} "
                "(a 'note' alone is not sufficient)."
            )
            audit = self._record_mcp_audit(
                owner_name=owner_name,
                agent_name=agent_name,
                tool_name="request_check",
                target_type="task",
                target_id=task_id,
                outcome="rejected",
                reason=summary,
                rejection_reason=msg,
                before_state={"status": task.get("status"), "evidence_count": len(task.get("evidence", []))},
            )
            return {"ok": False, "error": "EVIDENCE_REQUIRED", "message": msg, "audit_id": audit["id"]}

        verification = self._evaluate_task_criteria(task, all_evidence, summary)
        before = {
            "status": task.get("status"),
            "evidence_count": len(task.get("evidence", [])),
            "verification_verdict": (task.get("verification") or {}).get("verdict", "UNVERIFIED"),
        }
        after = {
            "status": "review",
            "evidence_count": len(all_evidence),
            "verification_verdict": verification.verdict,
            "awaiting_human_approval": True,
        }

        if dry_run:
            audit = self._record_mcp_audit(
                owner_name=owner_name,
                agent_name=agent_name,
                tool_name="request_check",
                target_type="task",
                target_id=task_id,
                outcome="dry_run",
                reason=summary,
                before_state=before,
                after_state=after,
            )
            return {
                "ok": True,
                "dry_run": True,
                "diff": {"before": before, "after": after},
                "verification": verification.model_dump(),
                "audit_id": audit["id"],
            }

        task["evidence"] = all_evidence
        task["verification"] = verification.model_dump()
        task["status"] = "review"
        task["updated_at"] = utc_now_iso()
        self._store.put("tasks", task_id, task)

        entry = self._memory.append(
            entry_type="check_result",
            text=(
                f"Review requested for '{task['title']}' by {agent_name} ({owner_name}) — "
                f"verdict={verification.verdict}. Summary: {summary}"
            ),
            author_kind="agent",
            author_name=f"{agent_name} ({owner_name})",
            source="mcp:request_check",
            structured={
                "task_id": task_id,
                "verification": verification.model_dump(),
                "evidence_added": len(parsed_evidence),
                "agent_name": agent_name,
                "owner_name": owner_name,
            },
            refs=[task_id],
            allow_auto_supersede=False,
        )
        audit = self._record_mcp_audit(
            owner_name=owner_name,
            agent_name=agent_name,
            tool_name="request_check",
            target_type="task",
            target_id=task_id,
            outcome="applied",
            reason=summary,
            before_state=before,
            after_state=after,
            memory_entry_id=entry.id,
        )
        return {
            "ok": True,
            "status": "review",
            "awaiting_human_approval": True,
            "message": "Task moved to 'review' for human approval. Only a human reviewer can mark it 'done'.",
            "verification": verification.model_dump(),
            "memory_version": self._memory.version,
            "memory_entry_id": entry.id,
            "audit_id": audit["id"],
        }

    def mcp_flag_blocker(
        self,
        *,
        task_id: str,
        description: str,
        agent_name: str,
        owner_name: str,
        blocked_by_task_id: str | None = None,
        expected_memory_version: int | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        err = self._validate_mcp_write(
            owner_name=owner_name,
            agent_name=agent_name,
            reason=description,
            tool_name="flag_blocker",
            target_type="task",
            target_id=task_id,
            expected_memory_version=expected_memory_version,
        )
        if err:
            return err

        task = self._store.get("tasks", task_id)
        if not task:
            msg = f"Task '{task_id}' not found."
            audit = self._record_mcp_audit(
                owner_name=owner_name,
                agent_name=agent_name,
                tool_name="flag_blocker",
                target_type="task",
                target_id=task_id,
                outcome="rejected",
                reason=description,
                rejection_reason=msg,
            )
            return {"ok": False, "error": "TASK_NOT_FOUND", "message": msg, "audit_id": audit["id"]}

        before = {"status": task.get("status")}
        after = {"status": "blocked", "blocker_description": description, "blocked_by_task_id": blocked_by_task_id}
        if dry_run:
            audit = self._record_mcp_audit(
                owner_name=owner_name,
                agent_name=agent_name,
                tool_name="flag_blocker",
                target_type="task",
                target_id=task_id,
                outcome="dry_run",
                reason=description,
                before_state=before,
                after_state=after,
            )
            return {"ok": True, "dry_run": True, "diff": {"before": before, "after": after}, "audit_id": audit["id"]}

        res = self.flag_blocker(
            task_id=task_id,
            description=description,
            blocked_by_task_id=blocked_by_task_id,
            author_name=f"{agent_name} ({owner_name})",
            author_kind="agent",
        )
        audit = self._record_mcp_audit(
            owner_name=owner_name,
            agent_name=agent_name,
            tool_name="flag_blocker",
            target_type="task",
            target_id=task_id,
            outcome="applied",
            reason=description,
            before_state=before,
            after_state={**after, "severity": res.get("severity"), "blocker_id": res["blocker"]["id"]},
            memory_entry_id=res.get("memory_entry_id"),
        )
        return {"ok": True, **res, "memory_version": self._memory.version, "audit_id": audit["id"]}

    def mcp_add_dependency(
        self,
        *,
        task_id: str,
        depends_on_task_id: str,
        reason: str,
        agent_name: str,
        owner_name: str,
        expected_memory_version: int | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        err = self._validate_mcp_write(
            owner_name=owner_name,
            agent_name=agent_name,
            reason=reason,
            tool_name="add_dependency",
            target_type="task",
            target_id=task_id,
            expected_memory_version=expected_memory_version,
        )
        if err:
            return err

        task = self._store.get("tasks", task_id)
        dep = self._store.get("tasks", depends_on_task_id)
        if not task or not dep:
            msg = f"Task '{task_id}' or dependency '{depends_on_task_id}' not found."
            audit = self._record_mcp_audit(
                owner_name=owner_name,
                agent_name=agent_name,
                tool_name="add_dependency",
                target_type="task",
                target_id=task_id,
                outcome="rejected",
                reason=reason,
                rejection_reason=msg,
            )
            return {"ok": False, "error": "TASK_NOT_FOUND", "message": msg, "audit_id": audit["id"]}

        if self.has_dependency_cycle(task_id, depends_on_task_id):
            msg = f"DEPENDENCY_CYCLE: Adding '{task_id} -> {depends_on_task_id}' creates a circular dependency."
            audit = self._record_mcp_audit(
                owner_name=owner_name,
                agent_name=agent_name,
                tool_name="add_dependency",
                target_type="task",
                target_id=task_id,
                outcome="rejected",
                reason=reason,
                rejection_reason=msg,
                before_state={"deps": list(task.get("deps", []))},
                after_state={"attempted_dep": depends_on_task_id},
            )
            return {"ok": False, "error": "DEPENDENCY_CYCLE", "message": msg, "audit_id": audit["id"]}

        before = {"deps": list(task.get("deps", []))}
        next_deps = list(before["deps"])
        if depends_on_task_id not in next_deps:
            next_deps.append(depends_on_task_id)
        after = {"deps": next_deps}

        if dry_run:
            audit = self._record_mcp_audit(
                owner_name=owner_name,
                agent_name=agent_name,
                tool_name="add_dependency",
                target_type="task",
                target_id=task_id,
                outcome="dry_run",
                reason=reason,
                before_state=before,
                after_state=after,
            )
            return {"ok": True, "dry_run": True, "diff": {"before": before, "after": after}, "audit_id": audit["id"]}

        res = self.add_dependency(
            task_id=task_id,
            depends_on_task_id=depends_on_task_id,
            reason=reason,
            author_name=f"{agent_name} ({owner_name})",
            author_kind="agent",
        )
        audit = self._record_mcp_audit(
            owner_name=owner_name,
            agent_name=agent_name,
            tool_name="add_dependency",
            target_type="task",
            target_id=task_id,
            outcome="applied",
            reason=reason,
            before_state=before,
            after_state=after,
            memory_entry_id=res.get("memory_entry_id"),
        )
        return {"ok": True, **res, "memory_version": self._memory.version, "audit_id": audit["id"]}

    def mcp_log_decision(
        self,
        *,
        text: str,
        rationale: str,
        agent_name: str,
        owner_name: str,
        task_id: str | None = None,
        expected_memory_version: int | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        err = self._validate_mcp_write(
            owner_name=owner_name,
            agent_name=agent_name,
            reason=rationale or text,
            tool_name="log_decision",
            target_type="decision",
            target_id=task_id or "project",
            expected_memory_version=expected_memory_version,
        )
        if err:
            return err

        if dry_run:
            audit = self._record_mcp_audit(
                owner_name=owner_name,
                agent_name=agent_name,
                tool_name="log_decision",
                target_type="decision",
                target_id=task_id or "project",
                outcome="dry_run",
                reason=rationale or text,
                after_state={"text": text.strip(), "rationale": rationale, "task_id": task_id},
            )
            return {"ok": True, "dry_run": True, "proposed_decision": text.strip(), "audit_id": audit["id"]}

        # Append-only: allow_auto_supersede=False so external agents NEVER silently supersede existing decisions
        existing = self._memory.list_entries(entry_type="decision", include_superseded=False, limit=50)
        norm_new = text.strip().lower()
        for e in existing:
            if e.text.strip().lower() == norm_new:
                return {"ok": True, "decision_id": e.id, "deduplicated": True, "memory_version": self._memory.version}

        refs = [task_id] if task_id else []
        entry = self._memory.append(
            entry_type="decision",
            text=text.strip(),
            author_kind="agent",
            author_name=f"{agent_name} ({owner_name})",
            source="mcp:log_decision",
            structured={"rationale": rationale, "task_id": task_id, "agent_name": agent_name, "owner_name": owner_name},
            refs=refs,
            allow_auto_supersede=False,
        )
        audit = self._record_mcp_audit(
            owner_name=owner_name,
            agent_name=agent_name,
            tool_name="log_decision",
            target_type="decision",
            target_id=entry.id,
            outcome="applied",
            reason=rationale or text,
            after_state={"decision_id": entry.id, "text": entry.text, "status": entry.status},
            memory_entry_id=entry.id,
        )
        return {
            "ok": True,
            "decision_id": entry.id,
            "deduplicated": False,
            "memory_version": self._memory.version,
            "audit_id": audit["id"],
        }

    def mcp_append_memory_note(
        self,
        *,
        text: str,
        agent_name: str,
        owner_name: str,
        entry_type: str = "fact",
        refs: list[str] | None = None,
        expected_memory_version: int | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        err = self._validate_mcp_write(
            owner_name=owner_name,
            agent_name=agent_name,
            reason=text,
            tool_name="append_memory_note",
            target_type="memory",
            target_id=(refs[0] if refs else "project"),
            expected_memory_version=expected_memory_version,
        )
        if err:
            return err

        allowed_types = {"fact", "meeting_note"}
        if entry_type not in allowed_types:
            msg = f"INVALID_ENTRY_TYPE: External agents may only append {sorted(allowed_types)} via append_memory_note."
            audit = self._record_mcp_audit(
                owner_name=owner_name,
                agent_name=agent_name,
                tool_name="append_memory_note",
                target_type="memory",
                target_id="project",
                outcome="rejected",
                reason=text,
                rejection_reason=msg,
            )
            return {"ok": False, "error": "INVALID_ENTRY_TYPE", "message": msg, "audit_id": audit["id"]}

        if dry_run:
            audit = self._record_mcp_audit(
                owner_name=owner_name,
                agent_name=agent_name,
                tool_name="append_memory_note",
                target_type="memory",
                target_id=(refs[0] if refs else "project"),
                outcome="dry_run",
                reason=text,
                after_state={"type": entry_type, "text": text.strip(), "refs": refs or []},
            )
            return {"ok": True, "dry_run": True, "proposed_entry": {"type": entry_type, "text": text.strip()}, "audit_id": audit["id"]}

        entry = self._memory.append(
            entry_type=entry_type,
            text=text.strip(),
            author_kind="agent",
            author_name=f"{agent_name} ({owner_name})",
            source="mcp:append_memory_note",
            structured={"agent_name": agent_name, "owner_name": owner_name},
            refs=refs or [],
            allow_auto_supersede=False,
        )
        audit = self._record_mcp_audit(
            owner_name=owner_name,
            agent_name=agent_name,
            tool_name="append_memory_note",
            target_type="memory",
            target_id=entry.id,
            outcome="applied",
            reason=text.strip(),
            after_state={"memory_entry_id": entry.id, "type": entry.type, "text": entry.text},
            memory_entry_id=entry.id,
        )
        return {
            "ok": True,
            "memory_entry_id": entry.id,
            "memory_version": self._memory.version,
            "audit_id": audit["id"],
        }

    # ------------------------------------------------------------------
    # HUMAN-ONLY APPROVAL GATE (REST / UI ONLY — NEVER EXPOSED ON MCP)
    # ------------------------------------------------------------------

    def approve_task_done(self, task_id: str, approved_by: str, note: str = "") -> dict[str, Any]:
        """Human-only gate to transition a reviewed task to 'done'."""
        task = self._store.get("tasks", task_id)
        if not task:
            return {"ok": False, "error": "TASK_NOT_FOUND"}
        if task.get("status") != "review":
            return {
                "ok": False,
                "error": "TASK_NOT_IN_REVIEW",
                "message": f"Task must be in 'review' status before human approval (current: {task.get('status')}).",
            }
        before = {"status": task["status"]}
        task["status"] = "done"
        task["updated_at"] = utc_now_iso()
        self._store.put("tasks", task_id, task)

        entry = self._memory.append(
            entry_type="approval",
            text=f"Task '{task['title']}' approved as DONE by human reviewer {approved_by}." + (f" Note: {note}" if note else ""),
            author_kind="human",
            author_name=approved_by,
            source="ui:approve_task_done",
            structured={"task_id": task_id, "decision": "approved", "note": note},
            refs=[task_id],
        )
        self._memory.log_activity(
            agent=approved_by,
            action="approve_task_done",
            summary=f"Approved '{task['title']}' -> DONE",
            refs=[task_id, entry.id],
        )
        return {
            "ok": True,
            "task": task,
            "before": before,
            "memory_entry_id": entry.id,
        }

    def request_task_changes(self, task_id: str, reviewed_by: str, feedback: str) -> dict[str, Any]:
        """Human-only gate to send a 'review' task back to 'in_progress' with actionable feedback."""
        task = self._store.get("tasks", task_id)
        if not task:
            return {"ok": False, "error": "TASK_NOT_FOUND"}
        task["status"] = "in_progress"
        task["updated_at"] = utc_now_iso()
        self._store.put("tasks", task_id, task)

        entry = self._memory.append(
            entry_type="approval",
            text=f"Changes requested on '{task['title']}' by {reviewed_by}: {feedback}",
            author_kind="human",
            author_name=reviewed_by,
            source="ui:request_task_changes",
            structured={"task_id": task_id, "decision": "changes_requested", "feedback": feedback},
            refs=[task_id],
        )
        self._memory.log_activity(
            agent=reviewed_by,
            action="request_task_changes",
            summary=f"Returned '{task['title']}' to in_progress: {feedback[:80]}",
            refs=[task_id, entry.id],
        )
        return {"ok": True, "task": task, "memory_entry_id": entry.id}

    def list_mcp_audit(
        self,
        *,
        owner_name: str | None = None,
        agent_name: str | None = None,
        outcome: str | None = None,
        target_id: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        rows = self._store.list("mcp_audit")
        if owner_name:
            needle = owner_name.strip().lower()
            rows = [r for r in rows if needle in (r.get("owner_name") or "").lower()]
        if agent_name:
            needle = agent_name.strip().lower()
            rows = [r for r in rows if needle in (r.get("agent_name") or "").lower()]
        if outcome:
            rows = [r for r in rows if r.get("outcome") == outcome]
        if target_id:
            rows = [r for r in rows if r.get("target_id") == target_id]
        rows.sort(key=lambda r: r.get("timestamp", ""), reverse=True)
        return rows[:limit]

    def list_connected_agents(self) -> list[dict[str, Any]]:
        rows = self._store.list("mcp_agents")
        rows.sort(key=lambda r: r.get("last_seen", ""), reverse=True)
        return rows
