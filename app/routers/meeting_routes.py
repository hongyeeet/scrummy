"""REST and WebSocket routes for F2 — Meeting Scrum Master."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, WebSocket
from pydantic import BaseModel

from app.meeting.knowledge_graph import build_knowledge_graph, compute_backlog_coverage
from app.meeting.live_session import LiveMeetingBridge
from app.meeting.pipeline import MeetingPipeline
from app.memory import SharedMemory
from app.store import get_store
from app.tools import ProjectTools

router = APIRouter(tags=["meeting"])


def _deps() -> tuple[MeetingPipeline, ProjectTools, SharedMemory]:
    store = get_store()
    memory = SharedMemory(store)
    tools = ProjectTools(store, memory)
    pipeline = MeetingPipeline(store, memory, tools)
    return pipeline, tools, memory


class StartMeetingRequest(BaseModel):
    title: str = "Live Sprint Standup"


class UtteranceRequest(BaseModel):
    text: str
    speaker: str | None = None


class BulkTranscriptRequest(BaseModel):
    transcript: str


class AskRequest(BaseModel):
    question: str


class SpeakerSwitchRequest(BaseModel):
    speaker: str


@router.post("/api/meetings")
async def start_meeting(req: StartMeetingRequest) -> dict:
    pipeline, _, _ = _deps()
    return pipeline.start_meeting(title=req.title)


@router.get("/api/meetings")
async def list_meetings() -> list[dict]:
    return get_store().list("meetings")


@router.get("/api/meetings/{meeting_id}")
async def get_meeting(meeting_id: str) -> dict:
    pipeline, tools, memory = _deps()
    meeting = pipeline.get_meeting(meeting_id)
    if not meeting:
        raise HTTPException(status_code=404, detail="Meeting not found")
    return {
        "meeting": meeting.model_dump(),
        "flags": pipeline.get_meeting_flags(meeting_id),
        "knowledge_graph": build_knowledge_graph(get_store(), memory, tools, meeting_id).model_dump(),
        "coverage": compute_backlog_coverage(get_store(), meeting),
    }


@router.post("/api/meetings/{meeting_id}/utterance")
async def post_utterance(meeting_id: str, req: UtteranceRequest) -> dict:
    pipeline, _, _ = _deps()
    try:
        return pipeline.ingest_utterance(meeting_id, req.text, speaker_override=req.speaker, analyze=True)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/api/meetings/{meeting_id}/transcript")
async def post_transcript_bulk(meeting_id: str, req: BulkTranscriptRequest) -> dict:
    pipeline, _, _ = _deps()
    try:
        return pipeline.ingest_transcript_bulk(meeting_id, req.transcript)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/api/meetings/{meeting_id}/speaker")
async def switch_speaker(meeting_id: str, req: SpeakerSwitchRequest) -> dict:
    pipeline, _, _ = _deps()
    meeting = pipeline.get_meeting(meeting_id)
    if not meeting:
        raise HTTPException(status_code=404, detail="Meeting not found")
    meeting.active_speaker = req.speaker.strip() or "Unknown"
    pipeline.save_meeting(meeting)
    return {"active_speaker": meeting.active_speaker}


@router.post("/api/meetings/{meeting_id}/flags/{flag_id}/confirm")
async def confirm_flag(meeting_id: str, flag_id: str) -> dict:
    pipeline, _, _ = _deps()
    try:
        return pipeline.confirm_flag(meeting_id, flag_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/api/meetings/{meeting_id}/flags/{flag_id}/dismiss")
async def dismiss_flag(meeting_id: str, flag_id: str) -> dict:
    pipeline, _, _ = _deps()
    try:
        return pipeline.dismiss_flag(meeting_id, flag_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/api/meetings/{meeting_id}/flags/{flag_id}/undo")
async def undo_flag(meeting_id: str, flag_id: str) -> dict:
    pipeline, _, _ = _deps()
    try:
        return pipeline.undo_flag(meeting_id, flag_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/api/meetings/{meeting_id}/ask")
async def ask_scrum_master(meeting_id: str, req: AskRequest) -> dict:
    pipeline, _, _ = _deps()
    try:
        return pipeline.ask_scrum_master(meeting_id, req.question)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/api/meetings/{meeting_id}/end")
async def end_meeting(meeting_id: str) -> dict:
    pipeline, _, _ = _deps()
    try:
        return pipeline.end_meeting(meeting_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/api/meetings/{meeting_id}/graph")
async def get_meeting_graph(meeting_id: str) -> dict:
    pipeline, tools, memory = _deps()
    meeting = pipeline.get_meeting(meeting_id)
    if not meeting:
        raise HTTPException(status_code=404, detail="Meeting not found")
    return build_knowledge_graph(get_store(), memory, tools, meeting_id).model_dump()


@router.websocket("/ws/meeting/{meeting_id}")
async def meeting_websocket(ws: WebSocket, meeting_id: str) -> None:
    pipeline, tools, _ = _deps()
    meeting = pipeline.get_meeting(meeting_id)
    if not meeting:
        await ws.close(code=4004, reason="Meeting not found")
        return
    bridge = LiveMeetingBridge(meeting_id=meeting_id, pipeline=pipeline, tools=tools)
    await bridge.handle(ws)
