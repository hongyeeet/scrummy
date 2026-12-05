# GEMINI.md — Project Rules for ScrumMaster Agent

- **Cloud Run binding**: Bind `0.0.0.0` and read `PORT` from the environment (default `8080`).
- **Health check**: Always expose `GET /healthz` returning `{"status": "ok"}` with HTTP 200.
- **Secrets & config**: Read all keys and tokens (`GEMINI_API_KEY`, `MCP_TOKEN`, model IDs) from environment variables. Never hardcode or commit secrets, tokens, or private data. Use synthetic sample data only.
- **Gemini-only AI**: Every AI call must go through the Gemini API via the official `google-genai` SDK (`gemini-4-argon`, `gemini-decision-1`, and Gemini Live API). No other AI vendors or models.
- **Stateless-safe code**: Keep application logic stateless-safe behind the `Store` interface (`firestore` or single-instance `memory` + JSON snapshot).
- **Shared memory is source of truth**: All agents read from shared project memory before acting and append provenance-tracked `MemoryEntry` records after acting.
- **Schema validation**: Validate all structured agent outputs against strict Pydantic / JSON schemas and cap Argon output tokens.
