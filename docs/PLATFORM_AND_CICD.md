# Scrummy — Platform, Architecture & CI/CD Documentation

> **Demo & Engineering Reference** for **Scrummy** (ScrumMaster Agent) hosted on **Google Cloud Run** (`asia-southeast1`).

---

## 1. Quick Links (For Live Demo & Judges)

| Resource | Link / Identifier |
|---|---|
| **Live Web App (Cloud Run)** | https://scrummaster-agent-180929739171.asia-southeast1.run.app |
| **GitHub Repository** | https://github.com/hongyeeet/scrummy |
| **GCP Project** | `justbuildlah26sin-6567` (*JustBuildLah Gemini 4-6567*) |
| **Cloud Run Service Console** | https://console.cloud.google.com/run/detail/asia-southeast1/scrummaster-agent?project=justbuildlah26sin-6567 |
| **Cloud Build History Console** | https://console.cloud.google.com/cloud-build/builds?project=justbuildlah26sin-6567 |
| **Cloud Firestore Console** | https://console.cloud.google.com/firestore/databases/-default-/data?project=justbuildlah26sin-6567 |
| **Cloud Storage Bucket Console** | https://console.cloud.google.com/storage/browser/justbuildlah26sin-6567-scrummaster-data?project=justbuildlah26sin-6567 |
| **Artifact Registry Console** | https://console.cloud.google.com/artifacts/docker/justbuildlah26sin-6567/asia-southeast1/scrummaster?project=justbuildlah26sin-6567 |
| **Secret Manager Console** | https://console.cloud.google.com/security/secret-manager?project=justbuildlah26sin-6567 |
| **Cloud Logging Console** | https://console.cloud.google.com/logs/query?project=justbuildlah26sin-6567 |

---

## 2. High-Level Platform & Agent Architecture

```mermaid
flowchart TB
    subgraph Clients["Clients & External Coding Agents"]
        Browser["Web Browser<br/>Scrummy UI + Live Mic Audio"]
        Agent["External Coding Agents<br/>(Antigravity, Cursor, IDE MCP Clients)"]
    end

    subgraph CloudRun["Google Cloud Run · asia-southeast1 (scrummaster-agent)"]
        FE["Static SPA Frontend<br/>/static/* (HTML, CSS, JS)"]
        API["FastAPI + Uvicorn Backend<br/>• REST API (/api/*)<br/>• Live Voice WebSocket (/ws/*)<br/>• Streamable HTTP MCP (/mcp, Bearer Auth)<br/>• Health Check (/healthz)"]
        Router["Shared Internal Tool & Agent Layer<br/>• Meeting Pipeline (F2)<br/>• Team Matching (F1)<br/>• Multi-Agent Rule Checker (F5)<br/>• Shared Project Memory (F4)"]
    end

    subgraph Gemini["Google Gemini API (google-genai SDK)"]
        Argon["Gemini 4 Argon<br/>(Reasoning, Extraction, Digests)"]
        Decision["Gemini Decision 1<br/>(Calibrated Scoring & Flag Detection)"]
        Live["Gemini 4 Live API<br/>(Real-Time Speech-to-Speech)"]
    end

    subgraph Data["Serverless Google Cloud Data Layer"]
        Firestore["Cloud Firestore (Native)<br/>(default) · asia-southeast1<br/>Tasks, Meetings, Append-Only Memory"]
        GCS["Cloud Storage (GCS)<br/>gs://justbuildlah26sin-6567-scrummaster-data<br/>Artifacts, Transcripts, Snapshots"]
    end

    subgraph SecurityOps["Security, Build & Observability"]
        Secrets["Secret Manager<br/>GEMINI_API_KEY, MCP_TOKEN"]
        AR["Artifact Registry<br/>asia-southeast1/scrummaster"]
        CB["Cloud Build<br/>Auto-Build on Push to main"]
        Logs["Cloud Logging & Monitoring"]
    end

    Browser -->|HTTPS / WSS| FE
    Browser -->|HTTPS / WSS| API
    Agent -->|HTTPS + Bearer MCP_TOKEN| API
    API --> Router

    Router --> Argon
    Router --> Decision
    Router <-->|Bidirectional Audio| Live

    API <--> Firestore
    API <--> GCS

    Secrets -.->|Runtime Env Injection| API
    CB -->|Push Image| AR
    AR -->|Deploy Revision| CloudRun
    API -.-> Logs
```

