"""Feature 1 — Teammate Background Profiling & Even To-Do Task Assignment.

Fixed 2-person team (Joely & Hongyi):
1. Each teammate can upload a resume/profile (.pdf, .txt, .md) and/or write
   about their background, what they've learned, and what they do.
   Uploaded resume text is stored separately (`resumeText`) so the user's
   free-text bio box stays clean, while both are combined for AI analysis.
2. Decision 1 (live `gemini-decision-1` when GEMINI_API_KEY is set, or a
   calibrated local engine otherwise) analyzes both profiles to extract
   skills, strengths, and best-fit focus areas.
3. Even assignment distributes ONLY `To do` tasks (leaving `In progress` and
   `Review` untouched) while factoring in each teammate's existing active load
   so total story points stay as evenly balanced as possible.
"""

from __future__ import annotations

import io
import logging
import math
import re
from typing import Any

from pydantic import BaseModel, Field

from app.config import get_settings
from app.gemini_client import get_gemini_service

logger = logging.getLogger(__name__)

# Broad real-world resume & Scrummy domain taxonomy
SKILL_KEYWORDS: dict[str, list[str]] = {
    "Frontend & UI": [
        "frontend", "front", "react", "nextjs", "next", "vue", "angular", "svelte",
        "css", "html", "ui", "ux", "spa", "tailwind", "javascript", "typescript",
        "design", "figma", "wireframe", "responsive", "bootstrap", "web", "dashboard",
    ],
    "AI & Decision Models": [
        "decision", "scoring", "ranking", "matching", "ml", "ai", "gemini", "llm",
        "prompt", "evaluation", "rubric", "pytorch", "tensorflow", "sklearn",
        "scikit", "nlp", "machine", "learning", "data", "analytics", "model",
        "classification", "optimization", "algorithm", "openai", "langchain",
    ],
    "Checker, QA & Security": [
        "checker", "qa", "test", "testing", "pytest", "jest", "cypress", "selenium",
        "review", "audit", "rule", "validation", "pydantic", "schema", "dod", "e2e",
        "security", "hash", "sha256", "verification", "quality", "unit", "integration",
    ],
    "Realtime & Live Audio": [
        "live", "audio", "speech", "voice", "websocket", "websockets", "ws",
        "webrtc", "realtime", "stream", "streaming", "meeting", "async", "asyncio",
        "socket", "transcription", "stt", "tts", "event", "signal",
    ],
    "Backend APIs & MCP": [
        "mcp", "fastmcp", "tool", "agent", "agents", "protocol", "bearer", "auth",
        "oauth", "jwt", "api", "apis", "rest", "graphql", "fastapi", "flask",
        "django", "express", "node", "nodejs", "endpoint", "backend", "server",
        "microservice", "microservices", "python", "go", "golang", "java",
    ],
    "Data & Shared Memory": [
        "memory", "firestore", "firebase", "database", "db", "sql", "postgres",
        "postgresql", "mysql", "mongodb", "redis", "sqlite", "ledger", "snapshot",
        "store", "storage", "state", "concurrency", "caching", "nosql",
    ],
    "Cloud & Deployment": [
        "cloud", "gcp", "aws", "azure", "docker", "kubernetes", "k8s", "deploy",
        "deployment", "devops", "infra", "infrastructure", "ci", "cd", "github",
        "actions", "uvicorn", "container", "linux", "terraform", "vercel", "run",
    ],
}

# Explicit mapping from each Scrummy task prefix to the domains that matter most
TASK_DOMAIN_WEIGHTS: dict[str, dict[str, float]] = {
    "F0": {"Cloud & Deployment": 1.0, "Backend APIs & MCP": 0.6, "Frontend & UI": 0.5, "Checker, QA & Security": 0.5},
    "F1": {"AI & Decision Models": 1.0, "Frontend & UI": 0.85, "Backend APIs & MCP": 0.5, "Data & Shared Memory": 0.4},
    "F2": {"Realtime & Live Audio": 1.0, "AI & Decision Models": 0.75, "Backend APIs & MCP": 0.6, "Data & Shared Memory": 0.5},
    "F3": {"Backend APIs & MCP": 1.0, "Data & Shared Memory": 0.7, "Cloud & Deployment": 0.5, "Checker, QA & Security": 0.4},
    "F4": {"Data & Shared Memory": 1.0, "Backend APIs & MCP": 0.8, "AI & Decision Models": 0.4},
    "F5": {"Checker, QA & Security": 1.0, "AI & Decision Models": 0.85, "Frontend & UI": 0.5, "Backend APIs & MCP": 0.5},
}


