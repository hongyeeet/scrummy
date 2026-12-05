"""Acceptance tests for F3 Hardened Streamable HTTP MCP Server, Guardrails, and AI Audit Log."""

from __future__ import annotations

import json
import os
import tempfile

# Keep tests deterministic and offline
os.environ["GEMINI_API_KEY"] = ""
os.environ["MCP_TOKEN"] = "test-secret-mcp-token"

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app
from app.seed import seed_if_empty
from app.store import get_store
from app.store import memory_store as memory_store_mod
from app.store.memory_store import MemorySnapshotStore


@pytest.fixture(scope="module")
def _app_client():
    os.environ["GEMINI_API_KEY"] = ""
    os.environ["MCP_TOKEN"] = "test-secret-mcp-token"
    get_settings.cache_clear()
    with TestClient(app) as client:
        yield client


@pytest.fixture()
def mcp_client(_app_client, monkeypatch):
    tmp = tempfile.NamedTemporaryFile(suffix=".json", delete=False)
    tmp.close()
    os.unlink(tmp.name)

    monkeypatch.setenv("GEMINI_API_KEY", "")
    monkeypatch.setenv("MCP_TOKEN", "test-secret-mcp-token")
    monkeypatch.setenv("SNAPSHOT_PATH", tmp.name)
    get_settings.cache_clear()
    memory_store_mod._store_singleton = None

    # Ensure fresh seeded store using temp snapshot
    store = get_store()
    assert isinstance(store, MemorySnapshotStore)
    seed_if_empty(store)

    yield _app_client, store

    memory_store_mod._store_singleton = None
    get_settings.cache_clear()
    if os.path.exists(tmp.name):
        os.unlink(tmp.name)


def _mcp_rpc(
    client: TestClient,
    method: str,
    params: dict | None = None,
    *,
    token: str | None = "test-secret-mcp-token",
    owner: str | None = "Ben",
    agent: str | None = "claude-code",
    req_id: int = 1,
):
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    if owner is not None:
        headers["X-Agent-Owner"] = owner
    if agent is not None:
        headers["X-Agent-Name"] = agent

    payload = {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}}
    return client.post("/mcp", json=payload, headers=headers, follow_redirects=False)


def _call_tool(client: TestClient, name: str, arguments: dict | None = None, **kwargs) -> dict:
    resp = _mcp_rpc(client, "tools/call", {"name": name, "arguments": arguments or {}}, **kwargs)
    assert resp.status_code == 200, f"Unexpected HTTP {resp.status_code}: {resp.text}"
    body = resp.json()
    assert "result" in body, f"JSON-RPC error: {body}"
    res = body["result"]
    if "structuredContent" in res and isinstance(res["structuredContent"], dict):
        # FastMCP wraps dict tool results directly or under "result"
        sc = res["structuredContent"]
        return sc.get("result", sc) if set(sc.keys()) == {"result"} else sc
    text = res["content"][0]["text"]
    return json.loads(text)


def test_mcp_auth_rejects_missing_and_invalid_tokens(mcp_client):
    client, _ = mcp_client

    # Health check remains public
    hz = client.get("/healthz")
    assert hz.status_code == 200
    assert hz.json() == {"status": "ok"}

    # Missing Bearer header -> 401
    r_missing = _mcp_rpc(client, "tools/list", token=None)
    assert r_missing.status_code == 401

    # Invalid Bearer token -> 401
    r_wrong = _mcp_rpc(client, "tools/list", token="wrong-token")
    assert r_wrong.status_code == 401

    # Valid Bearer token -> 200 (and no 307 redirect on /mcp!)
    r_ok = _mcp_rpc(client, "tools/list")
    assert r_ok.status_code == 200
    tools = [t["name"] for t in r_ok.json()["result"]["tools"]]
    for expected in (
        "ping",
        "get_context",
        "get_task_brief",
        "get_backlog_status",
        "recall_memory",
        "query_ontology",
        "claim_task",
        "report_progress",
        "request_check",
        "flag_blocker",
        "add_dependency",
        "log_decision",
        "append_memory_note",
    ):
        assert expected in tools


