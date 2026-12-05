"""F2 — Meeting Pipeline: Transcript windowing -> Decision 1 -> Argon -> Tools -> Shared Memory."""

from __future__ import annotations

import logging
import re
from typing import Any

from pydantic import BaseModel, Field

from app.gemini_client import get_gemini_service
from app.meeting.knowledge_graph import build_knowledge_graph, compute_backlog_coverage
from app.meeting.speaker_memory import SpeakerMemoryTracker
from app.memory import SharedMemory
from app.models import Flag, Meeting, utc_now_iso
from app.store.memory_store import Store
from app.tools import ProjectTools

logger = logging.getLogger(__name__)

PROPOSE_THRESHOLD = 0.70
AUTO_CONFIRM_THRESHOLD = 0.90


class ExtractedFlagItem(BaseModel):
    type: str = Field(description="dependency | deadline | blocker | decision | action | risk")
    text: str = Field(description="Concise structured summary of the item")
    quote: str = Field(description="Exact short quote from transcript")
    task_id: str | None = Field(default=None, description="Matching task ID from backlog, or null")
    owner_name: str | None = Field(default=None, description="Owner member name, or null")
    due: str | None = Field(default=None, description="ISO 8601 timestamp anchored to meeting start, or null")
    needs_confirmation: bool = Field(default=False, description="True if deadline phrase is ambiguous")
    depends_on_task_id: str | None = Field(default=None, description="Upstream task ID if dependency/blocker, or null")
    severity: str = Field(default="MEDIUM", description="CRITICAL | HIGH | MEDIUM | LOW")


class ExtractedFlagBatch(BaseModel):
    items: list[ExtractedFlagItem] = Field(default_factory=list)
    mentioned_task_ids: list[str] = Field(default_factory=list)


class MeetingSummarySchema(BaseModel):
    decisions: list[str] = Field(default_factory=list)
    blockers: list[str] = Field(default_factory=list)
    deadlines: list[str] = Field(default_factory=list)
    dependencies: list[str] = Field(default_factory=list)
    actions: list[str] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)
    spoken_recap: str = Field(default="", description="Concise <= 35 word spoken recap (<= 15 seconds).")


