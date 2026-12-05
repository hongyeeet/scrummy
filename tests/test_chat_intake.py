"""Tests for Start Page intake, document upload, persistent chat sidebar, task splitting, and Checker Gate removal."""

from __future__ import annotations

import os

os.environ["GEMINI_API_KEY"] = ""

from fastapi.testclient import TestClient

from app.main import app
from app.state import STATE, initial_state


def _reset_state() -> None:
    STATE.clear()
    STATE.update(initial_state())


def test_checker_gate_removed():
    _reset_state()
    client = TestClient(app)

    state = client.get("/api/state").json()
    assert "checker" not in state
    assert not any(t["id"].startswith("F5.") for t in state["tasks"])

    resp = client.post("/api/checker/approve", json={"kind": "PR"})
    assert resp.status_code == 404


def test_start_page_upload_bootstrap_and_sidebar_split():
    _reset_state()
    client = TestClient(app)

    # Initially on Start Page
    chat_init = client.get("/api/chat").json()
    assert chat_init["hasStarted"] is False

    # 1. Upload a team document
    up = client.post(
        "/api/chat/upload",
        json={
            "filename": "team-prd.md",
            "content": "# Launch PRD\nTeam: Maya (Frontend), Liam (Backend)\n- Build onboarding flow\n- Build API endpoints\n- Run launch QA",
            "is_base64": False,
            "content_type": "text/markdown",
        },
    )
    assert up.status_code == 200
    up_data = up.json()
    doc_id = up_data["document"]["id"]
    assert up_data["document"]["filename"] == "team-prd.md"
    assert up_data["document"]["memory_entry_id"] is not None

    # 2. Submit Start Page project prompt
    start_res = client.post(
        "/api/chat/message",
        json={
            "message": "Checkout Redesign due Friday. Please split the PRD work for Maya and Liam.",
            "mode": "start",
            "doc_ids": [doc_id],
        },
    )
    assert start_res.status_code == 200
    body = start_res.json()
    assert body["state"]["hasStarted"] is True
    assert len(body["state"]["tasks"]) >= 3
    assert any(p["name"] == "Maya" for p in body["state"]["people"])
    assert len(body["chat"]) == 2

    # Verify Store / Backlog synced for Meeting Room standup agenda
    backlog = client.get("/api/backlog").json()
    assert backlog["total_tasks"] == len(body["state"]["tasks"])

    # 3. Split a task from the persistent Chat Sidebar
    first_task_id = body["state"]["tasks"][0]["id"]
    before_count = len(body["state"]["tasks"])
    split_res = client.post(
        "/api/chat/message",
        json={
            "message": f"Split {first_task_id} into smaller subtasks",
            "mode": "sidebar",
        },
    )
    assert split_res.status_code == 200
    split_body = split_res.json()
    new_tasks = split_body["state"]["tasks"]
    assert not any(t["id"] == first_task_id for t in new_tasks)
    assert len(new_tasks) == before_count + 2  # 1 parent replaced by 3 subtasks
    assert any("Split" in a for a in split_body["actions"])

    # 4. Verify Shared Memory contains the uploaded doc & split decision
    mem = client.get("/api/memory").json()
    texts = " ".join(e["text"] for e in mem["entries"])
    assert "team-prd.md" in texts
    assert first_task_id in texts