def test_mcp_ping_and_resources_discovery(mcp_client):
    client, _ = mcp_client

    # Ping returns board contract, memory_version, and recognized caller
    pong = _call_tool(client, "ping", owner="Ben", agent="cursor-agent")
    assert pong["status"] == "ok"
    assert pong["memory_version"] >= 1
    assert pong["recognized_caller"]["owner_name"] == "Ben"
    assert pong["recognized_caller"]["agent_name"] == "cursor-agent"
    assert "board_contract" in pong
    assert "forbidden_actions" in pong["board_contract"]

    # Resources list & read guide
    res_list = _mcp_rpc(client, "resources/list")
    assert res_list.status_code == 200
    uris = [r["uri"] for r in res_list.json()["result"]["resources"]]
    assert "scrummaster://guide" in uris
    assert "scrummaster://context" in uris

    guide_resp = _mcp_rpc(client, "resources/read", {"uri": "scrummaster://guide"})
    assert guide_resp.status_code == 200
    guide_json = json.loads(guide_resp.json()["result"]["contents"][0]["text"])
    assert "allowed_status_transitions_for_ai_agents" in guide_json


def test_guardrail_agents_cannot_mark_done_and_require_evidence_for_review(mcp_client):
    client, store = mcp_client

    # Pick a todo task
    todo_task = next(t for t in store.list("tasks") if t["status"] == "todo")
    tid = todo_task["id"]

    # 1) Claim task as Ben's claude-code
    claimed = _call_tool(
        client,
        "claim_task",
        {"task_id": tid, "reason": "Starting implementation of this task"},
        owner="Ben",
        agent="claude-code",
    )
    assert claimed["ok"] is True
    assert store.get("tasks", tid)["status"] == "in_progress"

    # 2) Attempt to mark task DONE directly -> MUST BE REJECTED!
    attempt_done = _call_tool(
        client,
        "report_progress",
        {"task_id": tid, "summary": "Finished everything", "status": "done"},
        owner="Ben",
        agent="claude-code",
    )
    assert attempt_done["ok"] is False
    assert attempt_done["error"] == "FORBIDDEN_STATUS_TRANSITION"
    assert store.get("tasks", tid)["status"] == "in_progress"

    # 3) Attempt request_check with no concrete evidence (note-only) -> REJECTED!
    no_ev = _call_tool(
        client,
        "request_check",
        {
            "task_id": tid,
            "summary": "Trust me it works",
            "evidence": [{"type": "note", "value": "looks good"}],
        },
        owner="Ben",
        agent="claude-code",
    )
    assert no_ev["ok"] is False
    assert no_ev["error"] == "EVIDENCE_REQUIRED"
    assert store.get("tasks", tid)["status"] == "in_progress"

    # 4) Submit request_check with concrete evidence -> moves to 'review', NOT 'done'
    submitted = _call_tool(
        client,
        "request_check",
        {
            "task_id": tid,
            "summary": "Implemented feature and ran pytest",
            "evidence": [
                {"type": "commit", "value": "abc1234"},
                {"type": "test_output", "value": "pytest -q: 12 passed"},
            ],
        },
        owner="Ben",
        agent="claude-code",
    )
    assert submitted["ok"] is True
    assert submitted["status"] == "review"
    assert submitted["awaiting_human_approval"] is True
    assert store.get("tasks", tid)["status"] == "review"

    # 5) Human approval gate via REST moves review -> done
    queue = client.get("/api/tasks/review-queue").json()
    assert any(t["id"] == tid for t in queue["tasks"])

    approved = client.post(
        f"/api/tasks/{tid}/approve",
        json={"approved_by": "Sarah", "note": "Verified commit and test output"},
    )
    assert approved.status_code == 200
    assert store.get("tasks", tid)["status"] == "done"