class MeetingPipeline:
    """Orchestrates live transcript attribution, Decision 1 flagging, Argon extraction, and memory writes."""

    def __init__(self, store: Store, memory: SharedMemory, tools: ProjectTools) -> None:
        self._store = store
        self._memory = memory
        self._tools = tools
        self._speakers = SpeakerMemoryTracker(store, tools)

    def start_meeting(self, title: str = "Live Sprint Standup") -> dict[str, Any]:
        from app.models import SpeakerProfile

        ctx = self._memory.get_context()
        project = ctx.get("project")
        sprint = ctx.get("current_sprint")

        # Cross-meeting episodic memory: pre-hydrate speakers learned in prior meetings
        prior_speakers: dict[str, SpeakerProfile] = {}
        for sp in ctx.get("speaker_profiles", []):
            name = sp.get("speaker_name")
            if name:
                prior_speakers[name] = SpeakerProfile(
                    speaker_name=name,
                    member_id=sp.get("member_id"),
                    intro_quote=sp.get("intro_quote", ""),
                    owned_task_ids=sp.get("owned_task_ids", []),
                )

        meeting = Meeting(
            project_id=project["id"] if project else "proj_default",
            sprint_id=sprint["id"] if sprint else "spr_1",
            title=title,
            speaker_profiles=prior_speakers,
        )
        self._store.put("meetings", meeting.id, meeting.model_dump())
        self._memory.log_activity(
            agent="scrum-master",
            model="gemini-4-live",
            action="start_meeting",
            summary=f"Started meeting '{title}' (memory v{ctx['memory_version']})",
            refs=[meeting.id],
        )
        return {
            "meeting": meeting.model_dump(),
            "context_version": ctx["memory_version"],
            "knowledge_graph": build_knowledge_graph(self._store, self._memory, self._tools, meeting.id).model_dump(),
            "coverage": compute_backlog_coverage(self._store, meeting),
        }

    def get_meeting(self, meeting_id: str) -> Meeting | None:
        raw = self._store.get("meetings", meeting_id)
        return Meeting.model_validate(raw) if raw else None

    def save_meeting(self, meeting: Meeting) -> None:
        self._store.put("meetings", meeting.id, meeting.model_dump())

    def get_meeting_flags(self, meeting_id: str) -> list[dict[str, Any]]:
        return [f for f in self._store.list("flags") if f.get("meeting_id") == meeting_id]

    def ingest_utterance(
        self,
        meeting_id: str,
        text: str,
        speaker_override: str | None = None,
        analyze: bool = True,
    ) -> dict[str, Any]:
        """Attribute a spoken/typed utterance, update speaker memory, and run Decision 1 + Argon."""
        meeting = self.get_meeting(meeting_id)
        if not meeting:
            raise ValueError(f"Meeting '{meeting_id}' not found")

        entry, speaker_changed = self._speakers.attribute(meeting, text, speaker_override=speaker_override)
        meeting.transcript.append(entry)

        # Quick keyword scan to mark discussed backlog tasks immediately
        self._mark_discussed_tasks(meeting, text)
        self.save_meeting(meeting)

        new_flags: list[dict[str, Any]] = []
        critical_alert: dict[str, Any] | None = None
        decision_meta: dict[str, Any] = {}

        if analyze and len(text.strip()) >= 8:
            window_text = f"[{entry.speaker}]: {entry.text}"
            new_flags, critical_alert, decision_meta = self.analyze_window(meeting, window_text, entry.speaker)

        return {
            "utterance": entry.model_dump(),
            "speaker_changed": speaker_changed,
            "active_speaker": meeting.active_speaker,
            "speaker_profiles": {k: v.model_dump() for k, v in meeting.speaker_profiles.items()},
            "new_flags": new_flags,
            "critical_alert": critical_alert,
            "decision_meta": decision_meta,
            "knowledge_graph": build_knowledge_graph(self._store, self._memory, self._tools, meeting.id).model_dump(),
            "coverage": compute_backlog_coverage(self._store, meeting),
        }

    def ingest_transcript_bulk(self, meeting_id: str, raw_transcript: str) -> dict[str, Any]:
        """Run a multi-line pasted/uploaded transcript through the exact same pipeline."""
        lines = [ln.strip() for ln in raw_transcript.splitlines() if ln.strip()]
        utterances = []
        all_new_flags = []
        last_result: dict[str, Any] = {}
        for line in lines:
            res = self.ingest_utterance(meeting_id, line, analyze=True)
            utterances.append(res["utterance"])
            all_new_flags.extend(res["new_flags"])
            last_result = res

        meeting = self.get_meeting(meeting_id)
        return {
            "meeting_id": meeting_id,
            "lines_processed": len(lines),
            "utterances": utterances,
            "flags_created": all_new_flags,
            "active_speaker": meeting.active_speaker if meeting else "Unknown",
            "speaker_profiles": {k: v.model_dump() for k, v in meeting.speaker_profiles.items()} if meeting else {},
            "knowledge_graph": last_result.get("knowledge_graph"),
            "coverage": last_result.get("coverage"),
        }

    def analyze_window(
        self,
        meeting: Meeting,
        window_text: str,
        speaker: str,
    ) -> tuple[list[dict[str, Any]], dict[str, Any] | None, dict[str, Any]]:
        """Section 9 core: 1 Decision 1 batch call -> threshold gate -> Argon structured extraction."""
        tasks = self._store.list("tasks")
        open_tasks = [t for t in tasks if t.get("status") != "done"]
        task_choices = {t["id"]: t["title"] for t in open_tasks}
        task_choices["none"] = "No specific backlog task referenced"

        questions: dict[str, dict[str, Any]] = {
            "is_dependency": {
                "type": "noul",
                "instructions": "Does someone say one piece of work depends on or waits on another task or person?",
            },
            "is_blocker": {
                "type": "noul",
                "instructions": "Does someone say they are blocked, stuck, or unable to proceed?",
            },
            "has_deadline": {
                "type": "noul",
                "instructions": "Is a specific date, time, or deadline commitment stated?",
            },
            "is_decision": {
                "type": "noul",
                "instructions": "Is a decision made committing to one option among alternatives (scope, tech, ownership, or schedule)?",
            },
            "is_action": {
                "type": "noul",
                "instructions": "Is someone taking on or being assigned a concrete action item?",
            },
            "is_risk": {
                "type": "noul",
                "instructions": "Is a risk to the schedule, demo, or scope raised?",
            },
            "related_task": {
                "type": "choice",
                "instructions": "Which open backlog task is most relevant to this statement?",
                "criteria": task_choices,
            },
            "urgency": {
                "type": "score",
                "instructions": "How urgent is this statement for the project deadline?",
                "criteria": ["none", "low", "medium", "high", "critical"],
            },
        }

        gemini = get_gemini_service()
        used_fallback = False
        if gemini.is_configured:
            try:
                answers, used_fallback = gemini.call_decisions(window_text, questions)
            except Exception as exc:
                logger.warning("Gemini Decision/Argon unavailable, using deterministic heuristic: %s", exc)
                answers = self._offline_heuristic_scores(window_text, open_tasks)
                used_fallback = True
        else:
            answers = self._offline_heuristic_scores(window_text, open_tasks)
            used_fallback = True

        # Map Decision 1 noul keys -> flag types
        signal_map = {
            "is_dependency": "dependency",
            "is_blocker": "blocker",
            "has_deadline": "deadline",
            "is_decision": "decision",
            "is_action": "action",
            "is_risk": "risk",
        }
        triggered: list[tuple[str, float]] = []
        for qkey, ftype in signal_map.items():
            p_val = float(answers.get(qkey, {}).get("p", 0.0))
            if p_val >= PROPOSE_THRESHOLD:
                triggered.append((ftype, p_val))

        related_task_id = answers.get("related_task", {}).get("choice")
        if related_task_id == "none":
            related_task_id = None
        urgency_norm = float(answers.get("urgency", {}).get("normalized", 0.0))

        if related_task_id and related_task_id not in meeting.discussed_task_ids:
            meeting.discussed_task_ids.append(related_task_id)
            self.save_meeting(meeting)

        if not triggered:
            return [], None, {"answers": answers, "used_fallback": used_fallback, "triggered": []}

        # Extract structured fields with Gemini 4 Argon
        extracted_items = self._extract_structured_flags(
            meeting=meeting,
            window_text=window_text,
            speaker=speaker,
            triggered=triggered,
            related_task_id=related_task_id,
            urgency_norm=urgency_norm,
        )

        created_flags: list[dict[str, Any]] = []
        critical_alert: dict[str, Any] | None = None
        members = self._store.list("members")
        member_by_name = {m["name"].lower(): m["id"] for m in members}

        for item in extracted_items:
            # Match probability from Decision 1
            p_match = next((p for ft, p in triggered if ft == item.type), max(p for _, p in triggered))
            auto_confirm = p_match >= AUTO_CONFIRM_THRESHOLD
            owner_id = member_by_name.get((item.owner_name or speaker).lower())

            # Determine severity
            sev = item.severity.upper() if item.severity else "MEDIUM"
            if sev not in ("CRITICAL", "HIGH", "MEDIUM", "LOW"):
                sev = "HIGH" if urgency_norm >= 0.75 else "MEDIUM"

            flag = Flag(
                meeting_id=meeting.id,
                type=item.type if item.type in ("dependency", "deadline", "blocker", "decision", "action", "risk") else "blocker",  # type: ignore[arg-type]
                text=item.text,
                quote=item.quote or window_text[:140],
                speaker=speaker,
                task_id=item.task_id or related_task_id,
                owner_id=owner_id,
                due=item.due,
                needs_confirmation=item.needs_confirmation,
                depends_on_task_id=item.depends_on_task_id,
                severity=sev,  # type: ignore[arg-type]
                p=round(p_match, 3),
                urgency=round(urgency_norm, 3),
                status="confirmed" if auto_confirm else "proposed",
                auto=auto_confirm,
                model_used="gemini-4-argon (fallback)" if used_fallback else "gemini-decision-1",
                fallback=used_fallback,
            )
            self._store.put("flags", flag.id, flag.model_dump())

            if flag.task_id and flag.task_id not in meeting.discussed_task_ids:
                meeting.discussed_task_ids.append(flag.task_id)
                self.save_meeting(meeting)

            if auto_confirm:
                self._apply_confirmed_flag(flag)

            created_flags.append(flag.model_dump())

            # Check Section 9 interjection trigger: CRITICAL/HIGH and p >= 0.90
            if flag.p >= AUTO_CONFIRM_THRESHOLD and flag.severity in ("CRITICAL", "HIGH"):
                dep_trace = self._tools.get_task_dependencies(flag.task_id) if flag.task_id else None
                critical_alert = {
                    "flag": flag.model_dump(),
                    "dependency_trace": dep_trace,
                }

        return created_flags, critical_alert, {"answers": answers, "used_fallback": used_fallback, "triggered": triggered}

    def _extract_structured_flags(
        self,
        meeting: Meeting,
        window_text: str,
        speaker: str,
        triggered: list[tuple[str, float]],
        related_task_id: str | None,
        urgency_norm: float,
    ) -> list[ExtractedFlagItem]:
        gemini = get_gemini_service()
        ctx = self._memory.get_context()
        project = ctx.get("project") or {}
        tasks_brief = [
            {"id": t["id"], "title": t["title"], "owner_id": t.get("owner_id"), "status": t["status"]}
            for t in ctx.get("tasks", [])
        ]
        members_brief = [{"id": m["id"], "name": m["name"]} for m in ctx.get("members", [])]

        if gemini.is_configured:
            try:
                prompt = (
                    "You are the ScrumMaster extraction agent (Gemini 4 Argon). Extract structured meeting flags "
                    "for the triggered types below.\n"
                    f"Project timezone: {project.get('timezone', 'Asia/Singapore')}\n"
                    f"Meeting start (UTC ISO anchor for relative deadlines): {meeting.start}\n"
                    f"Active speaker: {speaker}\n"
                    f"Triggered types (with probabilities): {triggered}\n"
                    f"Likely related task_id: {related_task_id}\n"
                    f"Members: {members_brief}\n"
                    f"Backlog tasks: {tasks_brief}\n\n"
                    f"TRANSCRIPT WINDOW:\n{window_text}\n\n"
                    "Rules:\n"
                    "- Create one item per triggered type that is genuinely present.\n"
                    "- Normalize deadlines to ISO 8601 using the meeting start anchor; if ambiguous (e.g. 'later' or 'soon'), set needs_confirmation=true.\n"
                    "- Use exact task_id values from Backlog tasks when applicable.\n"
                    "- Set severity to CRITICAL if it blocks the demo/deadline or is on critical path, else HIGH/MEDIUM/LOW."
                )
                batch = gemini.call_argon_json(prompt, ExtractedFlagBatch, max_output_tokens=700)
                if isinstance(batch, ExtractedFlagBatch) and batch.items:
                    for tid in batch.mentioned_task_ids:
                        if tid not in meeting.discussed_task_ids:
                            meeting.discussed_task_ids.append(tid)
                    self.save_meeting(meeting)
                    return batch.items
            except Exception as exc:
                logger.warning("Argon structured extraction failed, using fallback extractor: %s", exc)

        # Deterministic structured fallback when offline or if Argon errors
        items = []
        for ftype, _ in triggered:
            sev = "CRITICAL" if (ftype == "blocker" or urgency_norm >= 0.8) else "HIGH" if ftype in ("deadline", "dependency") else "MEDIUM"
            items.append(
                ExtractedFlagItem(
                    type=ftype,
                    text=window_text.split("]:", 1)[-1].strip()[:140],
                    quote=window_text[:140],
                    task_id=related_task_id,
                    owner_name=speaker if speaker != "Unknown" else None,
                    due=self._extract_simple_due(window_text) if ftype == "deadline" else None,
                    needs_confirmation=(ftype == "deadline"),
                    severity=sev,
                )
            )
        return items

    def _apply_confirmed_flag(self, flag: Flag) -> None:
        """Apply a confirmed flag via the internal tool layer and log to Shared Memory (F4)."""
        if flag.type == "dependency" and flag.task_id and flag.depends_on_task_id:
            self._tools.add_dependency(
                task_id=flag.task_id,
                depends_on_task_id=flag.depends_on_task_id,
                reason=flag.text,
                author_name="scrum-master",
            )
        elif flag.type == "blocker" and flag.task_id:
            self._tools.flag_blocker(
                task_id=flag.task_id,
                description=flag.text,
                blocked_by_task_id=flag.depends_on_task_id,
                author_name="scrum-master",
            )
        elif flag.type == "decision":
            self._tools.log_decision(
                text=flag.text,
                rationale=f"Meeting quote ({flag.speaker}): {flag.quote}",
                task_id=flag.task_id,
                author_name="scrum-master",
            )
        else:
            self._memory.append(
                entry_type="meeting_note",
                text=f"[{flag.type.upper()}] {flag.text}" + (f" (due: {flag.due})" if flag.due else ""),
                author_kind="agent",
                author_name="scrum-master",
                source=f"meeting:{flag.meeting_id}",
                structured=flag.model_dump(),
                refs=[r for r in [flag.meeting_id, flag.id, flag.task_id] if r],
                confidence=flag.p,
            )
            self._memory.log_activity(
                agent="scrum-master",
                model=flag.model_used,
                action=f"confirm_{flag.type}",
                summary=flag.text[:90],
                refs=[flag.meeting_id, flag.id],
            )

    def confirm_flag(self, meeting_id: str, flag_id: str) -> dict[str, Any]:
        raw = self._store.get("flags", flag_id)
        if not raw or raw.get("meeting_id") != meeting_id:
            raise ValueError("Flag not found")
        flag = Flag.model_validate(raw)
        if flag.status != "confirmed":
            flag.status = "confirmed"
            self._store.put("flags", flag.id, flag.model_dump())
            self._apply_confirmed_flag(flag)
        return {
            "flag": flag.model_dump(),
            "knowledge_graph": build_knowledge_graph(self._store, self._memory, self._tools, meeting_id).model_dump(),
        }

    def dismiss_flag(self, meeting_id: str, flag_id: str) -> dict[str, Any]:
        raw = self._store.get("flags", flag_id)
        if not raw or raw.get("meeting_id") != meeting_id:
            raise ValueError("Flag not found")
        flag = Flag.model_validate(raw)
        flag.status = "dismissed"
        self._store.put("flags", flag.id, flag.model_dump())
        return {
            "flag": flag.model_dump(),
            "knowledge_graph": build_knowledge_graph(self._store, self._memory, self._tools, meeting_id).model_dump(),
        }

    def undo_flag(self, meeting_id: str, flag_id: str) -> dict[str, Any]:
        raw = self._store.get("flags", flag_id)
        if not raw or raw.get("meeting_id") != meeting_id:
            raise ValueError("Flag not found")
        flag = Flag.model_validate(raw)
        flag.status = "proposed"
        flag.auto = False
        self._store.put("flags", flag.id, flag.model_dump())
        self._memory.append(
            entry_type="meeting_note",
            text=f"Auto-confirmed flag undone by human: {flag.text}",
            author_kind="human",
            author_name="user",
            source=f"meeting:{meeting_id}",
            refs=[meeting_id, flag_id],
        )
        return {
            "flag": flag.model_dump(),
            "knowledge_graph": build_knowledge_graph(self._store, self._memory, self._tools, meeting_id).model_dump(),
        }

    def ask_scrum_master(self, meeting_id: str, question: str) -> dict[str, Any]:
        """Answer a direct question or 'lead next item' prompt grounded in backlog & memory."""
        meeting = self.get_meeting(meeting_id)
        if not meeting:
            raise ValueError("Meeting not found")
        ctx = self._memory.get_context()
        backlog = self._tools.get_backlog_status()
        blockers = self._tools.get_blockers()
        coverage = compute_backlog_coverage(self._store, meeting)

        gemini = get_gemini_service()
        if gemini.is_configured:
            prompt = (
                "You are the ScrumMaster Agent sitting in a live standup. Answer concisely (<= 45 words, "
                "under 15 seconds spoken) using ONLY the facts below. If asked what's missing or who is "
                "blocking whom, name the exact task and owner.\n\n"
                f"Question: {question}\n"
                f"Backlog status: {backlog}\n"
                f"Open blockers: {blockers}\n"
                f"Missing from discussion so far: {coverage['missing_tasks']}\n"
                f"Silent members: {coverage['silent_members']}\n"
                f"Recent decisions: {ctx['recent_decisions'][-5:]}\n"
            )
            answer, _ = gemini.call_argon_text(prompt, max_output_tokens=180, thinking_level="low", fast=True)
        else:
            missing_titles = [t["title"] for t in coverage["missing_tasks"][:3]]
            answer = (
                f"Open blockers: {len(blockers)}. "
                f"Still undiscussed in backlog: {', '.join(missing_titles) or 'none'}."
            )

        self._memory.log_activity(
            agent="scrum-master",
            model="gemini-4-argon",
            action="answer_question",
            summary=f"Q: {question[:50]} -> A: {answer[:60]}",
            refs=[meeting_id],
        )
        return {"answer": answer, "coverage": coverage, "blockers": blockers}

    def end_meeting(self, meeting_id: str) -> dict[str, Any]:
        """Generate structured summary (decisions, blockers, deadlines, dependencies) + <=15s recap."""
        meeting = self.get_meeting(meeting_id)
        if not meeting:
            raise ValueError("Meeting not found")

        flags = self.get_meeting_flags(meeting_id)
        coverage = compute_backlog_coverage(self._store, meeting)
        transcript_text = "\n".join(f"[{u.speaker}]: {u.text}" for u in meeting.transcript)

        gemini = get_gemini_service()
        if gemini.is_configured and transcript_text:
            try:
                prompt = (
                    "Summarize this standup meeting strictly from the transcript and flags below. "
                    "Include a spoken_recap of <= 35 words (<= 15 seconds spoken).\n\n"
                    f"TRANSCRIPT:\n{transcript_text}\n\n"
                    f"FLAGS:\n{flags}\n\n"
                    f"UNDISCUSSED BACKLOG ITEMS:\n{coverage['missing_tasks']}"
                )
                summary_obj = gemini.call_argon_json(prompt, MeetingSummarySchema, max_output_tokens=600)
                summary = summary_obj.model_dump()
            except Exception as exc:
                logger.warning("Argon meeting summary failed, using flag aggregation: %s", exc)
                summary = self._fallback_summary(flags, coverage)
        else:
            summary = self._fallback_summary(flags, coverage)

        meeting.status = "ended"
        meeting.end = utc_now_iso()
        meeting.summary = summary
        self.save_meeting(meeting)

        entry = self._memory.append(
            entry_type="meeting_note",
            text=f"Meeting '{meeting.title}' summary: {summary.get('spoken_recap', '')}",
            author_kind="agent",
            author_name="scrum-master",
            source=f"meeting:{meeting_id}:end",
            structured=summary,
            refs=[meeting_id],
        )
        self._memory.log_activity(
            agent="scrum-master",
            model="gemini-4-argon",
            action="end_meeting",
            summary=summary.get("spoken_recap", "Meeting ended")[:90],
            refs=[meeting_id, entry.id],
        )
        return {
            "meeting": meeting.model_dump(),
            "summary": summary,
            "coverage": coverage,
            "memory_entry_id": entry.id,
        }

    def _fallback_summary(self, flags: list[dict[str, Any]], coverage: dict[str, Any]) -> dict[str, Any]:
        active = [f for f in flags if f.get("status") != "dismissed"]
        decisions = [f["text"] for f in active if f["type"] == "decision"]
        blockers = [f["text"] for f in active if f["type"] == "blocker"]
        deadlines = [f["text"] for f in active if f["type"] == "deadline"]
        dependencies = [f["text"] for f in active if f["type"] == "dependency"]
        actions = [f["text"] for f in active if f["type"] == "action"]
        open_q = [f"No update yet on '{t['title']}' ({t['owner']})" for t in coverage["missing_tasks"][:3]]
        recap = (
            f"Wrap-up: logged {len(decisions)} decisions, {len(blockers)} blockers, "
            f"{len(deadlines)} deadlines, and {len(dependencies)} dependencies. "
            f"{len(coverage['missing_tasks'])} backlog tasks still need an update."
        )
        return {
            "decisions": decisions,
            "blockers": blockers,
            "deadlines": deadlines,
            "dependencies": dependencies,
            "actions": actions,
            "open_questions": open_q,
            "spoken_recap": recap,
        }

    def _mark_discussed_tasks(self, meeting: Meeting, text: str) -> None:
        low = text.lower()
        for t in self._store.list("tasks"):
            if t["id"] in meeting.discussed_task_ids:
                continue
            keywords = [w.lower() for w in re.findall(r"[a-zA-Z0-9_-]{4,}", t["title"])]
            if sum(1 for kw in keywords if kw in low) >= 2 or t["id"].lower() in low:
                meeting.discussed_task_ids.append(t["id"])

    def _extract_simple_due(self, text: str) -> str | None:
        m = re.search(r"\b(\d{1,2}(?::\d{2})?\s*(?:am|pm)|today|tomorrow|friday|3:30|4:00)\b", text, re.IGNORECASE)
        return m.group(1) if m else None

    def _offline_heuristic_scores(
        self, window_text: str, open_tasks: list[dict[str, Any]]
    ) -> dict[str, dict[str, Any]]:
        """Deterministic fallback only when GEMINI_API_KEY is absent (e.g., offline unit tests)."""
        low = window_text.lower()
        def score(words: tuple[str, ...], strong: tuple[str, ...] = ()) -> float:
            if any(w in low for w in strong):
                return 0.93
            if any(w in low for w in words):
                return 0.80
            return 0.10

        best_task = "none"
        best_hits = 0
        for t in open_tasks:
            kws = [w.lower() for w in re.findall(r"[a-zA-Z0-9_-]{4,}", t["title"])]
            hits = sum(1 for kw in kws if kw in low)
            if hits > best_hits:
                best_hits = hits
                best_task = t["id"]

        return {
            "is_dependency": {"type": "noul", "p": score(("depends on", "waiting on", "after ", "before "), ("blocked by", "depends on"))},
            "is_blocker": {"type": "noul", "p": score(("stuck", "can't proceed", "failing"), ("blocked", "blocker", "critical blocker"))},
            "has_deadline": {"type": "noul", "p": score(("by ", "deadline", "due ", "pm", "am", "tomorrow"), ("deadline is", "must ship by", "by 3:30", "by 4"))},
            "is_decision": {"type": "noul", "p": score(("let's use", "we will use", "agreed", "instead of"), ("decided", "decision:"))},
            "is_action": {"type": "noul", "p": score(("i will", "i'll", "action:", "take care of"))},
            "is_risk": {"type": "noul", "p": score(("risk", "might slip", "might miss", "tight"))},
            "related_task": {"type": "choice", "choice": best_task, "probabilities": {best_task: 0.85}},
            "urgency": {"type": "score", "score": 0.85 if "blocked" in low or "deadline" in low else 0.4, "normalized": 0.85 if "blocked" in low or "deadline" in low else 0.4},
        }
