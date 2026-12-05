"""Tests for Feature 1: Teammate resume scanning, AI profiling, fit scoring, and even To-do assignment."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from app.feature1 import ProfileUnderstanding
from app.main import app


def test_f1_resume_upload_profile_and_even_assignment():
    client = TestClient(app)

    # 1. Upload .txt resume for Joely
    resume_bytes = (
        b"Joely Lim - Frontend & AI Engineer\n"
        b"Skills: React, TypeScript, HTML, CSS, Tailwind, UI/UX, Gemini Decision 1, Pydantic, QA testing.\n"
        b"Built Signal Lanes SPA dashboard and candidate scoring rubrics."
    )
    res = client.post(
        "/api/team/members/JL/upload",
        files={"file": ("joely_resume.txt", resume_bytes, "text/plain")},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    member = body["member"]
    assert member["resumeFilename"] == "joely_resume.txt"
    assert member["resumeChars"] > 50
    assert member["analyzed"] is True
    assert len(member["skills"]) >= 2
    assert member["aiSummary"]

    # 2. Update Hongyi bio via profile endpoint
    res2 = client.put(
        "/api/team/members/HY/profile",
        json={
            "bio": (
                "Backend & Realtime Systems Engineer. Experienced with FastAPI, MCP servers, "
                "Bearer auth, WebSockets, Live Audio streaming, Firestore, and Cloud Run Docker deploy."
            )
        },
    )
    assert res2.status_code == 200, res2.text
    hy = res2.json()["member"]
    assert hy["analyzed"] is True
    assert len(hy["skills"]) >= 2

    # 3. Fit matrix is ready and covers all To-do tasks
    fm = res2.json()["state"]["fitMatrix"]
    assert fm["ready"] is True
    todo_tasks = [t for t in res2.json()["state"]["tasks"] if t["column"] == "todo"]
    assert len(fm["taskIds"]) == len(todo_tasks)
    assert len(fm["scores"]) == len(res2.json()["state"]["people"])

    # 4. Auto-assign To-do tasks evenly
    res3 = client.post("/api/team/auto-assign")
    assert res3.status_code == 200, res3.text
    plan = res3.json()["plan"]
    assert len(plan["assignments"]) == len(todo_tasks)
    assert 0.0 <= plan["fairnessAfter"] <= 1.0
    assert plan["avgFit"] > 0.0

    # 5. Manual override reassigns task and logs override
    first_todo = todo_tasks[0]
    new_assignee = "HY" if first_todo["assignee"] == "JL" else "JL"
    res4 = client.post(
        "/api/team/override",
        json={
            "initials": "JL",
            "taskId": first_todo["id"],
            "newAssignee": new_assignee,
            "reason": "Balancing demo prep",
        },
    )
    assert res4.status_code == 200, res4.text
    updated_task = next(t for t in res4.json()["state"]["tasks"] if t["id"] == first_todo["id"])
    assert updated_task["assignee"] == new_assignee

    # 6. Clear uploaded resume
    res5 = client.delete("/api/team/members/JL/upload")
    assert res5.status_code == 200
    assert res5.json()["member"]["resumeFilename"] is None


def test_f1_uses_gemini_service_when_key_configured():
    """Verify F1 calls GeminiService (Argon JSON + Decision 1) and feeds AI scores into assignment."""
    mock_svc = MagicMock()
    mock_svc.call_argon_json.return_value = ProfileUnderstanding(
        extractedSkills=["FastAPI", "WebSockets", "Gemini Live"],
        focusAreas=["F2 Live Meeting Agent", "F3 MCP Server"],
        summary="Strong realtime backend and MCP specialist.",
        strengths=["WebSocket audio relay", "FastAPI MCP"],
    )
    mock_svc.call_decisions.return_value = (
        {
            "F1.2": {"type": "score", "score": 3.6, "normalized": 0.90, "confidence": 0.92},
            "F2.2": {"type": "score", "score": 3.8, "normalized": 0.95, "confidence": 0.94},
            "F3.2": {"type": "score", "score": 3.5, "normalized": 0.88, "confidence": 0.91},
            "F0.3": {"type": "score", "score": 3.2, "normalized": 0.80, "confidence": 0.85},
        },
        False,
    )

    with (
        patch("app.feature1._has_live_gemini_key", return_value=True),
        patch("app.feature1.get_gemini_service", return_value=mock_svc),
    ):
        client = TestClient(app)
        res = client.put(
            "/api/team/members/HY/profile",
            json={"bio": "FastAPI, WebSockets, Gemini Live API, MCP servers."},
        )
        assert res.status_code == 200
        data = res.json()
        assert data["member"]["profileEngine"] == "gemini-decision-1"
        assert data["member"]["aiSummary"] == "Strong realtime backend and MCP specialist."
        assert mock_svc.call_argon_json.called
        assert mock_svc.call_decisions.called

        res_assign = client.post("/api/team/auto-assign")
        assert res_assign.status_code == 200
        assert res_assign.json()["plan"]["engine"] == "gemini-decision-1"
