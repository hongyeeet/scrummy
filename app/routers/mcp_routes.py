"""REST endpoints for F3 Agents & MCP observability, AI Audit Log, and Human Approval Gate."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from app.config import get_settings
from app.mcp_server import MCP_RESOURCES_CATALOG, MCP_TOOLS_CATALOG
from app.memory import SharedMemory
from app.store import get_store
from app.tools import BOARD_INTERACTION_CONTRACT, ProjectTools

router = APIRouter(tags=["mcp"])


def _tools() -> ProjectTools:
    store = get_store()
    memory = SharedMemory(store)
    return ProjectTools(store, memory)


class ApproveTaskRequest(BaseModel):
    approved_by: str = "human"
    note: str = ""


class RequestChangesRequest(BaseModel):
    reviewed_by: str = "human"
    feedback: str


@router.get("/api/mcp/info")
async def get_mcp_info(request: Request) -> dict:
    settings = get_settings()
    base_url = str(request.base_url).rstrip("/")
    mcp_url = f"{base_url}/mcp"
    client_config = {
        "mcpServers": {
            "scrummy": {
                "url": mcp_url,
                "headers": {
                    "Authorization": "Bearer <YOUR_MCP_TOKEN>",
                    "X-Agent-Owner": "<YOUR_NAME>",
                    "X-Agent-Name": "<YOUR_AI_AGENT>",
                },
            }
        }
    }
    return {
        "endpoint": mcp_url,
        "transport": "streamable-http",
        "token_configured": bool((settings.mcp_token or "").strip()),
        "tools": MCP_TOOLS_CATALOG,
        "resources": MCP_RESOURCES_CATALOG,
        "board_contract": BOARD_INTERACTION_CONTRACT,
        "client_config": client_config,
    }


@router.get("/api/mcp/agents")
async def list_mcp_agents() -> dict:
    agents = _tools().list_connected_agents()
    return {"count": len(agents), "agents": agents}


@router.get("/api/mcp/audit")
async def list_mcp_audit(
    owner_name: str | None = None,
    agent_name: str | None = None,
    outcome: str | None = None,
    target_id: str | None = None,
    limit: int = 100,
) -> dict:
    entries = _tools().list_mcp_audit(
        owner_name=owner_name,
        agent_name=agent_name,
        outcome=outcome,
        target_id=target_id,
        limit=max(1, min(limit, 500)),
    )
    return {"count": len(entries), "entries": entries}


@router.get("/api/tasks/review-queue")
async def list_review_queue() -> dict:
    store = get_store()
    members = {m["id"]: m["name"] for m in store.list("members")}
    review_tasks = []
    for t in store.list("tasks"):
        if t.get("status") == "review":
            review_tasks.append({**t, "owner_name": members.get(t.get("owner_id"), "Unassigned")})
    review_tasks.sort(key=lambda x: x.get("updated_at", ""), reverse=True)
    return {"count": len(review_tasks), "tasks": review_tasks}


@router.post("/api/tasks/{task_id}/approve")
async def approve_task_done(task_id: str, req: ApproveTaskRequest) -> dict:
    res = _tools().approve_task_done(task_id=task_id, approved_by=req.approved_by, note=req.note)
    if not res.get("ok"):
        code = 404 if res.get("error") == "TASK_NOT_FOUND" else 400
        raise HTTPException(status_code=code, detail=res.get("message") or res.get("error"))
    return res


@router.post("/api/tasks/{task_id}/request-changes")
async def request_task_changes(task_id: str, req: RequestChangesRequest) -> dict:
    if not req.feedback.strip():
        raise HTTPException(status_code=400, detail="Feedback is required when requesting changes.")
    res = _tools().request_task_changes(task_id=task_id, reviewed_by=req.reviewed_by, feedback=req.feedback.strip())
    if not res.get("ok"):
        raise HTTPException(status_code=404, detail=res.get("error"))
    return res
