"""Deterministic Silent-by-Default Interjection Gate for F2 Scrum Master (Section 9)."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass

_WAKE_RE = re.compile(r"\b(scrum\s*master|hey\s+scrum|scrummy)\b", re.IGNORECASE)


@dataclass
class GateDecision:
    allow_speech: bool
    reason: str
    cooldown_remaining_s: int = 0


class InterjectionGate:
    """Enforces Section 9 interjection policy:
    - Silent by default.
    - Speaks if:
      (a) Addressed by name ("scrum master"), OR
      (b) Flag has severity CRITICAL/HIGH and p >= 0.90 (max once per 5 minutes), OR
      (c) Explicitly triggered (Ask Scrum Master / Lead Next / End & Recap).
    """

    COOLDOWN_SECONDS = 300  # 5 minutes

    def __init__(self) -> None:
        self._last_proactive_ts: float = 0.0
        self._active_window_until: float = 0.0
        self._last_reason: str = "silent_default"

    @property
    def is_open(self) -> bool:
        return time.monotonic() < self._active_window_until

    def open_for_reply(self, reason: str, duration_s: float = 18.0) -> GateDecision:
        """Open audio output window (capped ~18s to enforce <=15s spoken replies)."""
        self._active_window_until = time.monotonic() + duration_s
        self._last_reason = reason
        return GateDecision(allow_speech=True, reason=reason, cooldown_remaining_s=self.cooldown_remaining())

    def close(self) -> None:
        self._active_window_until = 0.0
        self._last_reason = "silent_default"

    def cooldown_remaining(self) -> int:
        if self._last_proactive_ts <= 0:
            return 0
        elapsed = time.monotonic() - self._last_proactive_ts
        return max(0, int(self.COOLDOWN_SECONDS - elapsed))

    def evaluate_utterance(self, text: str) -> GateDecision:
        if _WAKE_RE.search(text or ""):
            return self.open_for_reply("addressed_by_name")
        return GateDecision(
            allow_speech=False,
            reason="silent_default",
            cooldown_remaining_s=self.cooldown_remaining(),
        )

    def evaluate_critical_flag(self, severity: str, p: float) -> GateDecision:
        if severity.upper() not in ("CRITICAL", "HIGH") or p < 0.90:
            return GateDecision(
                allow_speech=False,
                reason="below_interjection_threshold",
                cooldown_remaining_s=self.cooldown_remaining(),
            )
        rem = self.cooldown_remaining()
        if rem > 0:
            return GateDecision(
                allow_speech=False,
                reason="proactive_cooldown_active",
                cooldown_remaining_s=rem,
            )
        self._last_proactive_ts = time.monotonic()
        return self.open_for_reply(f"critical_flag_{severity.lower()}")