def test_anti_silent_mutation_guardrails_and_immutable_audit_log(mcp_client):
    client, store = mcp_client
    todo_task = next(t for t in store.list("tasks") if t["status"] == "todo")
    tid = todo_task["id"]

    # 1) Anonymous write (no owner/agent headers or args) -> REJECTED
    anon = _call_tool(
        client,
        "claim_task",
        {"task_id": tid, "reason": "Sneaky claim"},
        owner=None,
        agent=None,
    )
    assert anon["ok"] is False
    assert anon["error"] == "IDENTITY_REQUIRED"

    # 2) Stale expected_memory_version -> REJECTED
    stale = _call_tool(
        client,
        "claim_task",
        {"task_id": tid, "reason": "Claim with stale version", "expected_memory_version": 0},
        owner="Ben",
        agent="cursor",
    )
    assert stale["ok"] is False
    assert stale["error"] == "STALE_MEMORY_VERSION"

    # 3) dry_run=True -> preview diff WITHOUT mutating store
    dry = _call_tool(
        client,
        "claim_task",
        {"task_id": tid, "reason": "Preview claim", "dry_run": True},
        owner="Ben",
        agent="cursor",
    )
    assert dry["ok"] is True
    assert dry["dry_run"] is True
    assert store.get("tasks", tid)["status"] == "todo"

    # 4) Ben's cursor claims task, then Sarah's antigravity tries to steal it -> REJECTED
    ok_claim = _call_tool(
        client,
        "claim_task",
        {"task_id": tid, "reason": "Ben taking task"},
        owner="Ben",
        agent="cursor",
    )
    assert ok_claim["ok"] is True

    steal = _call_tool(
        client,
        "claim_task",
        {"task_id": tid, "reason": "Trying to take over"},
        owner="Sarah",
        agent="antigravity",
    )
    assert steal["ok"] is False
    assert steal["error"] == "TASK_ALREADY_CLAIMED"

    # 5) Check immutable AI Audit Log & Connected Agents REST endpoints
    info = client.get("/api/mcp/info").json()
    assert info["token_configured"] is True
    assert "test-secret-mcp-token" not in json.dumps(info)

    audit_all = client.get("/api/mcp/audit").json()
    assert audit_all["count"] >= 5

    audit_blocked = client.get("/api/mcp/audit?outcome=rejected").json()
    assert audit_blocked["count"] >= 3
    assert any(
        e["owner_name"] == "Sarah" and e["agent_name"] == "antigravity" and "TASK_ALREADY_CLAIMED" in e["rejection_reason"]
        for e in audit_blocked["entries"]
    )

    agents = client.get("/api/mcp/agents").json()
    agent_pairs = {(a["owner_name"], a["agent_name"]) for a in agents["agents"]}
    assert ("Ben", "cursor") in agent_pairs
    assert ("Sarah", "antigravity") in agent_pairs


def test_mcp_memory_access_and_append_only_decision_guardrail(mcp_client):
    client, _ = mcp_client

    # Append a memory note and recall it
    note = _call_tool(
        client,
        "append_memory_note",
        {"text": "All MCP endpoints enforce Bearer auth and immutable audit logs.", "entry_type": "fact"},
        owner="Alex",
        agent="codex",
    )
    assert note["ok"] is True

    recalled = _call_tool(client, "recall_memory", {"query": "MCP endpoints Bearer auth audit"})
    assert recalled["count"] >= 1

    # Log a decision, then log a conflicting pivot decision -> old decision is DISPUTED, NOT silently superseded
    d1 = _call_tool(
        client,
        "log_decision",
        {"text": "Use PostgreSQL for analytics reporting", "rationale": "Relational queries"},
        owner="Alex",
        agent="codex",
    )
    assert d1["ok"] is True

    d2 = _call_tool(
        client,
        "log_decision",
        {"text": "Switch to BigQuery instead of PostgreSQL for analytics reporting", "rationale": "Scale"},
        owner="Ben",
        agent="claude-code",
    )
    assert d2["ok"] is True

    mem_resp = client.get("/api/memory").json()
    by_id = {e["id"]: e for e in mem_resp["entries"]}
    assert by_id[d1["decision_id"]]["status"] == "disputed"
