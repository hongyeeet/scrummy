"""F4 — Event-sourced Shared Project Memory (source of truth for all agents)."""

from __future__ import annotations

import logging
from typing import Any

from app.gemini_client import get_gemini_service
from app.models import ActivityEvent, MemoryAuthor, MemoryEntry
from app.store.memory_store import Store, VersionConflictError

logger = logging.getLogger(__name__)


class SharedMemory:
    """Append-only project memory with optimistic concurrency, provenance, and Argon digests."""

    DIGEST_INTERVAL = 20

    def __init__(self, store: Store) -> None:
        self._store = store

    @property
    def version(self) -> int:
        return self._store.get_memory_version()

    def append(
        self,
        entry_type: str,
        text: str,
        author_kind: str,
        author_name: str,
        source: str,
        structured: dict[str, Any] | None = None,
        refs: list[str] | None = None,
        confidence: float = 1.0,
        supersedes_id: str | None = None,
        base_version: int | None = None,
        auto_merge_on_conflict: bool = True,
    ) -> MemoryEntry:
        """Append a MemoryEntry with optimistic concurrency and optional supersede tracking."""
        entry = MemoryEntry(
            type=entry_type,  # type: ignore[arg-type]
            text=text,
            structured=structured or {},
            refs=refs or [],
            author=MemoryAuthor(kind=author_kind, name=author_name),  # type: ignore[arg-type]
            source=source,
            confidence=confidence,
            supersedes_id=supersedes_id,
        )

        try:
            saved_dict = self._store.append_memory(entry.model_dump(), base_version=base_version)
        except VersionConflictError:
            if not auto_merge_on_conflict:
                raise
            # Re-read latest version and append cleanly (append-only merge)
            saved_dict = self._store.append_memory(entry.model_dump(), base_version=None)

        if supersedes_id:
            self._store.update_memory_status(supersedes_id, "superseded")

        saved = MemoryEntry.model_validate(saved_dict)

        # Every 20 writes (excluding digests themselves), regenerate a concise Argon digest
        if saved.type != "digest" and saved.version % self.DIGEST_INTERVAL == 0:
            self._maybe_generate_digest()

        return saved

    def _maybe_generate_digest(self) -> None:
        entries = self.list_entries(limit=25)
        summary_lines = [f"[v{e.version} {e.type}] ({e.author.name}): {e.text}" for e in entries]
        digest_text = "Recent project memory digest:\n" + "\n".join(summary_lines[-10:])

        gemini = get_gemini_service()
        if gemini.is_configured:
            try:
                prompt = (
                    "Summarize the current project state, open blockers, key decisions, and active rules "
                    "in <= 120 words based strictly on these memory entries:\n\n"
                    + "\n".join(summary_lines)
                )
                digest_text, _ = gemini.call_argon_text(prompt, max_output_tokens=220)
            except Exception as exc:
                logger.warning("Digest generation with Argon skipped: %s", exc)

        digest = MemoryEntry(
            type="digest",
            text=digest_text,
            structured={"through_version": self.version},
            author=MemoryAuthor(kind="agent", name="memory-digest"),
            source="argon-digest",
        )
        self._store.append_memory(digest.model_dump())

    def list_entries(
        self,
        entry_type: str | None = None,
        author: str | None = None,
        ref: str | None = None,
        include_superseded: bool = True,
        limit: int = 100,
    ) -> list[MemoryEntry]:
        raw = self._store.list_memory()
        entries = [MemoryEntry.model_validate(item) for item in raw]
        if entry_type:
            entries = [e for e in entries if e.type == entry_type]
        if author:
            entries = [e for e in entries if e.author.name.lower() == author.lower()]
        if ref:
            entries = [e for e in entries if ref in e.refs]
        if not include_superseded:
            entries = [e for e in entries if e.status == "active"]
        return entries[-limit:]

    def get_diff(self, entry_id: str) -> dict[str, Any]:
        """Return supersede chain diff for a memory entry."""
        all_entries = {e.id: e for e in self.list_entries(limit=1000)}
        current = all_entries.get(entry_id)
        if not current:
            return {"error": "entry_not_found"}
        previous = all_entries.get(current.supersedes_id) if current.supersedes_id else None
        superseded_by = [e for e in all_entries.values() if e.supersedes_id == entry_id]
        return {
            "current": current.model_dump(),
            "supersedes": previous.model_dump() if previous else None,
            "superseded_by": [e.model_dump() for e in superseded_by],
        }

    def get_latest_digest(self) -> str:
        digests = self.list_entries(entry_type="digest", limit=1)
        return digests[-1].text if digests else "No digest generated yet."

    def get_context(self, project_id: str | None = None, caller_name: str | None = None) -> dict[str, Any]:
        """Return the compact context pack every agent reads before acting."""
        projects = self._store.list("projects")
        project = next((p for p in projects if not project_id or p["id"] == project_id), projects[0] if projects else None)
        sprints = self._store.list("sprints")
        members = self._store.list("members")
        tasks = self._store.list("tasks")
        blockers = [b for b in self._store.list("blockers") if b.get("status") == "open"]
        decisions = [e.model_dump() for e in self.list_entries(entry_type="decision", include_superseded=False, limit=20)]
        speaker_profiles = [
            e.structured for e in self.list_entries(entry_type="profile", include_superseded=False, limit=20)
            if e.structured.get("speaker_name")
        ]

        caller_tasks = []
        if caller_name:
            caller_member = next((m for m in members if m["name"].lower() == caller_name.lower()), None)
            if caller_member:
                caller_tasks = [t for t in tasks if t.get("owner_id") == caller_member["id"]]

        return {
            "memory_version": self.version,
            "project": project,
            "current_sprint": sprints[0] if sprints else None,
            "sprints": sprints,
            "members": members,
            "tasks": tasks,
            "open_blockers": blockers,
            "recent_decisions": decisions,
            "speaker_profiles": speaker_profiles,
            "memory_digest": self.get_latest_digest(),
            "caller_tasks": caller_tasks,
        }

    def log_activity(self, agent: str, action: str, summary: str, model: str = "", refs: list[str] | None = None) -> ActivityEvent:
        evt = ActivityEvent(agent=agent, model=model, action=action, summary=summary, refs=refs or [])
        self._store.append_activity(evt.model_dump())
        return evt
