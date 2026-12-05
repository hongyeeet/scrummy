"""Read/inspect routes for Shared Project Memory (F4), Backlog, Activity, and Knowledge Graph."""

from __future__ import annotations

from fastapi import APIRouter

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


@router.get("/api/context")
async def get_context() -> dict:
    memory, _ = _deps()
    return memory.get_context()


@router.get("/api/memory")
async def list_memory(entry_type: str | None = None, author: str | None = None, ref: str | None = None) -> dict:
    memory, _ = _deps()
    entries = memory.list_entries(entry_type=entry_type, author=author, ref=ref, limit=100)
    return {
        "version": memory.version,
        "digest": memory.get_latest_digest(),
        "entries": [e.model_dump() for e in entries][::-1],
    }


@router.get("/api/memory/{entry_id}/diff")
async def get_memory_diff(entry_id: str) -> dict:
    memory, _ = _deps()
    return memory.get_diff(entry_id)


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