---

## 3. Provisioned Google Cloud Platform Resources

All infrastructure is deployed in **`asia-southeast1` (Singapore)** inside project **`justbuildlah26sin-6567`**:

| Service | Resource Name | Configuration & Purpose |
|---|---|---|
| **Cloud Run** | `scrummaster-agent` | Hosts the containerized FastAPI backend + Scrummy SPA (`0.0.0.0:$PORT`, `min-instances=1`, `max-instances=1`, unauthenticated public HTTPS endpoint, container health check at `/healthz`). |
| **Cloud Firestore** | `(default)` (Native mode) | Serverless NoSQL database in `asia-southeast1` (free tier) for scalable multi-instance persistence of projects, tasks, blockers, meetings, and append-only shared project memory. |
| **Cloud Storage** | `gs://justbuildlah26sin-6567-scrummaster-data` | Regional bucket in `asia-southeast1` with Uniform Bucket-Level Access and Public Access Prevention enforced. Stores check artifacts, transcripts, and snapshots (`GCS_BUCKET`). |
| **Artifact Registry** | `scrummaster` (Docker) | Regional Docker repository in `asia-southeast1` storing container images built from `Dockerfile`. |
| **Secret Manager** | `GEMINI_API_KEY`, `MCP_TOKEN` | Stores API credentials securely outside git. Injected into Cloud Run at runtime via `--set-secrets`. Never hardcoded or committed. |
| **Cloud Build** | Trigger `rmgpgab-scrummaster-agent-asia-southeast1-hongyeeet-scrummy-apl` | Connected to GitHub `hongyeeet/scrummy` (`^main$`). Automatically builds `/Dockerfile` and rolls out new Cloud Run revisions on every merge to `main`. |
| **Cloud Logging & Monitoring** | Enabled by default | Captures structured request logs, build logs, latency metrics, and error traces. |

### Runtime Environment Variables (Cloud Run)
- **Plain env vars**: `STORE_BACKEND=memory` (switchable to `firestore`), `GCS_BUCKET=justbuildlah26sin-6567-scrummaster-data`, `ARGON_MODEL=gemini-4-argon`, `DECISION_MODEL=gemini-decision-1`, `LIVE_MODEL=gemini-4-live`, `TTS_MODEL=gemini-3.8-flash-tts`.
- **Mounted secrets**: `GEMINI_API_KEY=GEMINI_API_KEY:latest`, `MCP_TOKEN=MCP_TOKEN:latest`.

---

## 4. End-to-End CI/CD & Team Collaboration Flow

```mermaid
flowchart LR
    Dev["Developer / Teammate<br/>Feature Branch (feat/*)"]
    Sync["Local Shared Secrets<br/>gcloud auth login<br/>python scripts/sync_env.py"]
    Local["Local Dev Server<br/>uvicorn app.main:app --reload<br/>(reads local git-ignored .env)"]
    PR["GitHub Pull Request<br/>feat/* -> main"]
    GHA["GitHub Actions CI<br/>(.github/workflows/deploy.yml)<br/>• Install deps<br/>• Verify app.main imports<br/>• Run pytest"]
    Main["Merge to main<br/>(hongyeeet/scrummy)"]
    CB["Google Cloud Build Trigger<br/>1. docker build -f Dockerfile<br/>2. Push image to Artifact Registry<br/>3. gcloud run services update"]
    Live["Live Cloud Run Service<br/>scrummaster-agent<br/>(auto-mounts Secret Manager)"]

    Sync -->|Populates .env| Local
    Dev --> Local
    Dev -->|git push| PR
    PR --> GHA
    GHA -->|Checks Pass| Main
    Main -->|Webhook Trigger| CB
    CB --> Live
```

