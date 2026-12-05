"""Unified Gemini API client (Gemini 4 Argon, Gemini Decision 1, Gemini 4 Live).

All AI calls go exclusively through the official google-genai SDK.
"""

from __future__ import annotations

import json
import logging
import re
import time
from typing import Any

from google import genai
from pydantic import BaseModel

from app.config import get_settings

logger = logging.getLogger(__name__)

# Gemini 4 Carbon spends hidden "thought" tokens (~250+) out of max_output_tokens.
# Add headroom so small caps (e.g. 180/260) do not return an empty answer.
THINKING_HEADROOM = 1024


def _extract_json_text(raw: str) -> str:
    """Strip markdown code fences if present and return clean JSON text."""
    text = (raw or "").strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.DOTALL)
    if fence:
        return fence.group(1).strip()
    return text


class GeminiService:
    """Wraps Gemini 4 Argon (Interactions API), Decision 1 (v1beta), and Gemini 4 Live."""

    def __init__(self) -> None:
        self._settings = get_settings()
        self._v1_client: genai.Client | None = None
        self._beta_client: genai.Client | None = None

    @property
    def is_configured(self) -> bool:
        return bool(self._settings.gemini_api_key.strip())

    def get_v1_client(self) -> genai.Client:
        if self._v1_client is None:
            if not self.is_configured:
                raise RuntimeError("GEMINI_API_KEY is not configured")
            self._v1_client = genai.Client(api_key=self._settings.gemini_api_key)
        return self._v1_client

    def get_beta_client(self) -> genai.Client:
        if self._beta_client is None:
            if not self.is_configured:
                raise RuntimeError("GEMINI_API_KEY is not configured")
            self._beta_client = genai.Client(
                api_key=self._settings.gemini_api_key,
                http_options={"api_version": "v1beta"},
            )
        return self._beta_client

    def get_live_client(self) -> genai.Client:
        """Return client configured for Gemini Live WebSocket sessions.

        google-genai >= 3 defaults Live to the `v1` endpoint, which 404s for these models;
        the Live API is served on `v1beta`, so pin it explicitly.
        """
        return self.get_beta_client()

    def embed_text(self, text: str) -> list[float]:
        """Generate a semantic embedding vector via gemini-embedding-001."""
        if not self.is_configured or not text.strip():
            return []
        try:
            client = self.get_v1_client()
            resp = client.models.embed_content(
                model=self._settings.embedding_model,
                contents=text.strip()[:4000],
            )
            embs = getattr(resp, "embeddings", None)
            if embs and len(embs) > 0:
                vals = getattr(embs[0], "values", None)
                if vals:
                    return [float(v) for v in vals]
        except Exception as exc:
            logger.warning("Embedding call failed (using lexical fallback): %s", exc)
        return []

    def call_argon_text(
        self,
        prompt: str,
        system_instruction: str | None = None,
        max_output_tokens: int = 1024,
        previous_interaction_id: str | None = None,
        thinking_level: str | None = None,
        fast: bool = False,
    ) -> tuple[str, str | None]:
        """Call Gemini 4 Argon via Interactions API with capped output tokens and max 2 retries."""
        client = self.get_v1_client()
        kwargs: dict[str, Any] = {
            "model": self._settings.fast_model if fast else self._settings.argon_model,
            "input": prompt,
            "generation_config": {"max_output_tokens": max_output_tokens + THINKING_HEADROOM},
        }
        if thinking_level:
            kwargs["generation_config"]["thinking_level"] = thinking_level
        if system_instruction:
            kwargs["system_instruction"] = system_instruction
        if previous_interaction_id:
            kwargs["previous_interaction_id"] = previous_interaction_id

        last_err: Exception | None = None
        for attempt in range(3):
            try:
                interaction = client.interactions.create(**kwargs)
                text = getattr(interaction, "output_text", None) or ""
                return text.strip(), getattr(interaction, "id", None)
            except Exception as exc:
                last_err = exc
                logger.warning("Argon call failed (attempt %d/3): %s", attempt + 1, exc)
                if fast and kwargs["model"] != self._settings.argon_model:
                    kwargs["model"] = self._settings.argon_model  # fast model unavailable -> use main model
                if thinking_level and "thinking" in str(exc).lower():
                    kwargs["generation_config"].pop("thinking_level", None)
                if attempt < 2:
                    time.sleep(0.8 * (attempt + 1))
        raise RuntimeError(f"Gemini 4 Argon failed after retries: {last_err}")

    def call_argon_json(
        self,
        prompt: str,
        schema_model: type[BaseModel],
        system_instruction: str | None = None,
        max_output_tokens: int = 1200,
        thinking_level: str | None = None,
        fast: bool = False,
    ) -> BaseModel:
        """Call Gemini 4 Argon and validate structured JSON output against a Pydantic model."""
        schema_json = json.dumps(schema_model.model_json_schema(), indent=2)
        strict_prompt = (
            f"{prompt}\n\n"
            "Return ONLY valid JSON matching this JSON Schema (no markdown fences, no extra text):\n"
            f"{schema_json}"
        )
        client = self.get_v1_client()
        kwargs: dict[str, Any] = {
            "model": self._settings.fast_model if fast else self._settings.argon_model,
            "input": strict_prompt,
            "response_format": schema_model.model_json_schema(),
            "generation_config": {"max_output_tokens": max_output_tokens + THINKING_HEADROOM},
        }
        if thinking_level:
            kwargs["generation_config"]["thinking_level"] = thinking_level
        if system_instruction:
            kwargs["system_instruction"] = system_instruction

        last_err: Exception | None = None
        for attempt in range(3):
            try:
                try:
                    interaction = client.interactions.create(**kwargs)
                except TypeError:
                    # Fallback if SDK version doesn't accept response_format on interactions.create
                    kwargs.pop("response_format", None)
                    interaction = client.interactions.create(**kwargs)
                raw = getattr(interaction, "output_text", None) or ""
                cleaned = _extract_json_text(raw)
                return schema_model.model_validate_json(cleaned)
            except Exception as exc:
                last_err = exc
                logger.warning("Argon JSON call failed (attempt %d/3): %s", attempt + 1, exc)
                if fast and kwargs["model"] != self._settings.argon_model:
                    kwargs["model"] = self._settings.argon_model  # fast model unavailable -> use main model
                if thinking_level and "thinking" in str(exc).lower():
                    kwargs["generation_config"].pop("thinking_level", None)
                if attempt < 2:
                    time.sleep(0.8 * (attempt + 1))
        raise RuntimeError(f"Gemini 4 Argon structured call failed: {last_err}")

    def call_decisions(
        self,
        input_content: Any,
        questions: dict[str, dict[str, Any]],
    ) -> tuple[dict[str, dict[str, Any]], bool]:
        """Call Gemini Decision 1 (v1beta). Returns (normalized_answers, used_fallback).

        Normalized answer shape per question key:
          - noul:   {"type": "noul", "p": float, "confidence": float}
          - choice: {"type": "choice", "choice": str|None, "probabilities": dict[str,float], "confidence": float}
          - score:  {"type": "score", "score": float, "normalized": float, "confidence": float}
        """
        if not self.is_configured:
            raise RuntimeError("GEMINI_API_KEY is not configured")

        try:
            client = self.get_beta_client()
            result = client.decisions.create(
                model=self._settings.decision_model,
                input=input_content,
                questions=questions,
            )
            answers_raw = getattr(result, "answers", None) or {}
            normalized: dict[str, dict[str, Any]] = {}
            for qkey, qspec in questions.items():
                ans = answers_raw.get(qkey) if isinstance(answers_raw, dict) else getattr(answers_raw, qkey, None)
                qtype = qspec.get("type", "noul")
                if ans is None:
                    normalized[qkey] = {"type": qtype, "p": 0.0, "confidence": 0.0}
                    continue

                conf = float(getattr(ans, "confidence", 0.0) or 0.0)
                if qtype == "noul":
                    p_val = float(getattr(ans, "noul", getattr(ans, "probability", 0.0)) or 0.0)
                    normalized[qkey] = {"type": "noul", "p": max(0.0, min(1.0, p_val)), "confidence": conf}
                elif qtype == "choice":
                    probs = getattr(ans, "choice", getattr(ans, "probabilities", {})) or {}
                    if not isinstance(probs, dict):
                        probs = {}
                    probs_f = {str(k): float(v) for k, v in probs.items()}
                    best_choice = max(probs_f, key=probs_f.get) if probs_f else None
                    normalized[qkey] = {
                        "type": "choice",
                        "choice": best_choice,
                        "probabilities": probs_f,
                        "confidence": conf,
                    }
                elif qtype == "score":
                    raw_score = getattr(ans, "score", 0.0)
                    if isinstance(raw_score, dict):
                        # Weighted expectation if distribution returned
                        num = sum(float(k) * float(v) for k, v in raw_score.items() if str(k).replace(".", "", 1).isdigit())
                        den = sum(float(v) for v in raw_score.values()) or 1.0
                        score_val = num / den
                    else:
                        score_val = float(raw_score or 0.0)
                    max_scale = max(1, len(qspec.get("criteria", [])) - 1) if qspec.get("criteria") else 4
                    norm = max(0.0, min(1.0, score_val / max_scale if score_val > 1.0 else score_val))
                    normalized[qkey] = {
                        "type": "score",
                        "score": score_val,
                        "normalized": norm,
                        "confidence": conf,
                    }
            return normalized, False
        except Exception as exc:
            logger.warning("Decision 1 call failed, falling back to Gemini 4 Argon: %s", exc)
            return self._decision_fallback_argon(input_content, questions), True

    def _decision_fallback_argon(
        self,
        input_content: Any,
        questions: dict[str, dict[str, Any]],
    ) -> dict[str, dict[str, Any]]:
        """Spec Section 6 fallback: implement the same Decision 1 interface with Argon + JSON."""
        prompt = (
            "Evaluate each independent question below against the provided input and return calibrated "
            "probabilities between 0.0 and 1.0.\n\n"
            f"INPUT:\n{input_content}\n\n"
            f"QUESTIONS:\n{json.dumps(questions, indent=2)}\n\n"
            "Return ONLY a JSON object mapping each question key to:\n"
            '- for type "noul": {"type": "noul", "p": <0.0-1.0>, "confidence": <0.0-1.0>}\n'
            '- for type "choice": {"type": "choice", "choice": "<best_key>", "probabilities": {<key>: <0.0-1.0>}, "confidence": <0.0-1.0>}\n'
            '- for type "score": {"type": "score", "score": <0.0-1.0>, "normalized": <0.0-1.0>, "confidence": <0.0-1.0>}\n'
        )
        raw, _ = self.call_argon_text(prompt, max_output_tokens=1024)
        parsed = json.loads(_extract_json_text(raw))
        return parsed if isinstance(parsed, dict) else {}


_gemini_singleton: GeminiService | None = None


def get_gemini_service() -> GeminiService:
    global _gemini_singleton
    if _gemini_singleton is None:
        _gemini_singleton = GeminiService()
    return _gemini_singleton
