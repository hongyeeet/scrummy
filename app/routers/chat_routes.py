"""Routes for Scrummy Start Page & Project Sidebar Chat, Document Upload, and Task Splitting."""

from __future__ import annotations

import base64
import logging
import re
from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.gemini_client import get_gemini_service
from app.memory import SharedMemory
from app.models import new_id, utc_now_iso
from app.state import (
    DEFAULT_COL_PROGRESS,
    MEMBER_COLORS,
    STATE,
    append_memory,
    make_initials,
    next_task_id,
    now_hhmm,
    rebuild_fit_matrix,
    recompute_blocks,
    sync_state_to_store,
)
from app.store import get_store

logger = logging.getLogger(__name__)
router = APIRouter(tags=["chat"])


# ---------------------------------------------------------------------------
# Request / Structured Output Schemas
# ---------------------------------------------------------------------------


class DocumentUploadRequest(BaseModel):
    filename: str = Field(min_length=1, max_length=180)
    content: str = Field(default="")
    is_base64: bool = False
    content_type: str = "text/plain"


class ChatMessageRequest(BaseModel):
    message: str = Field(min_length=1, max_length=6000)
    mode: Literal["start", "sidebar"] = "sidebar"
    doc_ids: list[str] = Field(default_factory=list)


class PlannedMember(BaseModel):
    name: str
    skills: list[str] = Field(default_factory=list)
    capacity: int = Field(default=60, ge=10, le=100)


class PlannedTask(BaseModel):
    title: str
    points: int = Field(default=3, ge=1, le=13)
    column: Literal["todo", "in_progress", "review", "done"] = "todo"
    assignee_name: str | None = None
    depends_on_titles: list[str] = Field(default_factory=list)
    notes: str = ""


class TaskSplitAction(BaseModel):
    parent_task_id: str
    subtasks: list[PlannedTask] = Field(default_factory=list)


class TaskUpdateAction(BaseModel):
    task_id: str
    column: Literal["todo", "in_progress", "review", "done"] | None = None
    assignee_name: str | None = None
    blocked: bool | None = None
    progress: int | None = Field(default=None, ge=0, le=100)
    notes: str | None = None


class ScrummyChatPlan(BaseModel):
    reply: str
    project_name: str | None = None
    project_goal: str | None = None
    deadline: str | None = None
    members: list[PlannedMember] = Field(default_factory=list)
    tasks_to_create: list[PlannedTask] = Field(default_factory=list)
    tasks_to_split: list[TaskSplitAction] = Field(default_factory=list)
    tasks_to_update: list[TaskUpdateAction] = Field(default_factory=list)
    memory_notes: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Helpers: Document text extraction & offline deterministic planner fallback
# ---------------------------------------------------------------------------


def _extract_document_text(filename: str, raw_content: str, is_base64: bool) -> str:
    """Decode text or extract readable text from uploaded documents (txt/md/csv/json/pdf)."""
    if not is_base64:
        return raw_content.strip()

    try:
        raw_bytes = base64.b64decode(raw_content)
    except Exception:
        return raw_content.strip()

    lower = filename.lower()
    if lower.endswith(".pdf"):
        try:
            import io
            from pypdf import PdfReader  # type: ignore[import-not-found]

            reader = PdfReader(io.BytesIO(raw_bytes))
            pages = [(p.extract_text() or "").strip() for p in reader.pages]
            extracted = "\n".join(p for p in pages if p).strip()
            if extracted:
                return extracted
        except Exception:
            pass
        # Lightweight fallback for plain PDF text literals
        chunks = re.findall(rb"\(([^()]{3,200})\)", raw_bytes)
        decoded = " ".join(c.decode("latin-1", errors="ignore") for c in chunks)
        cleaned = re.sub(r"\s+", " ", decoded).strip()
        return cleaned or f"[Uploaded PDF document: {filename} ({len(raw_bytes)} bytes)]"

    try:
        return raw_bytes.decode("utf-8", errors="replace").strip()
    except Exception:
        return raw_bytes.decode("latin-1", errors="replace").strip()


