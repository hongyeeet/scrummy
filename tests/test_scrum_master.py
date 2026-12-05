"""Acceptance tests for F2 Scrum Master Agent, Speaker Memory, Interjection Gate, and F4 Memory."""

from __future__ import annotations

import asyncio
import os
import tempfile

# Keep unit tests deterministic and offline (no live network calls in CI/sandbox)
os.environ["GEMINI_API_KEY"] = ""

import httpx

from app.main import app
from app.meeting.interjection import InterjectionGate
from app.meeting.pipeline import MeetingPipeline
from app.memory import SharedMemory
from app.seed import seed_if_empty
from app.store.memory_store import MemorySnapshotStore, VersionConflictError
from app.tools import ProjectTools


def _fresh_stack():
    tmp = tempfile.NamedTemporaryFile(suffix=".json", delete=False)
    tmp.close()
    os.unlink(tmp.name)
    store = MemorySnapshotStore(snapshot_path=tmp.name)
    seed_if_empty(store)
    memory = SharedMemory(store)
    tools = ProjectTools(store, memory)
    pipeline = MeetingPipeline(store, memory, tools)
    return store, memory, tools, pipeline, tmp.name


def test_memory_optimistic_concurrency_and_supersede():
    _, memory, _, _, path = _fresh_stack()
    try:
        v0 = memory.version
        e1 = memory.append(
            entry_type="decision",
            text="Use sqlite",
            author_kind="human",
            author_name="Ben",
            source="test",
            base_version=v0,
            auto_merge_on_conflict=False,
        )
        assert e1.version == v0 + 1

        # Stale base_version rejected when auto_merge=False
        try:
            memory.append(
                entry_type="decision",
                text="Stale write",
                author_kind="human",
                author_name="Sarah",
                source="test",
                base_version=v0,
                auto_merge_on_conflict=False,
            )
            assert False, "Expected VersionConflictError"
        except VersionConflictError:
            pass

        # Supersede marks old entry superseded
        e2 = memory.append(
            entry_type="decision",
            text="Use MemorySnapshotStore instead of sqlite",
            author_kind="human",
            author_name="Ben",
            source="test",
            supersedes_id=e1.id,
        )
        diff = memory.get_diff(e2.id)
        assert diff["supersedes"]["status"] == "superseded"
    finally:
        if os.path.exists(path):
            os.unlink(path)


def test_speaker_memory_and_meeting_pipeline():
    _, memory, tools, pipeline, path = _fresh_stack()
    try:
        started = pipeline.start_meeting("Acceptance Standup")
        mtg_id = started["meeting"]["id"]

        transcript = "\n".join([
            "This is Hongyi speaking. I am working on the Gemini Live audio WebSocket relay.",
            "I am blocked on F0.3 Cloud Run deploy because MCP auth is not tested yet.",
            "This is Joely speaking. Decision: we decided to use Gemini Decision 1 for all flag thresholds.",
            "The rule-pack checker F5.1 depends on shared memory store F4.2.",
            "Hard deadline is 3:30 pm today for the Cloud Run deploy.",
        ])
        res = pipeline.ingest_transcript_bulk(mtg_id, transcript)
        utts = res["utterances"]
        assert utts[0]["speaker"] == "Hongyi"
        assert utts[1]["speaker"] == "Hongyi"  # remembered from Speaker Memory!
        assert utts[2]["speaker"] == "Joely"
        assert utts[3]["speaker"] == "Joely"  # remembered!

        flag_types = {f["type"] for f in res["flags_created"]}
        assert {"blocker", "decision", "dependency", "deadline"}.issubset(flag_types)

        # Knowledge graph contains members, tasks, blockers, decisions, deadlines
        graph = res["knowledge_graph"]
        kinds = {n["kind"] for n in graph["nodes"]}
        assert {"member", "task", "blocker", "decision", "deadline"}.issubset(kinds)
        assert len(graph["edges"]) > 0

        # Backlog dependency trace identifies upstream owners
        trace = tools.get_task_dependencies("F0.3")
        assert len(trace["upstream_dependencies"]) >= 2

        # End meeting writes summary to memory
        ended = pipeline.end_meeting(mtg_id)
        assert ended["summary"]["spoken_recap"]
        assert ended["memory_entry_id"]
    finally:
        if os.path.exists(path):
            os.unlink(path)


