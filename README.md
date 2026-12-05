> **Live demo:** https://scrummaster-agent-180929739171.asia-southeast1.run.app/

# ScrumMaster Agent

**ScrumMaster Agent** is an AI-native project execution platform built for fast-paced teams (hackathons, short sprints, and rapid prototypes) powered exclusively by **Google Gemini** (`Gemini 4 Argon`, `Gemini Decision 1`, and the `Gemini Live API`).

Rather than a static kanban board or generic chat wrapper, ScrumMaster Agent puts **agents, event-sourced shared memory, MCP-connected coding agents, and multi-agent pass/fail verification** at the center of the workflow.

## Core Features

1. **F1 — Team Matching & Even Assignment (`Gemini Decision 1` + `Gemini 4 Argon`)**: Calibrated fit scoring + workload balancing across team members with fairness metrics and logged overrides.
2. **F2 — Meeting Scrum Master (`Gemini Live API` + `Decision 1` + `Argon`)**: Silent by default; listens to meetings, detects dependencies, deadlines, blockers, and decisions with calibrated thresholds, and interjects by voice only when addressed or when a `CRITICAL/HIGH` flag triggers.
3. **F3 — MCP Server (`/mcp`)**: Streamable HTTP Model Context Protocol server (Bearer-token protected) so coding agents can read project context, claim tasks, report evidence, flag blockers, log decisions, and request checks while building.
4. **F4 — Shared Project Memory**: Append-only, event-sourced source of truth with optimistic concurrency, provenance, and periodic Argon digests. Board and dependency graph are materialized views of memory.
5. **F5 — Multi-Agent Checker & Human Approval Gate**: Evaluates scripts, docs, and release artifacts against fixed rule packs using deterministic checks, human attestations, and 3 reviewer lenses (`LITERAL`, `STRICT`, `SKEPTIC`) via `Decision 1` + `Argon` rationales, gated by hash-verified human approval.

## Architecture

- **Single Cloud Run Service (Python / FastAPI + Uvicorn)** binding `0.0.0.0:$PORT` with `GET /healthz`.
- **Frontend**: Single-page web app served by FastAPI (Project Home, Team Matching, Meeting Room, Memory Timeline, Agents & MCP, Checker).
- **MCP Endpoint**: FastMCP mounted at `/mcp` over streamable HTTP with `Authorization: Bearer <MCP_TOKEN>`.
- **Live Audio**: Browser microphone → WebSocket → Gemini Live API session → audio + transcript stream back.
- **Store Interface**: Pluggable `memory` (in-memory + JSON snapshot, single Cloud Run instance) or `firestore`.
- **Shared Internal Tool Layer**: One set of domain functions shared by the REST API, MCP server, and Live meeting agent.

## Local Development

```bash
python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# macOS/Linux:
# source .venv/bin/activate

pip install -r requirements.txt
cp .env.example .env
# Fill in GEMINI_API_KEY and MCP_TOKEN in .env

uvicorn app.main:app --host 0.0.0.0 --port 8080 --reload
```

## Deploy to Google Cloud Run (`asia-southeast1`)

```bash
gcloud run deploy scrummaster-agent \
  --source . \
  --region asia-southeast1 \
  --allow-unauthenticated \
  --min-instances 1 \
  --max-instances 1 \
  --set-env-vars STORE_BACKEND=memory,ARGON_MODEL=gemini-4-argon,DECISION_MODEL=gemini-decision-1,LIVE_MODEL=gemini-3.8-live \
  --set-secrets GEMINI_API_KEY=GEMINI_API_KEY:latest,MCP_TOKEN=MCP_TOKEN:latest
```

Verify the deployment:

```bash
curl https://<YOUR-CLOUD-RUN-URL>/healthz
```

## Connecting a Coding Agent via MCP

Add the hosted `/mcp` endpoint (streamable HTTP) to your coding agent's MCP configuration:

```json
{
  "mcpServers": {
    "scrummaster-agent": {
      "url": "https://<YOUR-CLOUD-RUN-URL>/mcp",
      "headers": {
        "Authorization": "Bearer <YOUR_MCP_TOKEN>"
      }
    }
  }
}
```

Available MCP tools: `claim_task`, `report_progress`, `flag_blocker`, `add_dependency`, `log_decision`, `append_memory_note`, `request_check`.
Available MCP resources: `get_context`, `get_task_brief`.

## License

Licensed under the [MIT License](LICENSE).
