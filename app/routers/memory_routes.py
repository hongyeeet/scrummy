"""Routes for F4+ Semantic Memory, Ontology Graph, Human Governance, Backlog, and Activity."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.meeting.knowledge_graph import build_knowledge_graph
from app.memory import SharedMemory
from app.store import get_store
from app.tools import ProjectTools

router = APIRouter(tags=["memory"])


def _deps() -> tuple[SharedMemory, ProjectTools]:
    store = get_store()
    memory = SharedMemory(store)
    tools = ProjectTools(store, memory)
    return memory, tools


class CreateMemoryRequest(BaseModel):
    type: str = "fact"
    text: str
    author_name: str = "human"
    refs: list[str] = []


class DisputeMemoryRequest(BaseModel):
    reason: str = "Flagged for review"
    by: str = "human"


class SupersedeMemoryRequest(BaseModel):
    new_text: str
    by: str = "human"


@router.get("/api/context")
async def get_context() -> dict:
    memory, _ = _deps()
    return memory.get_context()


@router.get("/api/memory")
async def list_memory(
    entry_type: str | None = None,
    author: str | None = None,
    ref: str | None = None,
    status: str | None = None,
) -> dict:
    memory, _ = _deps()
    entries = memory.list_entries(entry_type=entry_type, author=author, ref=ref, status=status, limit=150)
    serialized = []
    for e in entries[::-1]:
        d = e.model_dump(exclude={"embedding"})
        d["stale"] = memory.is_stale(e)
        d["has_embedding"] = bool(e.embedding)
        serialized.append(d)
    return {
        "version": memory.version,
        "digest": memory.get_latest_digest(),
        "entries": serialized,
    }


@router.post("/api/memory/entries")
async def create_memory_entry(req: CreateMemoryRequest) -> dict:
    memory, _ = _deps()
    saved = memory.append(
        entry_type=req.type,
        text=req.text,
        author_kind="human",
        author_name=req.author_name,
        source="ui:manual",
        refs=req.refs,
    )
    return {
        "entry": saved.model_dump(exclude={"embedding"}),
        "ontology": memory.ontology.build_ontology_view(),
    }


@router.get("/api/memory/recall")
async def recall_memory(q: str, top_k: int = 8, entry_type: str | None = None) -> dict:
    memory, _ = _deps()
    hits = memory.recall(query=q, top_k=top_k, entry_type=entry_type)
    return {"query": q, "count": len(hits), "hits": hits}


@router.get("/api/memory/ontology")
async def get_memory_ontology(entity_type: str | None = None, include_superseded: bool = True) -> dict:
    memory, _ = _deps()
    return memory.ontology.build_ontology_view(
        entity_type=entity_type,
        include_superseded=include_superseded,
    )


@router.get("/api/memory/ontology/query")
async def query_memory_ontology(entity: str) -> dict:
    memory, _ = _deps()
    return memory.ontology.query_entity(entity)


@router.post("/api/memory/digest")
async def force_digest() -> dict:
    memory, _ = _deps()
    digest = memory.regenerate_digest()
    return {"digest": digest.text, "version": digest.version}


@router.get("/api/memory/{entry_id}/diff")
async def get_memory_diff(entry_id: str) -> dict:
    memory, _ = _deps()
    return memory.get_diff(entry_id)


@router.post("/api/memory/{entry_id}/confirm")
async def confirm_memory(entry_id: str) -> dict:
    memory, _ = _deps()
    updated = memory.confirm_entry(entry_id)
    if not updated:
        raise HTTPException(status_code=404, detail="Memory entry not found")
    return {"entry": updated}


@router.post("/api/memory/{entry_id}/dispute")
async def dispute_memory(entry_id: str, req: DisputeMemoryRequest) -> dict:
    memory, _ = _deps()
    updated = memory.dispute_entry(entry_id, reason=req.reason, by=req.by)
    if not updated:
        raise HTTPException(status_code=404, detail="Memory entry not found")
    return {"entry": updated}


@router.post("/api/memory/{entry_id}/supersede")
async def supersede_memory(entry_id: str, req: SupersedeMemoryRequest) -> dict:
    memory, _ = _deps()
    saved = memory.supersede_entry(entry_id, new_text=req.new_text, by=req.by)
    return {
        "entry": saved.model_dump(exclude={"embedding"}),
        "diff": memory.get_diff(saved.id),
        "ontology": memory.ontology.build_ontology_view(),
    }


@router.get("/api/activity")
async def list_activity() -> list[dict]:
    return get_store().list_activity(limit=50)


@router.get("/api/graph")
async def get_project_graph() -> dict:
    memory, tools = _deps()
    return build_knowledge_graph(get_store(), memory, tools).model_dump()


@router.get("/api/backlog")
async def get_backlog() -> dict:
    _, tools = _deps()
    return tools.get_backlog_status()