def test_interjection_gate_policy():
    gate = InterjectionGate()
    assert not gate.is_open
    assert not gate.evaluate_utterance("Just sharing a quick status update.").allow_speech
    assert gate.evaluate_utterance("Hey Scrum Master, who is blocking deploy?").allow_speech
    gate.close()

    # Low probability or low severity stays silent
    assert not gate.evaluate_critical_flag("MEDIUM", 0.95).allow_speech
    assert not gate.evaluate_critical_flag("CRITICAL", 0.80).allow_speech

    # CRITICAL + p >= 0.90 opens gate, then 5-min cooldown blocks immediate repeat
    first = gate.evaluate_critical_flag("CRITICAL", 0.94)
    assert first.allow_speech
    second = gate.evaluate_critical_flag("CRITICAL", 0.96)
    assert not second.allow_speech
    assert second.reason == "proactive_cooldown_active"


def test_http_endpoints():
    async def _run():
        from app.seed import seed_if_empty
        from app.store import get_store

        seed_if_empty(get_store())
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            r = await client.get("/healthz")
            assert r.status_code == 200
            assert r.json() == {"status": "ok"}

            meta = (await client.get("/api/meta")).json()
            assert meta["models"]["live"] == "gemini-3.8-live"
            assert meta["models"]["argon"] == "gemini-4-carbon"
            assert meta["models"]["decision"] == "gemini-decision-1"

            mtg = (await client.post("/api/meetings", json={"title": "API Test Standup"})).json()
            mtg_id = mtg["meeting"]["id"]
            u = (
                await client.post(
                    f"/api/meetings/{mtg_id}/utterance",
                    json={"text": "This is Hongyi speaking, I am blocked on Cloud Run deploy."},
                )
            ).json()
            assert u["utterance"]["speaker"] == "Hongyi"
            assert len(u["new_flags"]) >= 1

            # Verify semantic recall & ontology HTTP endpoints
            ont = (await client.get("/api/memory/ontology")).json()
            assert ont["stats"]["total_entities"] > 0
            assert ont["stats"]["total_triples"] > 0

            rec = (await client.get("/api/memory/recall", params={"q": "Cloud Run Secret Manager"})).json()
            assert rec["count"] >= 1

    asyncio.run(_run())


def test_semantic_recall_ontology_and_auto_supersede():
    _, memory, tools, _, path = _fresh_stack()
    try:
        d1 = memory.append(
            entry_type="decision",
            text="Use Firestore database for project state storage on Cloud Run.",
            author_kind="human",
            author_name="Ben",
            source="test",
        )
        d2 = memory.append(
            entry_type="decision",
            text="Switch to in-memory JSON snapshot instead of Firestore database for project state storage on Cloud Run.",
            author_kind="human",
            author_name="Sarah",
            source="test",
        )
        assert d2.supersedes_id == d1.id
        diff = memory.get_diff(d2.id)
        assert diff["supersedes"]["status"] == "superseded"

        # Semantic recall returns active match
        hits = memory.recall("in-memory JSON snapshot Cloud Run", top_k=5)
        assert len(hits) >= 1
        assert hits[0]["id"] == d2.id

        # Ontology graph includes SUPERSEDES edge and entity query works
        ont = memory.ontology.build_ontology_view()
        preds = {t["predicate"] for t in ont["triples"]}
        assert {"OWNS", "DEPENDS_ON", "BLOCKED_BY", "DECIDED_BY", "SUPERSEDES"}.issubset(preds)

        member_graph = tools.query_ontology("Hongyi")
        assert len(member_graph["matches"]) >= 1
        assert len(member_graph["triples"]) >= 1

        # Human dispute + re-confirm governance
        disputed = memory.dispute_entry(d2.id, "Needs load test", by="Alex")
        assert disputed["status"] == "disputed"
        confirmed = memory.confirm_entry(d2.id, by="Ben")
        assert confirmed["status"] == "active"
    finally:
        if os.path.exists(path):
            os.unlink(path)


def test_unassigned_task_roundtrip():
    """A task can be created/updated with an empty assignee and stays Unassigned."""
    import os

    os.environ["GEMINI_API_KEY"] = ""
    from fastapi.testclient import TestClient

    from app.main import app

    client = TestClient(app)
    created = client.post("/api/tasks", json={"title": "Nobody owns this yet", "assignee": ""})
    assert created.status_code == 200, created.text
    task = created.json()["task"]
    assert task["assignee"] == ""

    assigned = client.patch(f"/api/tasks/{task['id']}", json={"assignee": "JL"}).json()["task"]
    assert assigned["assignee"] == "JL"

    cleared = client.patch(f"/api/tasks/{task['id']}", json={"assignee": ""}).json()["task"]
    assert cleared["assignee"] == ""
