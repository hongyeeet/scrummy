"""Graph-based Ontology Memory Engine for ScrumMaster Agent (F4+).

Maintains a typed entity-relation ontology (Member, Task, Decision, Blocker,
Deadline, Artifact, Risk, Speaker) with provenance-tracked triples so both
agents (Gemini 4 Live, MCP coding agents) and humans can inspect and review
how project knowledge connects and evolves.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from pydantic import BaseModel, Field

from app.gemini_client import get_gemini_service
from app.models import (
    MemoryEntry,
    OntologyEntity,
    OntologyEntityType,
    OntologyRelationType,
    OntologyTriple,
)
from app.store.memory_store import Store

logger = logging.getLogger(__name__)


class ExtractedTripleItem(BaseModel):
    subject_label: str
    subject_type: OntologyEntityType = "Artifact"
    predicate: OntologyRelationType = "AFFECTS"
    object_label: str
    object_type: OntologyEntityType = "Task"


class ExtractedTripleBatch(BaseModel):
    triples: list[ExtractedTripleItem] = Field(default_factory=list)


def _slug(prefix: str, label: str) -> str:
    clean = re.sub(r"[^a-z0-9]+", "_", label.strip().lower()).strip("_")[:32]
    return f"{prefix}_{clean or 'item'}"


class OntologyMemoryGraph:
    """Stores, extracts, and queries typed ontology triples backed by Shared Memory."""

    COLLECTION = "ontology_triples"

    def __init__(self, store: Store) -> None:
        self._store = store

    def add_triple(self, triple: OntologyTriple) -> OntologyTriple:
        # Avoid exact duplicate active triples
        for existing in self._store.list(self.COLLECTION):
            if (
                existing.get("subject_id") == triple.subject_id
                and existing.get("predicate") == triple.predicate
                and existing.get("object_id") == triple.object_id
                and existing.get("status") == "active"
            ):
                return OntologyTriple.model_validate(existing)
        self._store.put(self.COLLECTION, triple.id, triple.model_dump())
        return triple

    def ingest_memory_entry(self, entry: MemoryEntry, extract_semantic: bool = True) -> list[OntologyTriple]:
        """Convert a MemoryEntry into deterministic + optional Argon-extracted ontology triples."""
        created: list[OntologyTriple] = []
        tasks = {t["id"]: t for t in self._store.list("tasks")}
        members = {m["id"]: m for m in self._store.list("members")}
        member_by_name = {m["name"].lower(): m for m in members.values()}

        author_member = member_by_name.get(entry.author.name.lower())
        author_id = author_member["id"] if author_member else _slug("mem", entry.author.name)

        # 1. Decision triples (DECIDED_BY, AFFECTS, SUPERSEDES)
        if entry.type == "decision":
            short = entry.text[:56] + ("..." if len(entry.text) > 56 else "")
            created.append(
                self.add_triple(
                    OntologyTriple(
                        subject_id=entry.id,
                        subject_type="Decision",
                        subject_label=short,
                        predicate="DECIDED_BY",
                        object_id=author_id,
                        object_type="Member",
                        object_label=entry.author.name,
                        confidence=entry.confidence,
                        source_memory_id=entry.id,
                    )
                )
            )
            for ref in entry.refs:
                if ref in tasks:
                    created.append(
                        self.add_triple(
                            OntologyTriple(
                                subject_id=entry.id,
                                subject_type="Decision",
                                subject_label=short,
                                predicate="AFFECTS",
                                object_id=ref,
                                object_type="Task",
                                object_label=tasks[ref]["title"],
                                confidence=entry.confidence,
                                source_memory_id=entry.id,
                            )
                        )
                    )

        # 2. Supersede lineage edge
        if entry.supersedes_id:
            prev_raw = next((m for m in self._store.list_memory() if m.get("id") == entry.supersedes_id), None)
            prev_label = (prev_raw.get("text", entry.supersedes_id)[:48] if prev_raw else entry.supersedes_id)
            subj_type: OntologyEntityType = "Decision" if entry.type == "decision" else "Artifact"
            created.append(
                self.add_triple(
                    OntologyTriple(
                        subject_id=entry.id,
                        subject_type=subj_type,
                        subject_label=entry.text[:48],
                        predicate="SUPERSEDES",
                        object_id=entry.supersedes_id,
                        object_type=subj_type,
                        object_label=prev_label,
                        confidence=entry.confidence,
                        source_memory_id=entry.id,
                    )
                )
            )

        # 3. Speaker identity triple (SPOKEN_AS)
        if entry.type == "profile" and entry.structured.get("speaker_name"):
            sp_name = entry.structured["speaker_name"]
            mem_id = entry.structured.get("member_id") or _slug("mem", sp_name)
            created.append(
                self.add_triple(
                    OntologyTriple(
                        subject_id=_slug("spk", sp_name),
                        subject_type="Speaker",
                        subject_label=f"Voice:{sp_name}",
                        predicate="SPOKEN_AS",
                        object_id=mem_id,
                        object_type="Member",
                        object_label=sp_name,
                        confidence=entry.confidence,
                        source_memory_id=entry.id,
                    )
                )
            )

        # 4. Blocker triple
        if entry.type == "blocker" and entry.structured.get("task_id"):
            tid = entry.structured["task_id"]
            tlabel = tasks.get(tid, {}).get("title", tid)
            bid = entry.structured.get("blocker_id") or entry.structured.get("id") or entry.id
            created.append(
                self.add_triple(
                    OntologyTriple(
                        subject_id=tid,
                        subject_type="Task",
                        subject_label=tlabel,
                        predicate="BLOCKED_BY",
                        object_id=bid,
                        object_type="Blocker",
                        object_label=entry.text[:52],
                        confidence=entry.confidence,
                        source_memory_id=entry.id,
                    )
                )
            )

        # 5. Optional semantic triple extraction with Gemini 4 Argon for rich decisions/facts
        if extract_semantic and entry.type in ("decision", "fact") and len(entry.text) >= 24:
            gemini = get_gemini_service()
            if gemini.is_configured:
                try:
                    prompt = (
                        "Extract up to 2 concise ontology triples from this project memory statement. "
                        "Allowed entity types: Member, Task, Decision, Blocker, Deadline, Artifact, Risk, Speaker. "
                        "Allowed predicates: OWNS, DEPENDS_ON, BLOCKED_BY, DECIDED_BY, AFFECTS, SUPERSEDES, CONTRADICTS, DUE_AT, SPOKEN_AS.\n\n"
                        f"Statement: {entry.text}"
                    )
                    batch = gemini.call_argon_json(prompt, ExtractedTripleBatch, max_output_tokens=260)
                    if isinstance(batch, ExtractedTripleBatch):
                        for item in batch.triples[:2]:
                            created.append(
                                self.add_triple(
                                    OntologyTriple(
                                        subject_id=_slug(item.subject_type.lower()[:3], item.subject_label),
                                        subject_type=item.subject_type,
                                        subject_label=item.subject_label[:48],
                                        predicate=item.predicate,
                                        object_id=_slug(item.object_type.lower()[:3], item.object_label),
                                        object_type=item.object_type,
                                        object_label=item.object_label[:48],
                                        confidence=0.88,
                                        source_memory_id=entry.id,
                                    )
                                )
                            )
                except Exception as exc:
                    logger.debug("Argon semantic triple extraction skipped: %s", exc)

        return created

    def record_contradiction(self, new_entry: MemoryEntry, old_entry: MemoryEntry, confidence: float) -> OntologyTriple:
        subj_type: OntologyEntityType = "Decision" if new_entry.type == "decision" else "Artifact"
        return self.add_triple(
            OntologyTriple(
                subject_id=new_entry.id,
                subject_type=subj_type,
                subject_label=new_entry.text[:48],
                predicate="CONTRADICTS",
                object_id=old_entry.id,
                object_type=subj_type,
                object_label=old_entry.text[:48],
                confidence=confidence,
                source_memory_id=new_entry.id,
                status="disputed",
            )
        )

    def build_ontology_view(
        self,
        entity_type: str | None = None,
        include_superseded: bool = True,
    ) -> dict[str, Any]:
        """Materialize the complete inspectable Ontology Graph (structural + semantic triples)."""
        entities: dict[str, OntologyEntity] = {}
        triples: list[OntologyTriple] = []
        seen_edges: set[tuple[str, str, str]] = set()

        def upsert_entity(
            eid: str,
            etype: OntologyEntityType,
            label: str,
            status: str = "active",
            attrs: dict[str, Any] | None = None,
            mem_id: str | None = None,
        ) -> None:
            if eid not in entities:
                entities[eid] = OntologyEntity(
                    id=eid,
                    entity_type=etype,
                    label=label,
                    status=status,
                    attributes=attrs or {},
                    source_memory_ids=[mem_id] if mem_id else [],
                )
            else:
                if mem_id and mem_id not in entities[eid].source_memory_ids:
                    entities[eid].source_memory_ids.append(mem_id)

        def push_triple(t: OntologyTriple) -> None:
            if not include_superseded and t.status == "superseded":
                return
            key = (t.subject_id, t.predicate, t.object_id)
            if key in seen_edges:
                return
            seen_edges.add(key)
            upsert_entity(t.subject_id, t.subject_type, t.subject_label, status=t.status, mem_id=t.source_memory_id or None)
            upsert_entity(t.object_id, t.object_type, t.object_label, mem_id=t.source_memory_id or None)
            triples.append(t)

        # 1. Structural ontology from members, tasks, blockers
        members = {m["id"]: m for m in self._store.list("members")}
        tasks = {t["id"]: t for t in self._store.list("tasks")}

        for m in members.values():
            upsert_entity(m["id"], "Member", m["name"], attrs={"skills": m.get("skills", [])})

        for t in tasks.values():
            upsert_entity(t["id"], "Task", t["title"], status=t["status"], attrs={"estimate_min": t.get("estimate_min", 30)})
            if t.get("owner_id") and t["owner_id"] in members:
                m = members[t["owner_id"]]
                push_triple(
                    OntologyTriple(
                        subject_id=m["id"],
                        subject_type="Member",
                        subject_label=m["name"],
                        predicate="OWNS",
                        object_id=t["id"],
                        object_type="Task",
                        object_label=t["title"],
                    )
                )
            for dep_id in t.get("deps", []):
                if dep_id in tasks:
                    push_triple(
                        OntologyTriple(
                            subject_id=t["id"],
                            subject_type="Task",
                            subject_label=t["title"],
                            predicate="DEPENDS_ON",
                            object_id=dep_id,
                            object_type="Task",
                            object_label=tasks[dep_id]["title"],
                        )
                    )

        for b in self._store.list("blockers"):
            if b.get("status") != "open":
                continue
            t = tasks.get(b["task_id"])
            if t:
                push_triple(
                    OntologyTriple(
                        subject_id=t["id"],
                        subject_type="Task",
                        subject_label=t["title"],
                        predicate="BLOCKED_BY",
                        object_id=b["id"],
                        object_type="Blocker",
                        object_label=b["description"][:48],
                    )
                )

        # 2. Persisted semantic triples from MemoryEntries
        for raw in self._store.list(self.COLLECTION):
            push_triple(OntologyTriple.model_validate(raw))

        # 3. Also ensure any seed/existing memory decisions & profiles appear even before explicit ingestion
        for raw_m in self._store.list_memory():
            entry = MemoryEntry.model_validate(raw_m)
            if entry.type == "decision":
                short = entry.text[:52] + ("..." if len(entry.text) > 52 else "")
                upsert_entity(entry.id, "Decision", short, status=entry.status, attrs={"version": entry.version, "full_text": entry.text}, mem_id=entry.id)
                author_m = next((m for m in members.values() if m["name"].lower() == entry.author.name.lower()), None)
                aid = author_m["id"] if author_m else _slug("mem", entry.author.name)
                push_triple(
                    OntologyTriple(
                        subject_id=entry.id,
                        subject_type="Decision",
                        subject_label=short,
                        predicate="DECIDED_BY",
                        object_id=aid,
                        object_type="Member",
                        object_label=entry.author.name,
                        source_memory_id=entry.id,
                        status=entry.status,
                    )
                )
                for ref in entry.refs:
                    if ref in tasks:
                        push_triple(
                            OntologyTriple(
                                subject_id=entry.id,
                                subject_type="Decision",
                                subject_label=short,
                                predicate="AFFECTS",
                                object_id=ref,
                                object_type="Task",
                                object_label=tasks[ref]["title"],
                                source_memory_id=entry.id,
                                status=entry.status,
                            )
                        )

        # Optional entity_type filter
        filtered_entities = list(entities.values())
        filtered_triples = triples
        if entity_type and entity_type.lower() != "all":
            keep_ids = {e.id for e in filtered_entities if e.entity_type.lower() == entity_type.lower()}
            filtered_triples = [t for t in triples if t.subject_id in keep_ids or t.object_id in keep_ids]
            connected_ids = keep_ids | {t.subject_id for t in filtered_triples} | {t.object_id for t in filtered_triples}
            filtered_entities = [e for e in filtered_entities if e.id in connected_ids]

        schema_counts: dict[str, int] = {}
        for e in entities.values():
            schema_counts[e.entity_type] = schema_counts.get(e.entity_type, 0) + 1

        return {
            "entities": [e.model_dump() for e in filtered_entities],
            "triples": [t.model_dump() for t in filtered_triples],
            "schema_counts": schema_counts,
            "stats": {
                "total_entities": len(entities),
                "total_triples": len(triples),
                "contradictions": sum(1 for t in triples if t.predicate == "CONTRADICTS"),
                "supersedes": sum(1 for t in triples if t.predicate == "SUPERSEDES"),
            },
        }

    def query_entity(self, entity_query: str) -> dict[str, Any]:
        """Traverse 1-hop ontology neighborhood around any entity name or ID."""
        view = self.build_ontology_view(include_superseded=True)
        needle = entity_query.strip().lower()
        matches = [
            e for e in view["entities"]
            if needle in e["label"].lower() or needle == e["id"].lower()
        ]
        if not matches:
            return {"query": entity_query, "matches": [], "triples": []}
        match_ids = {m["id"] for m in matches}
        related_triples = [
            t for t in view["triples"]
            if t["subject_id"] in match_ids or t["object_id"] in match_ids
        ]
        return {
            "query": entity_query,
            "matches": matches,
            "triples": related_triples,
        }