class ProfileUpdateRequest(BaseModel):
    bio: str = Field(default="", max_length=6000)
    maxPoints: int | None = Field(default=None, ge=5, le=60)


class ProfileUnderstanding(BaseModel):
    extractedSkills: list[str]
    focusAreas: list[str]
    summary: str
    strengths: list[str]


def _has_live_gemini_key() -> bool:
    key = get_settings().gemini_api_key.strip()
    return bool(key) and key != "your_gemini_api_key_here"


def active_engine_name() -> str:
    if _has_live_gemini_key():
        return get_settings().decision_model
    return "local-decision-1"


def _tokenize(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", text.lower()))


def extract_text_from_upload(filename: str, raw_bytes: bytes) -> str:
    """Extract clean readable text from .pdf (via pypdf), .txt, or .md uploads."""
    lower = filename.lower()
    if lower.endswith((".txt", ".md")):
        text = raw_bytes.decode("utf-8", errors="replace").strip()
        if not text:
            raise ValueError("The uploaded file appears to be empty.")
        return text[:12000]

    if lower.endswith(".pdf"):
        try:
            import pypdf  # type: ignore
        except ImportError as exc:
            raise ValueError("PDF parser (pypdf) is not installed on the server.") from exc

        try:
            reader = pypdf.PdfReader(io.BytesIO(raw_bytes))
            pages = [(page.extract_text() or "").strip() for page in reader.pages]
            cleaned = "\n".join(p for p in pages if p)
            cleaned = re.sub(r"[ \t]+", " ", cleaned)
            cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
        except Exception as exc:
            raise ValueError(f"Could not read PDF file: {exc}") from exc

        if len(cleaned) < 20:
            raise ValueError(
                "No selectable text was found in this PDF (it may be a scanned image). "
                "Try exporting as a text-based PDF, .txt, or .md, or type your background in the box."
            )
        return cleaned[:12000]

    raise ValueError("Unsupported file type. Please upload a .pdf, .txt, or .md file.")


def combined_profile_text(person: dict[str, Any]) -> str:
    parts = [person.get("bio", "").strip(), person.get("resumeText", "").strip()]
    return "\n\n".join(p for p in parts if p)


def _domain_strengths(text: str) -> dict[str, float]:
    """Return normalized 0.0–1.0 strength per domain from a person's combined text."""
    tokens = _tokenize(text)
    strengths: dict[str, float] = {}
    for domain, kws in SKILL_KEYWORDS.items():
        hits = sum(1 for k in kws if k in tokens)
        if hits > 0:
            # 1 hit -> 0.50, 2 hits -> 0.70, 3 hits -> 0.84, 5+ hits -> 1.0
            strengths[domain] = round(min(1.0, 0.36 + 0.17 * hits), 2)
        else:
            strengths[domain] = 0.0
    return strengths


def _understand_profile_gemini(name: str, combined: str) -> ProfileUnderstanding | None:
    if not _has_live_gemini_key():
        return None
    try:
        svc = get_gemini_service()
        prompt = (
            "Analyze this teammate's background/resume for the ScrumMaster Agent (Scrummy) project "
            "(FastAPI, Python, Gemini API, MCP, Live Audio WebSockets, Frontend SPA, Cloud Run).\n"
            f"Teammate: {name}\nBackground & Resume:\n{combined[:5000]}\n\n"
            "Extract 3-6 concise skills, 2-3 focusAreas, 2-3 strengths, and a clear 1-2 sentence summary."
        )
        result = svc.call_argon_json(
            prompt=prompt,
            schema_model=ProfileUnderstanding,
            system_instruction="You are an expert technical recruiter and Scrum Master analyzing teammate resumes.",
            max_output_tokens=600,
        )
        if isinstance(result, ProfileUnderstanding):
            return result
    except Exception as exc:
        logger.warning("Gemini profile analysis failed for %s (using local fallback): %s", name, exc)
    return None


def _understand_profile_local(name: str, combined: str) -> ProfileUnderstanding:
    if not combined.strip():
        return ProfileUnderstanding(
            extractedSkills=[],
            focusAreas=[],
            summary=f"Upload {name}'s resume (.pdf / .txt / .md) or write about their background above to analyze.",
            strengths=[],
        )

    d_scores = _domain_strengths(combined)
    ranked = sorted(
        [(d, sc) for d, sc in d_scores.items() if sc > 0],
        key=lambda kv: kv[1],
        reverse=True,
    )

    extracted = [d for d, _ in ranked[:5]]
    if not extracted:
        extracted = ["Full-stack", "Product Delivery"]

    focus_map = {
        "Frontend & UI": "F1 Matching & UI",
        "AI & Decision Models": "F1 Decision 1 & F5 Checker",
        "Checker, QA & Security": "F5 Checker & DoD Gate",
        "Realtime & Live Audio": "F2 Live Meeting Agent",
        "Backend APIs & MCP": "F3 MCP Server",
        "Data & Shared Memory": "F4 Shared Memory",
        "Cloud & Deployment": "F0 Cloud Run & Deploy",
    }
    focus_areas: list[str] = []
    for d in extracted[:3]:
        track = focus_map.get(d)
        if track and track not in focus_areas:
            focus_areas.append(track)
    if not focus_areas:
        focus_areas = ["General Scrummy Delivery"]

    strengths = [
        f"Strongest background in {', '.join(extracted[:2])}",
        f"Best-suited tracks: {', '.join(focus_areas[:2])}",
    ]
    if len(ranked) >= 3:
        strengths.append("Cross-module versatility to balance sprint overflow")

    summary = (
        f"{name}'s background shows strongest depth in {', '.join(extracted[:3])}, "
        f"making them best suited for {', '.join(focus_areas[:2])}."
    )
    return ProfileUnderstanding(
        extractedSkills=extracted,
        focusAreas=focus_areas[:3],
        summary=summary,
        strengths=strengths,
    )


class FitScorePair(BaseModel):
    personInitials: str
    taskId: str
    score: float = Field(ge=0.0, le=1.0)
    rationale: str
    matchedSkills: list[str]


class FitMatrixGeminiOutput(BaseModel):
    pairs: list[FitScorePair]


def analyze_teammate_profile(person: dict[str, Any]) -> dict[str, Any]:
    """Analyze a teammate's bio + uploaded resume and update skills + AI understanding."""
    combined = combined_profile_text(person)
    if not combined:
        person["skills"] = []
        person["focusAreas"] = []
        person["aiSummary"] = ""
        person["strengths"] = []
        person["analyzed"] = False
        person["profileEngine"] = None
        return person

    out = _understand_profile_gemini(person["name"], combined)
    engine = active_engine_name() if out is not None else "local-decision-1"
    if out is None:
        out = _understand_profile_local(person["name"], combined)

    person["skills"] = out.extractedSkills
    person["focusAreas"] = out.focusAreas
    person["aiSummary"] = out.summary
    person["strengths"] = out.strengths
    person["analyzed"] = True
    person["profileEngine"] = engine
    return person


def _score_pair(person: dict[str, Any], task: dict[str, Any]) -> tuple[float, str, list[str]]:
    combined = combined_profile_text(person)
    d_scores = _domain_strengths(combined)
    p_tokens = _tokenize(combined)
    task_text = " ".join([task["id"], task["title"], task.get("notes", "")])
    t_tokens = _tokenize(task_text)

    prefix = task["id"].split(".")[0]
    weights = TASK_DOMAIN_WEIGHTS.get(prefix)
    if not weights:
        # Derive weights dynamically from task keywords
        weights = {}
        for domain, kws in SKILL_KEYWORDS.items():
            if any(k in t_tokens for k in kws):
                weights[domain] = 1.0
        if not weights:
            weights = {"Backend APIs & MCP": 0.7, "Frontend & UI": 0.7}

    total_w = sum(weights.values()) or 1.0
    weighted_sum = 0.0
    matched_domains: list[str] = []
    for domain, w in weights.items():
        s = d_scores.get(domain, 0.0)
        weighted_sum += w * s
        if s >= 0.5:
            matched_domains.append(domain)

    domain_fit = weighted_sum / total_w

    stop = {"the", "and", "for", "with", "from", "that", "this", "into", "via", "all", "are", "can", "feature"}
    direct = [w for w in (p_tokens & t_tokens) if len(w) > 2 and w not in stop]
    direct_bonus = min(0.14, len(direct) * 0.025)

    score = round(max(0.30, min(0.96, 0.28 + 0.58 * domain_fit + direct_bonus)), 2)

    if matched_domains:
        rationale = (
            f"{person['name']}'s profile matches {', '.join(matched_domains[:3])} "
            f"needed for {task['id']} ({task['title']})."
        )
    else:
        rationale = f"{person['name']} has lighter direct overlap for {task['id']} (generalist / balance pickup)."

    return score, rationale, matched_domains[:4]


def _score_matrix_gemini(
    people: list[dict[str, Any]], todo_tasks: list[dict[str, Any]]
) -> tuple[dict[tuple[str, str], tuple[float, str, list[str]]] | None, str]:
    """Score every (person, task) pair using Gemini Decision 1 (with Argon structured fallback)."""
    if not _has_live_gemini_key() or not todo_tasks:
        return None, "local-decision-1"

    svc = get_gemini_service()
    settings = get_settings()

    # 1) Try native Gemini Decision 1 (v1beta client.decisions.create) per person
    try:
        scored: dict[tuple[str, str], tuple[float, str, list[str]]] = {}
        used_fallback_any = False
        for p in people:
            profile = combined_profile_text(p)[:3000] or f"{p['name']} ({', '.join(p.get('skills', []))})"
            questions: dict[str, dict[str, Any]] = {}
            for t in todo_tasks:
                questions[t["id"]] = {
                    "type": "score",
                    "question": (
                        f"How strong is {p['name']}'s technical fit for task {t['id']}: "
                        f"{t['title']} — {t.get('notes', '')}?"
                    ),
                    "criteria": [
                        "0: No relevant background",
                        "1: Minimal tangential overlap",
                        "2: Moderate transferable skills",
                        "3: Strong direct domain experience",
                        "4: Ideal specialist match",
                    ],
                }
            answers, used_fb = svc.call_decisions(input_content=profile, questions=questions)
            used_fallback_any = used_fallback_any or used_fb
            for t in todo_tasks:
                ans = answers.get(t["id"]) or {}
                norm = float(ans.get("normalized", 0.5))
                sc = round(max(0.15, min(0.99, norm)), 2)
                _, local_rat, local_skills = _score_pair(p, t)
                rationale = (
                    f"{p['name']} scored {sc:.2f} via "
                    f"{settings.argon_model if used_fb else settings.decision_model} for {t['id']} ({t['title']})."
                )
                scored[(p["initials"].upper(), t["id"])] = (
                    sc,
                    rationale if not local_skills else f"{rationale} Matched: {', '.join(local_skills[:3])}.",
                    local_skills or p.get("skills", [])[:3],
                )
        if scored:
            engine = settings.argon_model if used_fallback_any else settings.decision_model
            return scored, engine
    except Exception as exc:
        logger.warning("Gemini Decision 1 matrix scoring failed, trying Argon JSON: %s", exc)

    # 2) Fallback: single Gemini 4 Argon structured JSON call
    try:
        team_block = "\n\n".join(
            f"- {p['name']} ({p['initials']}): {combined_profile_text(p)[:2500] or 'No background provided yet.'}"
            for p in people
        )
        tasks_block = "\n".join(
            f"- {t['id']} ({t.get('points', 3)} pts): {t['title']} — {t.get('notes', '')}"
            for t in todo_tasks
        )
        prompt = (
            "Score how well each teammate fits each To do task.\n\n"
            f"Teammates:\n{team_block}\n\n"
            f"To do tasks:\n{tasks_block}\n\n"
            "Return a calibrated fit score (0.00-1.00), concise 1-sentence rationale, and 1-3 matchedSkills "
            "for every (personInitials, taskId) pair."
        )
        parsed = svc.call_argon_json(
            prompt=prompt,
            schema_model=FitMatrixGeminiOutput,
            max_output_tokens=1100,
        )
        if isinstance(parsed, FitMatrixGeminiOutput) and parsed.pairs:
            return (
                {
                    (item.personInitials.upper(), item.taskId): (
                        round(item.score, 2),
                        item.rationale,
                        item.matchedSkills[:4],
                    )
                    for item in parsed.pairs
                },
                settings.argon_model,
            )
    except Exception as exc:
        logger.warning("Gemini Argon matrix scoring failed (using local fallback): %s", exc)
    return None, "local-decision-1"


def compute_todo_fit_matrix(people: list[dict[str, Any]], tasks: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute live Decision 1 fit scores for all `To do` tasks × teammates."""
    todo_tasks = [t for t in tasks if t["column"] == "todo"]
    any_profile = any(bool(combined_profile_text(p)) for p in people)
    if not any_profile:
        return {
            "ready": False,
            "taskIds": [t["id"] for t in todo_tasks],
            "tasks": [f"{t['id']} ({t.get('points', 3)}p)" for t in todo_tasks],
            "taskTitles": [t["title"] for t in todo_tasks],
            "scores": [],
            "rationales": [],
            "matchedSkills": [],
            "bestIndices": [],
            "engine": active_engine_name(),
        }

    gemini_map, used_engine = _score_matrix_gemini(people, todo_tasks)

    scores: list[list[float]] = []
    rationales: list[list[str]] = []
    matched: list[list[list[str]]] = []

    for person in people:
        p_scores: list[float] = []
        p_rats: list[str] = []
        p_matched: list[list[str]] = []
        for task in todo_tasks:
            key = (person["initials"].upper(), task["id"])
            if gemini_map and key in gemini_map:
                sc, rat, m_skills = gemini_map[key]
            else:
                sc, rat, m_skills = _score_pair(person, task)
            p_scores.append(sc)
            p_rats.append(rat)
            p_matched.append(m_skills)
        scores.append(p_scores)
        rationales.append(p_rats)
        matched.append(p_matched)

    assigned_indices: list[int] = []
    for j, task in enumerate(todo_tasks):
        idx = next((i for i, p in enumerate(people) if p["initials"] == task.get("assignee")), -1)  # -1 = unassigned
        assigned_indices.append(idx)

    return {
        "ready": True,
        "taskIds": [t["id"] for t in todo_tasks],
        "tasks": [f"{t['id']} ({t.get('points', 3)}p)" for t in todo_tasks],
        "taskTitles": [t["title"] for t in todo_tasks],
        "scores": scores,
        "rationales": rationales,
        "matchedSkills": matched,
        "bestIndices": assigned_indices,
        "engine": used_engine,
    }


def recalculate_workloads_and_fairness(
    people: list[dict[str, Any]], tasks: list[dict[str, Any]]
) -> float:
    """Recompute locked (In progress + Review) pts, To-do pts, capacity %, and fairness."""
    locked_pts: dict[str, int] = {p["initials"]: 0 for p in people}
    todo_pts: dict[str, int] = {p["initials"]: 0 for p in people}

    for task in tasks:
        init = task.get("assignee")
        if init not in locked_pts:
            continue
        pts = int(task.get("points", 3))
        if task["column"] in ("in_progress", "review"):
            locked_pts[init] += pts
        elif task["column"] == "todo":
            todo_pts[init] += pts

    ratios: list[float] = []
    for p in people:
        init = p["initials"]
        max_pts = int(p.get("maxPoints", 26)) or 26
        l_pts = locked_pts.get(init, 0)
        t_pts = todo_pts.get(init, 0)
        total = l_pts + t_pts
        p["lockedPoints"] = l_pts
        p["todoPoints"] = t_pts
        p["assignedPoints"] = total
        p["capacity"] = min(130, round((total / max_pts) * 100))
        ratios.append(total / max_pts)

    if len(ratios) <= 1:
        return 1.0

    mean = sum(ratios) / len(ratios)
    variance = sum((r - mean) ** 2 for r in ratios) / len(ratios)
    std_dev = math.sqrt(variance)
    fairness = max(0.0, min(1.0, 1.0 - 1.5 * std_dev))
    return round(fairness, 2)


def solve_even_todo_assignment(
    people: list[dict[str, Any]],
    tasks: list[dict[str, Any]],
    fit_matrix: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Assign ONLY `To do` tasks to the most suitable teammate while keeping total
    sprint workload (locked In progress + Review + new To do) as even as possible."""
    if not people:
        return {
            "assignments": [],
            "fairnessBefore": 1.0,
            "fairnessAfter": 1.0,
            "avgFit": 0.0,
            "engine": active_engine_name(),
        }

    fairness_before = recalculate_workloads_and_fairness(people, tasks)
    todo_tasks = [t for t in tasks if t["column"] == "todo"]

    # Reuse existing fit_matrix if ready & matching; otherwise compute fresh (uses Gemini when configured)
    fm = fit_matrix if (fit_matrix and fit_matrix.get("ready")) else compute_todo_fit_matrix(people, tasks)
    used_engine = fm.get("engine") or active_engine_name()
    score_lookup: dict[tuple[str, str], tuple[float, str]] = {}
    if fm.get("ready"):
        fm_task_ids = fm.get("taskIds", [])
        fm_scores = fm.get("scores", [])
        fm_rats = fm.get("rationales", [])
        for i, p in enumerate(people):
            if i >= len(fm_scores):
                continue
            for j, tid in enumerate(fm_task_ids):
                if j < len(fm_scores[i]):
                    rat = fm_rats[i][j] if (i < len(fm_rats) and j < len(fm_rats[i])) else ""
                    score_lookup[(p["initials"].upper(), tid)] = (float(fm_scores[i][j]), rat)

    load_pts: dict[str, int] = {p["initials"]: int(p.get("lockedPoints", 0)) for p in people}
    ordered = sorted(todo_tasks, key=lambda t: int(t.get("points", 3)), reverse=True)

    assignments: list[dict[str, Any]] = []
    fit_sum = 0.0

    for task in ordered:
        pts = int(task.get("points", 3))
        best_person = None
        best_util = -1e9
        best_fit = 0.0
        best_rat = ""

        for p in people:
            key = (p["initials"].upper(), task["id"])
            if key in score_lookup:
                fit_sc, rat = score_lookup[key]
            else:
                fit_sc, rat, _ = _score_pair(p, task)
            max_pts = int(p.get("maxPoints", 26)) or 26
            proj_ratio = (load_pts[p["initials"]] + pts) / max_pts
            overload_penalty = max(0.0, proj_ratio - 0.92) * 1.1
            util = 0.55 * fit_sc - 0.45 * proj_ratio - overload_penalty
            if util > best_util:
                best_util = util
                best_person = p
                best_fit = fit_sc
                best_rat = rat

        assert best_person is not None
        prev = task.get("assignee", "")
        task["assignee"] = best_person["initials"]
        task["actor"] = "human"
        load_pts[best_person["initials"]] += pts
        fit_sum += best_fit
        assignments.append(
            {
                "taskId": task["id"],
                "taskTitle": task["title"],
                "points": pts,
                "previousAssignee": prev,
                "newAssignee": best_person["initials"],
                "newAssigneeName": best_person["name"],
                "fitScore": best_fit,
                "rationale": best_rat,
            }
        )

    fairness_after = recalculate_workloads_and_fairness(people, tasks)
    avg_fit = round(fit_sum / len(ordered), 2) if ordered else 0.0
    return {
        "assignments": assignments,
        "fairnessBefore": fairness_before,
        "fairnessAfter": fairness_after,
        "avgFit": avg_fit,
        "engine": used_engine,
    }