### How CI/CD Works
1. **Pull Request Validation (GitHub Actions — `.github/workflows/deploy.yml`)**:
   - Triggered on every PR targeting `main`.
   - Installs Python 3.12 + `requirements.txt`, verifies `app.main` loads cleanly, and executes `pytest` (when `tests/test_*.py` files are present).
   - Requires **zero GCP keys in GitHub** because deployment is handled natively by Google Cloud Build.
2. **Continuous Deployment (Google Cloud Build → Cloud Run)**:
   - Triggered automatically whenever code is merged/pushed to `main` on `hongyeeet/scrummy`.
   - Runs a 3-step pipeline: **Build** (`Dockerfile`) → **Push** (Artifact Registry) → **Deploy** (`gcloud run services update scrummaster-agent --region=asia-southeast1`).
   - Preserves all Cloud Run environment variables and Secret Manager bindings across revisions.

### How Teammates Develop Locally With Shared Secrets (No Deploy Required)
1. **One-time IAM grant (Project Owner)**: Add teammate's Google account in **IAM & Admin → IAM** with **`Secret Manager Secret Accessor`** (`roles/secretmanager.secretAccessor`).
2. **Teammate local setup**:
   ```bash
   git clone https://github.com/hongyeeet/scrummy.git
   git checkout -b feat/<feature-name>
   python -m venv .venv
   pip install -r requirements.txt
   gcloud auth login
   python scripts/sync_env.py          # pulls GEMINI_API_KEY & MCP_TOKEN into local git-ignored .env
   uvicorn app.main:app --reload       # runs locally at http://localhost:8080
   ```
3. **Shipping**: Push branch → open PR to `main` → GitHub Actions verifies → merge → Cloud Build auto-deploys to Cloud Run.

---

## 5. Scalability Path (Zero-Rewrite Store Abstraction)

Because application logic sits behind a pluggable `Store` interface (`app/store/`):

| Stage | Cloud Run Scaling | Data & Caching | Status |
|---|---|---|---|
| **Stage 1 (Current MVP)** | `min=1, max=1` | `STORE_BACKEND=memory` + JSON snapshot + Secret Manager | **Live** |
| **Stage 2 (Multi-Instance Persistence)** | `min=1, max=10` | `STORE_BACKEND=firestore` (Cloud Firestore Native already provisioned) + GCS (`GCS_BUCKET`) | **Infra Ready** |
| **Stage 3 (High-Scale Production)** | Cloud Load Balancing + Cloud CDN + Cloud Run | Firestore + Memorystore for Redis (Direct VPC Egress) + GCS | **Planned** |

---

## 6. Video Demo Walkthrough Checklist (Platform & CI/CD Segment)

If you are recording a 30–45 second platform & architecture segment for the demo video, show these exact screens in order:

1. **Live App (`~5s`)**: Open https://scrummaster-agent-180929739171.asia-southeast1.run.app — show **Scrummy** running live on Google Cloud Run (`asia-southeast1`).
2. **Cloud Run & Secret Manager (`~10s`)**: Show [Cloud Run Service Details](https://console.cloud.google.com/run/detail/asia-southeast1/scrummaster-agent?project=justbuildlah26sin-6567) (healthy green status + `Source` connected to `hongyeeet/scrummy`) and [Secret Manager](https://console.cloud.google.com/security/secret-manager?project=justbuildlah26sin-6567) (`GEMINI_API_KEY` and `MCP_TOKEN` mounted cleanly without secrets in git).
3. **CI/CD Automation (`~10s`)**: Show [Cloud Build History](https://console.cloud.google.com/cloud-build/builds?project=justbuildlah26sin-6567) — every merge to `main` automatically builds the Docker container, pushes to Artifact Registry, and deploys a new Cloud Run revision.
4. **Serverless Data Layer (`~5s`)**: Flash [Firestore Native](https://console.cloud.google.com/firestore/databases/-default-/data?project=justbuildlah26sin-6567) and [Cloud Storage](https://console.cloud.google.com/storage/browser/justbuildlah26sin-6567-scrummaster-data?project=justbuildlah26sin-6567) provisioned in `asia-southeast1` for scalable persistence.
