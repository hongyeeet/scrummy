"""F4+ — Semantic & Graph-Based Event-Sourced Shared Project Memory."""

from __future__ import annotations

import logging
import math
import re
from datetime import datetime, timezone
from typing import Any

from app.gemini_client import get_gemini_service
from app.memory_graph import OntologyMemoryGraph
from app.models import ActivityEvent, MemoryAuthor, MemoryEntry, utc_now_iso
from app.store.memory_store import Store, VersionConflictError

logger = logging.getLogger(__name__)

_TOKEN_RE = re.compile(r"[a-zA-Z0-9_-]{3,}")
_PIVOT_CUES = (
    "instead of",
    "switch to",
    "switched to",
    "change to",
    "changed to",
    "replace",
    "no longer",
    "drop ",
    "move to",
    "use ",
)


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return max(0.0, min(1.0, dot / (na * nb)))


def _lexical_similarity(a: str, b: str) -> float:
    ta = set(w.lower() for w in _TOKEN_RE.findall(a))
    tb = set(w.lower() for w in _TOKEN_RE.findall(b))
    if not ta or not tb:
        return 0.0
    inter = len(ta & tb)
    union = len(ta | tb)
    return inter / union if union else 0.0


class SharedMemory:
    """Append-only semantic + ontology-backed project memory (source of truth)."""

    DIGEST_INTERVAL = 20
    STALE_MINUTES = 60

    def __init__(self, store: Store) -> None:
        self._store = store
        self.ontology = OntologyMemoryGraph(store)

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
        check_contradictions: bool = True,
        allow_auto_supersede: bool = True,
    ) -> MemoryEntry:
        """Append a MemoryEntry with embedding, contradiction check, ontology triples, and OCC."""
        gemini = get_gemini_service()
        embedding = gemini.embed_text(text) if entry_type != "digest" else []

        auto_superseded_id = supersedes_id
        disputed_target: MemoryEntry | None = None
        conflict_p = 0.0

        # Auto-detect contradiction / update on decisions & facts
        if check_contradictions and not auto_superseded_id and entry_type in ("decision", "fact"):
            match_entry, action, p_val = self._detect_contradiction(entry_type, text, embedding)
            if match_entry and action == "supersede" and allow_auto_supersede:
                auto_superseded_id = match_entry.id
            elif match_entry and (action == "dispute" or (action == "supersede" and not allow_auto_supersede)):
                disputed_target = match_entry
                conflict_p = p_val

        entry = MemoryEntry(
            type=entry_type,  # type: ignore[arg-type]
            text=text,
            structured=structured or {},
            refs=refs or [],
            author=MemoryAuthor(kind=author_kind, name=author_name),  # type: ignore[arg-type]
            source=source,
            confidence=confidence,
            supersedes_id=auto_superseded_id,
            embedding=embedding,
        )

        try:
            saved_dict = self._store.append_memory(entry.model_dump(), base_version=base_version)
        except VersionConflictError:
            if not auto_merge_on_conflict:
                raise
            saved_dict = self._store.append_memory(entry.model_dump(), base_version=None)

        saved = MemoryEntry.model_validate(saved_dict)

        if auto_superseded_id:
            self._store.update_memory_status(auto_superseded_id, "superseded")

        if disputed_target is not None:
            self._store.update_memory_status(disputed_target.id, "disputed")
            self.ontology.record_contradiction(saved, disputed_target, confidence=conflict_p)

        # Ingest into Ontology Memory Graph
        if saved.type != "digest":
            self.ontology.ingest_memory_entry(saved, extract_semantic=(source != "seed"))

        # Every 20 writes, regenerate Argon digest
        if saved.type != "digest" and saved.version % self.DIGEST_INTERVAL == 0:
            self.regenerate_digest()

        return saved

    def _detect_contradiction(
        self,
        entry_type: str,
        new_text: str,
        new_embedding: list[float],
    ) -> tuple[MemoryEntry | None, str | None, float]:
        """Check whether a new decision/fact supersedes or contradicts an existing active one."""
        candidates = self.list_entries(entry_type=entry_type, include_superseded=False, limit=30)
        if not candidates:
            return None, None, 0.0

        scored: list[tuple[float, MemoryEntry]] = []
        for c in candidates:
            if c.text.strip().lower() == new_text.strip().lower():
                continue
            sim = _cosine_similarity(new_embedding, c.embedding) if (new_embedding and c.embedding) else _lexical_similarity(new_text, c.text)
            if sim >= 0.25:
                scored.append((sim, c))

        if not scored:
            return None, None, 0.0

        scored.sort(key=lambda x: x[0], reverse=True)
        top_sim, top_entry = scored[0]

        gemini = get_gemini_service()
        if gemini.is_configured and top_sim >= 0.35:
            try:
                answers, _ = gemini.call_decisions(
                    f"EXISTING MEMORY:\n{top_entry.text}\n\nNEW STATEMENT:\n{new_text}",
                    {
                        "supersedes": {
                            "type": "noul",
                            "instructions": "Does the NEW STATEMENT update, replace, or reverse the EXISTING MEMORY?",
                        },
                        "contradicts": {
                            "type": "noul",
                            "instructions": "Does the NEW STATEMENT conflict with or contradict the EXISTING MEMORY?",
                        },
                    },
                )
                p_sup = float(answers.get("supersedes", {}).get("p", 0.0))
                p_con = float(answers.get("contradicts", {}).get("p", 0.0))
                if p_sup >= 0.80:
                    return top_entry, "supersede", p_sup
                if p_con >= 0.65:
                    return top_entry, "dispute", p_con
                return None, None, 0.0
            except Exception as exc:
                logger.debug("Decision 1 contradiction check skipped: %s", exc)

        # Deterministic offline fallback for explicit pivot cues ("instead of", "switch to", etc.)
        low = new_text.lower()
        has_pivot = any(cue in low for cue in _PIVOT_CUES)
        if has_pivot and top_sim >= 0.25:
            return top_entry, "supersede", 0.85
        return None, None, 0.0

    def recall(
        self,
        query: str,
        top_k: int = 8,
        entry_type: str | None = None,
        include_superseded: bool = False,
    ) -> list[dict[str, Any]]:
        """Semantic + lexical hybrid recall over Shared Project Memory."""
        entries = self.list_entries(
            entry_type=entry_type,
            include_superseded=include_superseded,
            limit=500,
        )
        if not entries or not query.strip():
            return []

        gemini = get_gemini_service()
        q_emb = gemini.embed_text(query)

        results: list[tuple[float, MemoryEntry]] = []
        for e in entries:
            if e.type == "digest":
                continue
            vec_sim = _cosine_similarity(q_emb, e.embedding) if (q_emb and e.embedding) else 0.0
            lex_sim = _lexical_similarity(query, e.text + " " + " ".join(e.refs))
            score = (0.72 * vec_sim + 0.28 * lex_sim) if vec_sim > 0 else lex_sim
            if score > 0.05:
                results.append((score, e))

        results.sort(key=lambda x: x[0], reverse=True)
        ontology_view = self.ontology.build_ontology_view(include_superseded=True)
        triples_by_mem: dict[str, list[dict[str, Any]]] = {}
        for t in ontology_view["triples"]:
            sm = t.get("source_memory_id")
            if sm:
                triples_by_mem.setdefault(sm, []).append(t)

        out = []
        for score, e in results[:top_k]:
            dumped = e.model_dump(exclude={"embedding"})
            dumped["similarity"] = round(score, 3)
            dumped["stale"] = self.is_stale(e)
            dumped["ontology_triples"] = triples_by_mem.get(e.id, [])
            out.append(dumped)
        return out

    def is_stale(self, entry: MemoryEntry, max_age_min: int | None = None) -> bool:
        if entry.status != "active" or entry.type in ("digest", "task_event"):
            return False
        limit_min = max_age_min if max_age_min is not None else self.STALE_MINUTES
        try:
            last = datetime.fromisoformat(entry.last_confirmed.replace("Z", "+00:00"))
            age_min = (datetime.now(timezone.utc) - last).total_seconds() / 60.0
            return age_min >= limit_min
        except Exception:
            return False

    def confirm_entry(self, entry_id: str, by: str = "human") -> dict[str, Any] | None:
        updated = self._store.update_memory_fields(
            entry_id, {"status": "active", "last_confirmed": utc_now_iso()}
        )
        if updated:
            self.log_activity(agent=by, action="confirm_memory", summary=f"Re-confirmed {entry_id}", refs=[entry_id])
        return updated

    def dispute_entry(self, entry_id: str, reason: str, by: str = "human") -> dict[str, Any] | None:
        updated = self._store.update_memory_fields(entry_id, {"status": "disputed"})
        if updated:
            self.log_activity(agent=by, action="dispute_memory", summary=f"Disputed {entry_id}: {reason[:60]}", refs=[entry_id])
        return updated

    def supersede_entry(self, old_entry_id: str, new_text: str, by: str = "human") -> MemoryEntry:
        old = next((e for e in self.list_entries(limit=1000) if e.id == old_entry_id), None)
        entry_type = old.type if old else "fact"
        refs = old.refs if old else []
        saved = self.append(
            entry_type=entry_type,
            text=new_text,
            author_kind="human",
            author_name=by,
            source="human:supersede",
            refs=refs,
            supersedes_id=old_entry_id,
            check_contradictions=False,
        )
        self.log_activity(agent=by, action="supersede_memory", summary=f"Superseded {old_entry_id} -> {saved.id}", refs=[old_entry_id, saved.id])
        return saved

    def regenerate_digest(self) -> MemoryEntry:
        entries = self.list_entries(include_superseded=False, limit=25)
        summary_lines = [f"[v{e.version} {e.type}] ({e.author.name}): {e.text}" for e in entries if e.type != "digest"]
        digest_text = "Active project memory digest:\n" + "\n".join(summary_lines[-10:])

        gemini = get_gemini_service()
        if gemini.is_configured and summary_lines:
            try:
                prompt = (
                    "Summarize the current project state, open blockers, active decisions, and rules "
                    "in <= 110 words based strictly on these active memory entries:\n\n"
                    + "\n".join(summary_lines)
                )
                generated, _ = gemini.call_argon_text(prompt, max_output_tokens=600, thinking_level="low", fast=True)
                if generated.strip():
                    digest_text = generated
                else:
                    logger.warning("Digest generation returned empty text; keeping fallback digest")
            except Exception as exc:
                logger.warning("Digest generation with Argon skipped: %s", exc)

        digest = MemoryEntry(
            type="digest",
            text=digest_text,
            structured={"through_version": self.version},
            author=MemoryAuthor(kind="agent", name="memory-digest"),
            source="argon-digest",
        )
        saved = self._store.append_memory(digest.model_dump())
        return MemoryEntry.model_validate(saved)

    def list_entries(
        self,
        entry_type: str | None = None,
        author: str | None = None,
        ref: str | None = None,
        status: str | None = None,
        include_superseded: bool = True,
        limit: int = 100,
    ) -> list[MemoryEntry]:
        raw = self._store.list_memory()
        entries = [MemoryEntry.model_validate(item) for item in raw]
        if entry_type and entry_type.lower() != "all":
            entries = [e for e in entries if e.type == entry_type]
        if author:
            entries = [e for e in entries if e.author.name.lower() == author.lower()]
        if ref:
            entries = [e for e in entries if ref in e.refs]
        if status and status.lower() != "all":
            if status == "stale":
                entries = [e for e in entries if self.is_stale(e)]
            else:
                entries = [e for e in entries if e.status == status]
        elif not include_superseded:
            entries = [e for e in entries if e.status == "active"]
        return entries[-limit:]

    def get_diff(self, entry_id: str) -> dict[str, Any]:
        all_entries = {e.id: e for e in self.list_entries(limit=1000)}
        current = all_entries.get(entry_id)
        if not current:
            return {"error": "entry_not_found"}
        previous = all_entries.get(current.supersedes_id) if current.supersedes_id else None
        superseded_by = [e for e in all_entries.values() if e.supersedes_id == entry_id]
        return {
            "current": current.model_dump(exclude={"embedding"}),
            "supersedes": previous.model_dump(exclude={"embedding"}) if previous else None,
            "superseded_by": [e.model_dump(exclude={"embedding"}) for e in superseded_by],
        }

    def get_latest_digest(self) -> str:
        digests = self.list_entries(entry_type="digest", limit=1)
        return digests[-1].text if digests else "No digest generated yet."

    def get_context(self, project_id: str | None = None, caller_name: str | None = None) -> dict[str, Any]:
        projects = self._store.list("projects")
        project = next((p for p in projects if not project_id or p["id"] == project_id), projects[0] if projects else None)
        sprints = self._store.list("sprints")
        members = self._store.list("members")
        tasks = self._store.list("tasks")
        blockers = [b for b in self._store.list("blockers") if b.get("status") == "open"]
        decisions = [
            e.model_dump(exclude={"embedding"})
            for e in self.list_entries(entry_type="decision", include_superseded=False, limit=20)
        ]
        speaker_profiles = [
            e.structured for e in self.list_entries(entry_type="profile", include_superseded=False, limit=20)
            if e.structured.get("speaker_name")
        ]
        ontology_stats = self.ontology.build_ontology_view(include_superseded=False)["stats"]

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
            "ontology_stats": ontology_stats,
            "memory_digest": self.get_latest_digest(),
            "caller_tasks": caller_tasks,
        }

    def log_activity(self, agent: str, action: str, summary: str, model: str = "", refs: list[str] | None = None) -> ActivityEvent:
        evt = ActivityEvent(agent=agent, model=model, action=action, summary=summary, refs=refs or [])
        self._store.append_activity(evt.model_dump())
        return evt
