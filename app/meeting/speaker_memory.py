"""Speaker Identity & Memory tracker for live meeting transcripts.

Detects self-introductions like 'This is Ben speaking: ...', persists the speaker
profile into Shared Project Memory (F4), and attributes subsequent turns.
"""

from __future__ import annotations

import re
from typing import Any

from app.models import Meeting, SpeakerProfile, TranscriptEntry
from app.store.memory_store import Store
from app.tools import ProjectTools

# Matches: "This is Ben speaking...", "Hi, this is Sarah", "Ben here:", "I'm Alex", "My name is Ben"
_INTRO_PATTERNS = [
    re.compile(r"\bthis\s+is\s+([A-Z][a-zA-Z]{1,20})(?:\s+speaking)?\b", re.IGNORECASE),
    re.compile(r"\b(?:hi|hey|hello)[,\s]+(?:i['’]?m|i\s+am)\s+([A-Z][a-zA-Z]{1,20})\b", re.IGNORECASE),
    re.compile(r"^\s*(?:i['’]?m|i\s+am)\s+([A-Z][a-zA-Z]{1,20})\b", re.IGNORECASE),
    re.compile(r"\bmy\s+name\s+is\s+([A-Z][a-zA-Z]{1,20})\b", re.IGNORECASE),
    re.compile(r"^\s*([A-Z][a-zA-Z]{1,20})\s+here\b", re.IGNORECASE),
    re.compile(r"^\s*([A-Z][a-zA-Z]{1,20})\s*:\s+"),
]

_STOPWORDS = {
    "the", "a", "an", "not", "just", "also", "still", "currently", "blocked",
    "working", "scrum", "master", "team", "everyone", "update", "status",
}


class SpeakerMemoryTracker:
    """Resolves who is speaking from self-intros, manual override, or backlog ownership."""

    def __init__(self, store: Store, tools: ProjectTools) -> None:
        self._store = store
        self._tools = tools

    def attribute(
        self,
        meeting: Meeting,
        text: str,
        speaker_override: str | None = None,
    ) -> tuple[TranscriptEntry, bool]:
        """Attribute an utterance to a speaker. Returns (TranscriptEntry, speaker_changed)."""
        members = self._store.list("members")
        member_by_lower = {m["name"].lower(): m for m in members}
        tasks = self._store.list("tasks")
        prev_speaker = meeting.active_speaker

        # 1. Explicit manual override (from UI speaker chip or structured upload)
        if speaker_override and speaker_override.strip() and speaker_override.strip().lower() != "auto":
            name = speaker_override.strip()
            matched = member_by_lower.get(name.lower())
            canonical = matched["name"] if matched else name
            meeting.active_speaker = canonical
            if canonical not in meeting.speaker_profiles:
                self._enroll_speaker(meeting, canonical, matched["id"] if matched else None, text)
            entry = TranscriptEntry(
                speaker=canonical,
                member_id=matched["id"] if matched else None,
                speaker_source="manual",
                text=text.strip(),
            )
            return entry, canonical != prev_speaker

        # 2. Voice self-introduction ("This is Ben speaking...")
        detected_name = self._detect_self_intro(text, member_by_lower)
        if detected_name:
            matched = member_by_lower.get(detected_name.lower())
            canonical = matched["name"] if matched else detected_name.title()
            meeting.active_speaker = canonical
            if canonical not in meeting.speaker_profiles:
                self._enroll_speaker(meeting, canonical, matched["id"] if matched else None, text)
            entry = TranscriptEntry(
                speaker=canonical,
                member_id=matched["id"] if matched else None,
                speaker_source="intro",
                text=text.strip(),
            )
            return entry, canonical != prev_speaker

        # 3. Keep currently active speaker from memory if already established
        if meeting.active_speaker and meeting.active_speaker != "Unknown":
            matched = member_by_lower.get(meeting.active_speaker.lower())
            entry = TranscriptEntry(
                speaker=meeting.active_speaker,
                member_id=matched["id"] if matched else None,
                speaker_source="intro",
                text=text.strip(),
            )
            return entry, False

        # 4. Infer speaker from backlog task ownership when active speaker is still Unknown
        inferred = self._infer_from_backlog(text, members, tasks)
        if inferred:
            meeting.active_speaker = inferred["name"]
            entry = TranscriptEntry(
                speaker=inferred["name"],
                member_id=inferred["id"],
                speaker_source="backlog_inferred",
                text=text.strip(),
            )
            return entry, True

        return TranscriptEntry(speaker="Unknown", speaker_source="unknown", text=text.strip()), False

    def _detect_self_intro(self, text: str, member_by_lower: dict[str, dict[str, Any]]) -> str | None:
        for pat in _INTRO_PATTERNS:
            m = pat.search(text)
            if m:
                candidate = m.group(1).strip()
                if candidate.lower() in _STOPWORDS:
                    continue
                # Prefer known team member name if matched, else accept explicit intro name
                if candidate.lower() in member_by_lower:
                    return member_by_lower[candidate.lower()]["name"]
                return candidate
        return None

    def _infer_from_backlog(
        self,
        text: str,
        members: list[dict[str, Any]],
        tasks: list[dict[str, Any]],
    ) -> dict[str, Any] | None:
        low = text.lower()
        if not any(pron in low for pron in ("i'm ", "i am ", "my task", "i finished", "i'm stuck", "i am stuck", "working on")):
            return None
        member_by_id = {m["id"]: m for m in members}
        best_member = None
        best_hits = 0
        for t in tasks:
            owner_id = t.get("owner_id")
            if not owner_id or owner_id not in member_by_id:
                continue
            keywords = [w.lower() for w in re.findall(r"[a-zA-Z0-9_-]{4,}", t["title"])]
            hits = sum(1 for kw in keywords if kw in low)
            if hits > best_hits:
                best_hits = hits
                best_member = member_by_id[owner_id]
        return best_member if best_hits >= 1 else None

    def _enroll_speaker(
        self,
        meeting: Meeting,
        speaker_name: str,
        member_id: str | None,
        intro_quote: str,
    ) -> None:
        reg = self._tools.register_speaker(
            speaker_name=speaker_name,
            intro_quote=intro_quote[:140],
            meeting_id=meeting.id,
        )
        meeting.speaker_profiles[speaker_name] = SpeakerProfile(
            speaker_name=speaker_name,
            member_id=member_id,
            intro_quote=intro_quote[:140],
            owned_task_ids=reg.get("owned_task_ids", []),
        )