def _summarize_doc(filename: str, text: str) -> str:
    lines = [ln.strip(" #-*•\t") for ln in text.splitlines() if ln.strip()]
    preview = " · ".join(lines[:3])
    if len(preview) > 220:
        preview = preview[:217] + "..."
    return preview or f"Uploaded team document {filename}"


def _resolve_assignee_initials(assignee_name: str | None) -> str:
    people = STATE.get("people") or []
    if not people:
        return "TM"
    if not assignee_name:
        # Pick member with lowest current task count for even workload
        counts = {p["initials"]: 0 for p in people}
        for t in STATE.get("tasks", []):
            if t.get("assignee") in counts and t.get("column") != "done":
                counts[t["assignee"]] += 1
        return min(counts, key=lambda k: counts[k])
    needle = assignee_name.strip().lower()
    for p in people:
        if p["initials"].lower() == needle or p["name"].lower() == needle or needle in p["name"].lower():
            return p["initials"]
    return people[0]["initials"]


def _offline_plan(message: str, mode: str, docs: list[dict[str, Any]]) -> ScrummyChatPlan:
    """Deterministic fallback planner when GEMINI_API_KEY is unset or unavailable."""
    combined = message + "\n" + "\n".join(d.get("content", "")[:1500] for d in docs)
    lower = message.lower()

    # Check if user asked to split an existing task
    split_match = re.search(r"split\s+([a-zA-Z]+[\-\.]\d+)", message, re.IGNORECASE)
    if split_match and mode == "sidebar":
        target_id = split_match.group(1).upper()
        parent = next((t for t in STATE["tasks"] if t["id"].upper() == target_id), None)
        if parent:
            subtasks = [
                PlannedTask(
                    title=f"{parent['title']} — Design & schema",
                    points=max(1, parent.get("points", 3) // 2),
                    column="todo",
                    assignee_name=parent.get("assignee"),
                    notes=f"Split from {parent['id']}: define interfaces, contracts, and acceptance criteria.",
                ),
                PlannedTask(
                    title=f"{parent['title']} — Core implementation",
                    points=max(2, (parent.get("points", 3) + 1) // 2),
                    column="todo",
                    assignee_name=parent.get("assignee"),
                    depends_on_titles=[f"{parent['title']} — Design & schema"],
                    notes=f"Split from {parent['id']}: build core feature logic and wire into shared memory.",
                ),
                PlannedTask(
                    title=f"{parent['title']} — Verification & standup handoff",
                    points=2,
                    column="todo",
                    depends_on_titles=[f"{parent['title']} — Core implementation"],
                    notes=f"Split from {parent['id']}: test end-to-end and confirm readiness in daily standup.",
                ),
            ]
            return ScrummyChatPlan(
                reply=f"I split **{parent['id']} ({parent['title']})** into 3 actionable subtasks with dependencies and logged the breakdown to Shared Memory.",
                tasks_to_split=[TaskSplitAction(parent_task_id=parent["id"], subtasks=subtasks)],
                memory_notes=[f"Split {parent['id']} ({parent['title']}) into 3 subtasks for parallel execution."],
            )

    # Extract any named team members mentioned like "Team: Alice (frontend), Bob (backend)"
    extracted_members: list[PlannedMember] = []
    team_line = re.search(r"(?:team|members?|roster)\s*[:\-]\s*(.+)", combined, re.IGNORECASE)
    if team_line:
        raw_people = re.split(r"[,;\n]+", team_line.group(1))
        for item in raw_people[:6]:
            m = re.match(r"\s*([A-Z][a-zA-Z]+(?:\s+[A-Z][a-zA-Z]+)?)\s*(?:\(([^)]+)\))?", item.strip())
            if m:
                name = m.group(1).strip()
                skills = [s.strip() for s in (m.group(2) or "General").split("/") if s.strip()]
                extracted_members.append(PlannedMember(name=name, skills=skills, capacity=65))

    if mode == "start":
        # Derive a crisp project name
        first_line = message.strip().splitlines()[0].strip()
        proj_name = re.sub(r"^(?:build|create|make|we are building|project\s*:?)\s+", "", first_line, flags=re.IGNORECASE).strip(" .")
        proj_name = proj_name[:42] if proj_name else "New Scrummy Project"

        deadline_match = re.search(r"(?:deadline|due|by)\s*[:\-]?\s*([A-Za-z0-9 ,:/\-]{3,28})", combined, re.IGNORECASE)
        deadline = deadline_match.group(1).strip(" .") if deadline_match else "Next Friday"

        # Extract bullet items from prompt/docs if present, otherwise generate a balanced starter plan
        bullets = [
            re.sub(r"^[\-\*\d\.\)\s]+", "", ln).strip()
            for ln in combined.splitlines()
            if re.match(r"^\s*(?:[\-\*•]|\d+[\.\)])\s+\S+", ln)
        ]
        bullets = [b[:90] for b in bullets if len(b) >= 6][:6]

        if len(bullets) >= 2:
            tasks = [
                PlannedTask(
                    title=b,
                    points=3 if i % 2 == 0 else 5,
                    column="in_progress" if i == 0 else "todo",
                    depends_on_titles=[bullets[i - 1]] if i > 0 and i % 2 == 1 else [],
                    notes=f"Extracted from project brief and uploaded team documents.",
                )
                for i, b in enumerate(bullets)
            ]
        else:
            tasks = [
                PlannedTask(
                    title="Project architecture & shared specs",
                    points=3,
                    column="in_progress",
                    notes=f"Align on scope and requirements for {proj_name}.",
                ),
                PlannedTask(
                    title="Core backend & data layer",
                    points=5,
                    column="todo",
                    depends_on_titles=["Project architecture & shared specs"],
                    notes="Implement core API endpoints and data persistence.",
                ),
                PlannedTask(
                    title="Frontend user experience & workflows",
                    points=5,
                    column="todo",
                    depends_on_titles=["Project architecture & shared specs"],
                    notes="Build interactive UI screens and connect to backend APIs.",
                ),
                PlannedTask(
                    title="Integration, QA & launch readiness",
                    points=3,
                    column="todo",
                    depends_on_titles=["Core backend & data layer", "Frontend user experience & workflows"],
                    notes=f"Verify end-to-end flows before deadline ({deadline}).",
                ),
            ]

        doc_note = f" and ingested {len(docs)} team document(s)" if docs else ""
        return ScrummyChatPlan(
            reply=(
                f"I've set up **{proj_name}**{doc_note}, saved the context to Shared Memory, "
                f"and split the work into **{len(tasks)} tasks** ready for your Daily Standup. "
                "You can ask me here anytime to split tasks further, adjust assignees, or upload more docs."
            ),
            project_name=proj_name,
            project_goal=message.strip()[:260],
            deadline=deadline,
            members=extracted_members,
            tasks_to_create=tasks,
            memory_notes=[f"Project bootstrapped: {proj_name} (target: {deadline}). Goal: {message.strip()[:180]}"],
        )

    # Sidebar follow-up: check if user wants to add a task or log a blocker/decision
    if any(k in lower for k in ("add task", "create task", "new task", "need to build", "also build")):
        clean_title = re.sub(r"^(?:please\s+)?(?:add|create)\s+(?:a\s+)?(?:new\s+)?task\s*(?:to|for|:)?\s*", "", message.strip(), flags=re.IGNORECASE)
        title = (clean_title[:90] or "Follow-up task").strip(" .")
        return ScrummyChatPlan(
            reply=f"Added **{title}** to the board and synced it with Shared Memory and your Standup Agenda.",
            tasks_to_create=[PlannedTask(title=title, points=3, column="todo", notes="Created via Scrummy Chat Sidebar.")],
            memory_notes=[f"Added task via Scrummy Chat: {title}"],
        )

    if any(k in lower for k in ("block", "blocked", "blocker")):
        return ScrummyChatPlan(
            reply="I've logged that blocker context into Shared Memory so it will be prioritized in the next Daily Standup.",
            memory_notes=[f"Blocker noted in Scrummy Chat: {message.strip()[:200]}"],
        )

    # General Q&A grounded in current board + memory
    open_tasks = [t for t in STATE["tasks"] if t["column"] != "done"]
    blocked = [t for t in open_tasks if t.get("blocked")]
    summary = (
        f"Right now **{STATE['sprint']['name']}** has **{len(open_tasks)} open tasks** "
        f"({len(blocked)} blocked) and **{len(STATE['documents'])} uploaded document(s)** in Shared Memory. "
        "Ask me to split any task (e.g. `Split T-1`), add new tasks, or upload more team docs."
    )
    return ScrummyChatPlan(
        reply=summary,
        memory_notes=[f"Project context updated via chat: {message.strip()[:160]}"] if len(message.strip()) > 35 else [],
    )


def _run_argon_plan(message: str, mode: str, docs: list[dict[str, Any]]) -> ScrummyChatPlan:
    gemini = get_gemini_service()
    if not gemini.is_configured:
        return _offline_plan(message, mode, docs)

    memory = SharedMemory(get_store())
    recalled = memory.recall(message, top_k=5)
    digest = memory.get_latest_digest()

    doc_context = "\n\n".join(
        f"--- Document: {d['filename']} ---\n{d.get('content', '')[:3000]}"
        for d in docs
    ) or "(No documents uploaded yet)"

    task_summary = "\n".join(
        f"- {t['id']} [{t['column']}] ({t['points']}pts, assignee={t['assignee']}, blocked={t['blocked']}): {t['title']}"
        for t in STATE["tasks"]
    ) or "(No tasks yet)"

    roster_summary = ", ".join(
        f"{p['name']} ({p['initials']}: {', '.join(p.get('skills', []))})"
        for p in STATE["people"]
    ) or "(No members yet)"

    recalled_summary = "\n".join(
        f"- [v{h['version']} {h['type']}] {h['text']}"
        for h in recalled
    ) or "(None)"

    system_instruction = (
        "You are Scrummy, an expert AI Scrum Master. "
        "Your job is to take project context and uploaded team documents, split work into clear, "
        "well-scoped Agile tasks with dependencies, maintain team workload balance, and keep Shared Project Memory up to date "
        "for Daily Standups. Always respond concisely and return valid structured JSON."
    )

    mode_guidance = (
        "MODE: START PAGE BOOTSTRAP. Extract project_name, project_goal, deadline, any team members mentioned in the prompt or documents, "
        "and split the project into 4 to 7 concrete, well-scoped tasks in `tasks_to_create` (with realistic Fibonacci points 1/2/3/5/8 and `depends_on_titles`). "
        "Also include 1-3 key `memory_notes` capturing core goals, constraints, or architecture decisions."
        if mode == "start"
        else "MODE: PROJECT SIDEBAR CHAT. Use the current board, team roster, uploaded docs, and recalled memory to answer the user "
        "or mutate the board (`tasks_to_create`, `tasks_to_split`, `tasks_to_update`, `members`, `memory_notes`). "
        "Only populate action lists that the user actually asked for or clearly implied."
    )

    prompt = (
        f"{mode_guidance}\n\n"
        f"CURRENT PROJECT: {STATE['sprint']['name']} (Target: {STATE['sprint']['ends']})\n"
        f"TEAM ROSTER: {roster_summary}\n"
        f"CURRENT TASKS:\n{task_summary}\n\n"
        f"RECENT SHARED MEMORY DIGEST:\n{digest or '(none)'}\n\n"
        f"RECALLED MEMORY:\n{recalled_summary}\n\n"
        f"UPLOADED TEAM DOCUMENTS:\n{doc_context}\n\n"
        f"USER MESSAGE:\n{message}"
    )

    try:
        result = gemini.call_argon_json(
            prompt=prompt,
            schema_model=ScrummyChatPlan,
            system_instruction=system_instruction,
            max_output_tokens=1600,
            thinking_level="low",  # chat planning doesn't need deep reasoning
            fast=True,
        )
        return result  # type: ignore[return-value]
    except Exception as exc:
        logger.warning("Gemini 4 Argon chat planner failed, using offline fallback: %s", exc)
        return _offline_plan(message, mode, docs)


def _apply_plan(plan: ScrummyChatPlan, mode: str) -> list[str]:
    """Apply validated ScrummyChatPlan actions to STATE, Store, and SharedMemory."""
    actions: list[str] = []

    # 1. Project metadata
    if plan.project_name:
        STATE["sprint"]["name"] = plan.project_name.strip()[:80]
        actions.append(f"Project: {STATE['sprint']['name']}")
    if plan.project_goal:
        STATE["sprint"]["goal"] = plan.project_goal.strip()[:300]
    if plan.deadline:
        STATE["sprint"]["ends"] = plan.deadline.strip()[:40]

    # 2. Team roster
    if plan.members:
        if mode == "start":
            STATE["people"] = []
        existing_initials = {p["initials"] for p in STATE["people"]}
        added_names = []
        for pm in plan.members:
            existing = next((p for p in STATE["people"] if p["name"].lower() == pm.name.strip().lower()), None)
            if existing:
                if pm.skills:
                    existing["skills"] = list(dict.fromkeys(existing["skills"] + pm.skills))
                continue
            initials = make_initials(pm.name, existing_initials)
            existing_initials.add(initials)
            color = MEMBER_COLORS[len(STATE["people"]) % len(MEMBER_COLORS)]
            STATE["people"].append(
                {
                    "name": pm.name.strip(),
                    "initials": initials,
                    "skills": pm.skills or ["General"],
                    "capacity": pm.capacity,
                    "color": color,
                }
            )
            added_names.append(pm.name.strip())
        if added_names:
            actions.append(f"Roster: {', '.join(added_names)}")
            append_memory("profile", "human", f"Updated team roster: {', '.join(added_names)}", source="ui:chat")

    # 3. Bootstrap replace on Start Page if tasks were generated
    if mode == "start" and plan.tasks_to_create:
        STATE["tasks"] = []
        STATE["overrides"] = []

    # 4. Create new tasks
    if plan.tasks_to_create:
        title_to_id: dict[str, str] = {t["title"].lower(): t["id"] for t in STATE["tasks"]}
        created_tasks: list[dict[str, Any]] = []
        for pt in plan.tasks_to_create:
            tid = next_task_id("T")
            assignee = _resolve_assignee_initials(pt.assignee_name)
            task_dict = {
                "id": tid,
                "title": pt.title.strip()[:140],
                "column": pt.column,
                "assignee": assignee,
                "actor": "human",
                "blocked": False,
                "severity": None,
                "points": pt.points,
                "progress": DEFAULT_COL_PROGRESS[pt.column],
                "dependsOn": [],
                "blocks": [],
                "notes": pt.notes.strip() or "Created by Scrummy.",
            }
            STATE["tasks"].append(task_dict)
            title_to_id[task_dict["title"].lower()] = tid
            created_tasks.append(task_dict)

        # Resolve depends_on_titles
        for pt, task_dict in zip(plan.tasks_to_create, created_tasks):
            deps = []
            for dep_title in pt.depends_on_titles:
                dep_id = title_to_id.get(dep_title.strip().lower())
                if not dep_id:
                    dep_id = next(
                        (tid for title, tid in title_to_id.items() if dep_title.strip().lower() in title),
                        None,
                    )
                if dep_id and dep_id != task_dict["id"] and dep_id not in deps:
                    deps.append(dep_id)
            task_dict["dependsOn"] = deps

        actions.append(f"Created {len(created_tasks)} task{'s' if len(created_tasks) != 1 else ''}")
        append_memory(
            "progress",
            "human",
            f"Scrummy created {len(created_tasks)} tasks: " + ", ".join(f"{t['id']} ({t['title']})" for t in created_tasks[:5]),
            source="ui:chat",
            refs=[t["id"] for t in created_tasks],
        )

    # 5. Split existing tasks into subtasks
    for sp in plan.tasks_to_split:
        parent = next((t for t in STATE["tasks"] if t["id"].upper() == sp.parent_task_id.upper()), None)
        if not parent or not sp.subtasks:
            continue
        sub_ids: list[str] = []
        sub_title_map: dict[str, str] = {}
        for idx, st in enumerate(sp.subtasks):
            sid = next_task_id("T")
            assignee = _resolve_assignee_initials(st.assignee_name or parent.get("assignee"))
            sub = {
                "id": sid,
                "title": st.title.strip()[:140],
                "column": st.column,
                "assignee": assignee,
                "actor": "human",
                "blocked": False,
                "severity": None,
                "points": st.points,
                "progress": DEFAULT_COL_PROGRESS[st.column],
                "dependsOn": list(parent.get("dependsOn", [])) if idx == 0 else [],
                "blocks": [],
                "notes": st.notes.strip() or f"Subtask split from {parent['id']}.",
            }
            STATE["tasks"].append(sub)
            sub_ids.append(sid)
            sub_title_map[sub["title"].lower()] = sid

        for st, sid in zip(sp.subtasks, sub_ids):
            sub_obj = next(t for t in STATE["tasks"] if t["id"] == sid)
            for dep_t in st.depends_on_titles:
                dep_id = sub_title_map.get(dep_t.strip().lower())
                if dep_id and dep_id != sid and dep_id not in sub_obj["dependsOn"]:
                    sub_obj["dependsOn"].append(dep_id)

        # Rewire downstream tasks that depended on parent to depend on the last subtask
        last_sub_id = sub_ids[-1]
        for t in STATE["tasks"]:
            if parent["id"] in t.get("dependsOn", []):
                t["dependsOn"] = [last_sub_id if d == parent["id"] else d for d in t["dependsOn"]]

        # Remove parent task now that it is split into subtasks
        STATE["tasks"] = [t for t in STATE["tasks"] if t["id"] != parent["id"]]
        actions.append(f"Split {parent['id']} → {len(sub_ids)} subtasks")
        append_memory(
            "decision",
            "human",
            f"Split {parent['id']} ({parent['title']}) into {', '.join(sub_ids)}",
            source="ui:chat",
            refs=[parent["id"], *sub_ids],
        )

    # 6. Update existing tasks
    for upd in plan.tasks_to_update:
        task = next((t for t in STATE["tasks"] if t["id"].upper() == upd.task_id.upper()), None)
        if not task:
            continue
        changed = []
        if upd.column and upd.column != task["column"]:
            task["column"] = upd.column
            if upd.progress is None:
                task["progress"] = DEFAULT_COL_PROGRESS[upd.column]
            changed.append(f"moved to {upd.column}")
        if upd.assignee_name:
            new_init = _resolve_assignee_initials(upd.assignee_name)
            if new_init != task["assignee"]:
                task["assignee"] = new_init
                changed.append(f"assigned to {new_init}")
        if upd.blocked is not None and upd.blocked != task["blocked"]:
            task["blocked"] = upd.blocked
            task["severity"] = "HIGH" if upd.blocked else None
            changed.append("flagged HIGH blocker" if upd.blocked else "unblocked")
        if upd.progress is not None and upd.progress != task["progress"]:
            task["progress"] = upd.progress
            changed.append(f"progress {upd.progress}%")
        if upd.notes is not None:
            task["notes"] = upd.notes
        if changed:
            actions.append(f"Updated {task['id']}")
            append_memory(
                "blocker" if upd.blocked is True else "progress",
                "human",
                f"{task['id']} ({task['title']}): {', '.join(changed)}",
                source="ui:chat",
                refs=[task["id"]],
            )

    # 7. Record explicit memory notes
    for note in plan.memory_notes[:4]:
        if note.strip():
            append_memory("decision", "human", note.strip(), source="ui:chat")
    if plan.memory_notes:
        actions.append(f"Saved {len(plan.memory_notes[:4])} to Memory")

    recompute_blocks()
    rebuild_fit_matrix()
    sync_state_to_store(replace_workspace=(mode == "start" and bool(plan.tasks_to_create)))
    return actions


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.get("/api/chat")
def get_chat() -> dict[str, Any]:
    return {
        "hasStarted": STATE["hasStarted"],
        "chat": STATE["chat"],
        "documents": [
            {k: v for k, v in d.items() if k != "content"}
            for d in STATE["documents"]
        ],
    }


@router.post("/api/chat/enter")
def enter_existing_workspace() -> dict[str, Any]:
    STATE["hasStarted"] = True
    sync_state_to_store(replace_workspace=False)
    return {"state": STATE}


@router.post("/api/chat/reset")
def return_to_start() -> dict[str, Any]:
    STATE["hasStarted"] = False
    return {"state": STATE}


@router.post("/api/chat/upload")
def upload_document(payload: DocumentUploadRequest) -> dict[str, Any]:
    text = _extract_document_text(payload.filename, payload.content, payload.is_base64)
    if not text:
        raise HTTPException(status_code=400, detail="Uploaded document is empty")

    doc_id = new_id("doc")
    summary = _summarize_doc(payload.filename, text)
    mem_entry = append_memory(
        "fact",
        "human",
        f"Uploaded team document '{payload.filename}': {summary}",
        source="ui:doc_upload",
        refs=[doc_id],
        structured={"doc_id": doc_id, "filename": payload.filename, "chars": len(text)},
    )
    doc = {
        "id": doc_id,
        "filename": payload.filename.strip(),
        "size": len(text),
        "content_type": payload.content_type,
        "summary": summary,
        "content": text[:16000],
        "uploaded_at": now_hhmm(),
        "created_at": utc_now_iso(),
        "memory_entry_id": mem_entry.get("memory_entry_id"),
    }
    STATE["documents"].insert(0, doc)
    public_docs = [{k: v for k, v in d.items() if k != "content"} for d in STATE["documents"]]
    return {
        "document": {k: v for k, v in doc.items() if k != "content"},
        "documents": public_docs,
        "state": STATE,
    }


@router.post("/api/chat/message")
def post_chat_message(payload: ChatMessageRequest) -> dict[str, Any]:
    msg_text = payload.message.strip()
    if not msg_text:
        raise HTTPException(status_code=400, detail="Message cannot be empty")

    # Select specifically attached docs or all uploaded docs for context
    if payload.doc_ids:
        attached_docs = [d for d in STATE["documents"] if d["id"] in payload.doc_ids]
    else:
        attached_docs = []
    context_docs = STATE["documents"][:6]

    user_msg = {
        "id": new_id("msg"),
        "role": "user",
        "text": msg_text,
        "time": now_hhmm(),
        "attachments": [{"id": d["id"], "filename": d["filename"]} for d in attached_docs],
    }
    STATE["chat"].append(user_msg)

    plan = _run_argon_plan(msg_text, payload.mode, context_docs)
    actions = _apply_plan(plan, payload.mode)
    STATE["hasStarted"] = True

    assistant_msg = {
        "id": new_id("msg"),
        "role": "assistant",
        "text": plan.reply,
        "time": now_hhmm(),
        "actions": actions,
    }
    STATE["chat"].append(assistant_msg)

    public_docs = [{k: v for k, v in d.items() if k != "content"} for d in STATE["documents"]]
    return {
        "reply": plan.reply,
        "actions": actions,
        "chat": STATE["chat"],
        "documents": public_docs,
        "state": STATE,
    }
