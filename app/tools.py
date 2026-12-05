"""Shared Internal Tool Layer used by REST API, F2 Live Voice Agent, and F3 MCP Server."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.memory import SharedMemory
from app.models import (
    Blocker,
    EvidenceItem,
    ResolutionOption,
    Task,
    utc_now_iso,
)
from app.store.memory_store import Store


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
