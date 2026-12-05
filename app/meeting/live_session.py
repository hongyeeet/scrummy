"""F2 — Gemini 4 Live (gemini-4-live) WebSocket Voice Session Manager.

Streams browser mic 16kHz PCM audio to Gemini 4 Live, runs real-time speaker memory +
Decision 1 + Argon pipeline on finalized transcriptions, executes non-blocking backlog/memory
tools, and enforces the silent-by-default interjection gate on outgoing 24kHz PCM audio.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect
from google.genai import types

from app.config import get_settings
from app.gemini_client import get_gemini_service
from app.meeting.interjection import InterjectionGate
from app.meeting.pipeline import MeetingPipeline
from app.tools import ProjectTools

logger = logging.getLogger(__name__)


def _build_system_instruction(tools: ProjectTools, meeting_id: str) -> str:
    ctx = tools.get_context()
    project = ctx.get("project") or {}
    backlog = tools.get_backlog_status()
    blockers = tools.get_blockers()
    decisions = ctx.get("recent_decisions", [])[-8:]
    members = [m["name"] for m in ctx.get("members", [])]

    return (
        "You are ScrumMaster Agent sitting live in a fast-paced engineering standup.\n"
        f"Project: {project.get('name', 'ScrumMaster Agent')} | Goal: {project.get('goal', '')}\n"
        f"Deadline: {project.get('deadline', '')} ({project.get('timezone', 'Asia/Singapore')})\n"
        f"Team members: {', '.join(members)}\n"
        f"Backlog snapshot: {json.dumps(backlog, default=str)[:2000]}\n"
        f"Open blockers: {json.dumps(blockers, default=str)[:1200]}\n"
        f"Recent decisions: {json.dumps([d.get('text') for d in decisions])[:800]}\n\n"
        "STRICT RULES:\n"
        "1. When prompted with [MEETING START], immediately greet the team warmly by name, "
        "call out the top blocker or priority task, and ask who wants to give the first update (under 15 seconds).\n"
        "2. After kickoff, stay SILENT by default. Do NOT speak unless explicitly addressed as 'Scrum Master' or 'Scrummy', "
        "prompted with [SYSTEM ALERT], or asked to lead/recap.\n"
        "3. Keep every spoken reply concise: <= 15 seconds (under 40 words).\n"
        "4. When someone is stuck or asks about a task, ALWAYS call your backlog/dependency tools "
        "(get_task_dependencies, get_blockers, get_backlog_status, get_member_tasks) so you name "
        "the exact upstream task and owner they depend on.\n"
        "5. Remember who introduced themselves ('This is Ben speaking...') and address teammates by name.\n"
        "6. Never hallucinate tasks or owners not in project memory."
    )


def _live_tool_declarations() -> list[types.Tool]:
    """Read-only backlog & memory tools for Gemini 4 Live function calling."""
    decls = [
        types.FunctionDeclaration(
            name="get_backlog_status",
            description="Get all backlog tasks grouped by status, owners, critical path, and deadline slack.",
            parameters=types.Schema(type=types.Type.OBJECT, properties={}),
        ),
        types.FunctionDeclaration(
            name="get_task_dependencies",
            description="Find why a task is stuck: returns upstream dependencies, who owns them, downstream dependents, and open blockers.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "task_id_or_title": types.Schema(
                        type=types.Type.STRING,
                        description="Task ID or partial task title",
                    )
                },
                required=["task_id_or_title"],
            ),
        ),
        types.FunctionDeclaration(
            name="get_blockers",
            description="List all open project blockers with severity, blocked task, and upstream owner.",
            parameters=types.Schema(type=types.Type.OBJECT, properties={}),
        ),
        types.FunctionDeclaration(
            name="get_decisions",
            description="List recent confirmed project decisions from shared memory.",
            parameters=types.Schema(type=types.Type.OBJECT, properties={}),
        ),
        types.FunctionDeclaration(
            name="get_deadlines",
            description="Get project/sprint deadlines, meeting deadline flags, and remaining critical-path slack.",
            parameters=types.Schema(type=types.Type.OBJECT, properties={}),
        ),
        types.FunctionDeclaration(
            name="get_member_tasks",
            description="List all tasks owned by a specific team member (e.g., Ben, Sarah, Alex).",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "member_name": types.Schema(type=types.Type.STRING, description="Team member name")
                },
                required=["member_name"],
            ),
        ),
        types.FunctionDeclaration(
            name="recall_memory",
            description="Semantic search across project memory (decisions, facts, blockers, prior meetings) by topic.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "query": types.Schema(type=types.Type.STRING, description="Topic or question to recall from memory")
                },
                required=["query"],
            ),
        ),
        types.FunctionDeclaration(
            name="query_ontology",
            description="Inspect typed ontology graph relations (OWNS, DEPENDS_ON, BLOCKED_BY, DECIDED_BY, SUPERSEDES, CONTRADICTS) around any entity.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "entity_name": types.Schema(type=types.Type.STRING, description="Entity name (member, task, artifact, decision)")
                },
                required=["entity_name"],
            ),
        ),
    ]
    return [types.Tool(function_declarations=decls)]


def _dispatch_tool(tools: ProjectTools, name: str, args: dict[str, Any]) -> dict[str, Any]:
    if name == "get_backlog_status":
        return tools.get_backlog_status()
    if name == "get_task_dependencies":
        return tools.get_task_dependencies(args.get("task_id_or_title", ""))
    if name == "get_blockers":
        return {"blockers": tools.get_blockers()}
    if name == "get_decisions":
        return {"decisions": tools.get_decisions()}
    if name == "get_deadlines":
        return tools.get_deadlines()
    if name == "get_member_tasks":
        return tools.get_member_tasks(args.get("member_name", ""))
    if name == "recall_memory":
        return tools.recall_memory(args.get("query", ""))
    if name == "query_ontology":
        return tools.query_ontology(args.get("entity_name", ""))
    return {"error": f"Unknown tool: {name}"}


class LiveMeetingBridge:
    """Bridges a browser WebSocket to a Gemini 4 Live (gemini-4-live) session."""

    def __init__(self, meeting_id: str, pipeline: MeetingPipeline, tools: ProjectTools) -> None:
        self._meeting_id = meeting_id
        self._pipeline = pipeline
        self._tools = tools
        self._gate = InterjectionGate()
        self._settings = get_settings()
        self._input_buf: list[str] = []
        # While the opening greeting plays, don't feed mic audio back in (echo would interrupt it).
        self._kickoff_until: float = 0.0

    async def handle(self, ws: WebSocket) -> None:
        await ws.accept()
        gemini = get_gemini_service()

        if not gemini.is_configured:
            await ws.send_json({
                "type": "status",
                "mode": "text_only",
                "message": "GEMINI_API_KEY not configured — running in transcript/text mode.",
            })
            await self._handle_text_only_ws(ws)
            return

        client = gemini.get_live_client()
        sys_inst = _build_system_instruction(self._tools, self._meeting_id)
        config = types.LiveConnectConfig(
            response_modalities=[types.Modality.AUDIO],
            system_instruction=types.Content(parts=[types.Part(text=sys_inst)]),
            input_audio_transcription=types.AudioTranscriptionConfig(),
            output_audio_transcription=types.AudioTranscriptionConfig(),
            tools=_live_tool_declarations(),
        )

        try:
            async with client.aio.live.connect(model=self._settings.live_model, config=config) as session:
                await ws.send_json({
                    "type": "status",
                    "mode": "gemini_live",
                    "model": self._settings.live_model,
                    "gate": "kickoff",
                    "message": f"Connected to {self._settings.live_model} — Scrummy is kicking off the standup...",
                })

                recv_task = asyncio.create_task(self._from_gemini(ws, session))
                send_task = asyncio.create_task(self._from_browser(ws, session))

                # Initiate the standup immediately so Scrummy greets the team and starts talking
                self._gate.open_for_reply("kickoff", duration_s=22.0)
                self._kickoff_until = time.monotonic() + 25.0
                await ws.send_json({"type": "gate", "speaking": True, "reason": "kickoff"})
                await session.send_realtime_input(
                    text=(
                        "[MEETING START] Greet the team warmly as Scrummy, briefly mention the current "
                        "top blocker or urgent task from the backlog, and invite the first teammate to share "
                        "their update. Keep it natural and under 15 seconds."
                    )
                )

                done, pending = await asyncio.wait(
                    {recv_task, send_task},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for task in pending:
                    task.cancel()
        except WebSocketDisconnect:
            logger.info("Client disconnected from Live WS for meeting %s", self._meeting_id)
        except Exception as exc:
            logger.exception("Gemini 4 Live session error: %s", exc)
            try:
                await ws.send_json({
                    "type": "error",
                    "message": f"Gemini 4 Live error ({self._settings.live_model}): {exc}. You can still use transcript mode.",
                })
            except Exception:
                pass

    async def _from_browser(self, ws: WebSocket, session: Any) -> None:
        while True:
            msg = await ws.receive_json()
            mtype = msg.get("type")

            if mtype == "audio_chunk":
                if time.monotonic() < self._kickoff_until:
                    continue
                pcm = base64.b64decode(msg["data"])
                await session.send_realtime_input(
                    audio=types.Blob(data=pcm, mime_type="audio/pcm;rate=16000")
                )
            elif mtype == "audio_stream_end":
                await session.send_realtime_input(audio_stream_end=True)
                await self._flush_input_transcript(ws, session)
            elif mtype == "ask":
                question = (msg.get("text") or "What did we miss in the backlog?").strip()
                self._gate.open_for_reply("manual_ask")
                await ws.send_json({"type": "gate", "speaking": True, "reason": "manual_ask"})
                await session.send_realtime_input(
                    text=f"Scrum Master, please answer concisely in under 15 seconds: {question}"
                )
            elif mtype == "lead_next":
                self._gate.open_for_reply("lead_next")
                await ws.send_json({"type": "gate", "speaking": True, "reason": "lead_next"})
                await session.send_realtime_input(
                    text=(
                        "Scrum Master, check get_backlog_status and get_blockers, then briefly "
                        "(under 15 seconds) call out the most urgent undiscussed task or blocker "
                        "and ask its owner for an update."
                    )
                )
            elif mtype == "recap":
                self._gate.open_for_reply("recap")
                await ws.send_json({"type": "gate", "speaking": True, "reason": "recap"})
                await session.send_realtime_input(
                    text="Scrum Master, give a concise spoken recap of decisions, blockers, and deadlines in under 15 seconds."
                )
            elif mtype == "text_utterance":
                text = (msg.get("text") or "").strip()
                speaker = msg.get("speaker")
                if text:
                    await self._process_utterance(ws, session, text, speaker_override=speaker)

    async def _from_gemini(self, ws: WebSocket, session: Any) -> None:
        async for response in session.receive():
            # 1. Handle non-blocking / live function calls from Gemini 4 Live
            tool_call = getattr(response, "tool_call", None)
            if tool_call and getattr(tool_call, "function_calls", None):
                func_responses = []
                for fc in tool_call.function_calls:
                    res = _dispatch_tool(self._tools, fc.name, dict(fc.args or {}))
                    await ws.send_json({
                        "type": "tool_call",
                        "tool": fc.name,
                        "args": dict(fc.args or {}),
                        "model": self._settings.live_model,
                    })
                    func_responses.append(
                        types.FunctionResponse(id=fc.id, name=fc.name, response=res)
                    )
                await session.send_tool_response(function_responses=func_responses)

            # 2. Handle server content (audio chunks + input/output transcriptions + barge-in)
            content = getattr(response, "server_content", None)
            if not content:
                continue

            if getattr(content, "interrupted", False):
                await ws.send_json({"type": "interrupted"})

            # Input transcription (team speaking)
            in_tr = getattr(content, "input_transcription", None)
            if in_tr and getattr(in_tr, "text", None):
                chunk_text = in_tr.text
                self._input_buf.append(chunk_text)
                await ws.send_json({"type": "interim_transcript", "text": "".join(self._input_buf)})

            # Output transcription (Scrum Master speaking) — only forward if gate is open
            out_tr = getattr(content, "output_transcription", None)
            if out_tr and getattr(out_tr, "text", None) and self._gate.is_open:
                await ws.send_json({
                    "type": "agent_transcript",
                    "text": out_tr.text,
                    "model": self._settings.live_model,
                })

            # Audio chunks (24kHz PCM) — strictly gated by Silent-by-Default Interjection Gate
            model_turn = getattr(content, "model_turn", None)
            if model_turn and getattr(model_turn, "parts", None) and self._gate.is_open:
                for part in model_turn.parts:
                    inline = getattr(part, "inline_data", None)
                    if inline and inline.data:
                        b64 = base64.b64encode(inline.data).decode("ascii")
                        await ws.send_json({
                            "type": "audio_out",
                            "mime_type": inline.mime_type or "audio/pcm;rate=24000",
                            "data": b64,
                        })

            if getattr(content, "turn_complete", False):
                self._kickoff_until = 0.0
                await self._flush_input_transcript(ws, session)
                if self._gate.is_open:
                    await ws.send_json({"type": "gate", "speaking": False, "reason": "turn_complete"})

    async def _flush_input_transcript(self, ws: WebSocket, session: Any) -> None:
        text = "".join(self._input_buf).strip()
        self._input_buf.clear()
        if len(text) >= 4:
            await self._process_utterance(ws, session, text)

    async def _process_utterance(
        self,
        ws: WebSocket,
        session: Any,
        text: str,
        speaker_override: str | None = None,
    ) -> None:
        # Check wake word immediately
        wake_dec = self._gate.evaluate_utterance(text)
        if wake_dec.allow_speech:
            await ws.send_json({"type": "gate", "speaking": True, "reason": wake_dec.reason})

        # Run Speaker Memory + Decision 1 + Argon pipeline in worker thread
        result = await asyncio.to_thread(
            self._pipeline.ingest_utterance,
            self._meeting_id,
            text,
            speaker_override,
            True,
        )
        await ws.send_json({"type": "pipeline_update", **result})

        # Mid-session context update (Gemini 4 Live capability) when speaker or flags change
        if result.get("speaker_changed") or result.get("new_flags"):
            await self._try_context_update(session)

        # Evaluate CRITICAL/HIGH p >= 0.90 proactive interjection
        alert = result.get("critical_alert")
        if alert:
            flag = alert["flag"]
            crit_dec = self._gate.evaluate_critical_flag(flag["severity"], float(flag["p"]))
            if crit_dec.allow_speech:
                await ws.send_json({"type": "gate", "speaking": True, "reason": crit_dec.reason})
                trace = alert.get("dependency_trace")
                await session.send_realtime_input(
                    text=(
                        f"[SYSTEM ALERT — CRITICAL {flag['type'].upper()} p={flag['p']}]: "
                        f"{flag['text']}. Dependency trace: {json.dumps(trace, default=str)[:500]}. "
                        "Interject concisely in under 15 seconds to flag this blocker/risk and name who it depends on."
                    )
                )

    async def _try_context_update(self, session: Any) -> None:
        """Use Gemini 4 Live mid-session send_context_update when available."""
        updater = getattr(session, "send_context_update", None)
        if callable(updater):
            try:
                sys_inst = _build_system_instruction(self._tools, self._meeting_id)
                await updater(system_instruction=types.Content(parts=[types.Part(text=sys_inst)]))
            except Exception as exc:
                logger.debug("send_context_update skipped: %s", exc)

    async def _handle_text_only_ws(self, ws: WebSocket) -> None:
        try:
            while True:
                msg = await ws.receive_json()
                mtype = msg.get("type")
                if mtype == "text_utterance":
                    res = await asyncio.to_thread(
                        self._pipeline.ingest_utterance,
                        self._meeting_id,
                        msg.get("text", ""),
                        msg.get("speaker"),
                        True,
                    )
                    await ws.send_json({"type": "pipeline_update", **res})
                elif mtype in ("ask", "lead_next"):
                    q = msg.get("text") or "What is missing from the backlog and who is blocked?"
                    ans = await asyncio.to_thread(self._pipeline.ask_scrum_master, self._meeting_id, q)
                    await ws.send_json({"type": "agent_transcript", "text": ans["answer"], "model": "gemini-4-argon"})
        except WebSocketDisconnect:
            pass
