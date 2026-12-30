<div align="center">

# SecureRAG

**A secure, multi-tenant Retrieval-Augmented Generation (RAG) platform with defense-in-depth provenance, verification, revocation, deletion, and isolation engines.**

[![TypeScript](https://img.shields.io/badge/TypeScript-5.9-3178C6?logo=typescript&logoColor=white)](https://www.typescriptlang.org/)
[![Next.js](https://img.shields.io/badge/Next.js-15-black?logo=next.js)](https://nextjs.org/)
[![React](https://img.shields.io/badge/React-19-61DAFB?logo=react&logoColor=black)](https://react.dev/)
[![FastAPI](https://img.shields.io/badge/FastAPI-Python%203.12-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Tailwind CSS](https://img.shields.io/badge/Tailwind-3.4-38B2AC?logo=tailwindcss&logoColor=white)](https://tailwindcss.com/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

[Live App](https://securerag-app.vercel.app) · [API Docs (Render)](https://securerag-3sxo.onrender.com/docs) · [Deployment Guide](docs/DEPLOYMENT.md)

</div>

---

## About SecureRAG

SecureRAG is a multi-tenant enterprise knowledge platform that lets teams upload private documents, organize them into collections, and ask natural-language questions answered strictly from authorized sources — with inline citations, streaming responses, and five integrated runtime security engines.

The repository contains both:

- **Frontend (`/`):** Next.js 15 App Router application (`29` route pages) covering authentication, dashboard, streaming AI chat with citations and claim lineage, document management, collections, **KB Security** dashboard, users, roles & permissions, audit logs, API keys, interactive API docs, usage analytics, and settings. Connects to the real FastAPI backend by default (`NEXT_PUBLIC_USE_MOCKS=false`), with an optional offline mock layer (`NEXT_PUBLIC_USE_MOCKS=true`) for demos.
- **Backend ([`backend/`](./backend)):** FastAPI service exposing **`77` OpenAPI paths** under `/api/v1` (with hidden root-level compatibility aliases), SQLAlchemy async ORM + Alembic migrations (`0001`–`0006`) targeting **PostgreSQL** (with SQLite supported for local dev), **Qdrant** vector search, PostgreSQL GIN / SQLite FTS5 lexical search, optional Redis caching, private local or S3-compatible object storage, and an OpenAI-compatible LLM client (configured with Groq in `render.yaml`).

> **Current live deployment (`testing` @ `b989999`):** Frontend on [Vercel](https://securerag-app.vercel.app) · Backend on [Render](https://securerag-3sxo.onrender.com) (`health` / `health/ready`) · PostgreSQL on Neon · Vectors on Qdrant Cloud. See [Known Limitations](#known-limitations) before deploying sensitive workloads.

## Five Integrated Security Engines

Every document upload, retrieval, chat generation, revocation, and deletion flows through five server-enforced engines:

| Engine | Purpose | Key Capabilities |
| --- | --- | --- |
| **RELE** — Revocable Evidence Lineage | Tracks which claims depend on which document chunks | Per-claim lineage links, outbox worker, Qdrant `revoked_user_ids` ACL metadata sync, post-commit revocation checks, safe cache invalidation, `Evidence lineage` & `Revalidate` UI |
| **KBPDE** — Knowledge Base Poisoning Detection & Defense | Detects untrusted or tampered content before it reaches retrieval | SHA-256 provenance & version drift, exact & lexical/trigram near-duplicate detection, prompt-injection & authority-spoofing checks, repetition stuffing, scope-aware conflict detection, risk/trust scoring, `/app/kb-security` admin review & rescan workflows |
| **CLEVE** — Claim-Level Evidence Verification | Verifies generated claims against authorized evidence before release | Claim extraction preserving `[n]` citations, sentence-level polarity & numeric checks, strict catalog metadata verification for count/listing queries, peer-specificity conflict checks, bounded single regeneration pass, `Verify Claims` endpoint & overview |
| **DDVE** — Distributed Data Deletion Verification | Confirms deleted documents are removed across every store | Multi-store purge & verification across PostgreSQL, Qdrant, lexical/FTS5, object storage, RELE cache, and evidence lineage, with SHA-256 checksummed reports and retry controls |
| **CTILD** — Cross-Tenant Information Leakage Detection | Monitors and enforces tenant boundaries at runtime | Logs foreign tenant header denials and cross-tenant UUID probes, drops vector tenant mismatches, exposes tenant/global overview & non-destructive `4/4` self-check (`POST /api/v1/security/isolation/self-check`) |

Detailed engineering reports live in [`docs/`](./docs):
[`RELE_IMPLEMENTATION_REPORT.md`](./docs/RELE_IMPLEMENTATION_REPORT.md) ·
[`KBPDE_IMPLEMENTATION_REPORT.md`](./docs/KBPDE_IMPLEMENTATION_REPORT.md) ·
[`MULTI_LAYER_SECURITY_UPGRADE_REPORT.md`](./docs/MULTI_LAYER_SECURITY_UPGRADE_REPORT.md)

## Core Features

Legend: ✅ implemented in this repository · 🚧 planned / optional

### 🔐 Authentication, Access & Compliance

- ✅ **Auth & account flows** — email/password register, signup, login, refresh, logout, profile update, change password, forgot/reset password (optional SMTP), single-use invitations (`/accept-invite`), and OAuth endpoints (`google` / `github`)
- ✅ **RBAC & tenant isolation** — `OWNER`, `ADMIN`, `MANAGER`, `MEMBER`, `VIEWER` role hierarchy, permission matrix, document-level grants and explicit fail-closed revocations
- ✅ **Audit logs & notifications** — filterable audit trail (`GET /api/v1/audit`, `OWNER`/`ADMIN`), in-app notifications (`GET /api/v1/notifications`)
- ✅ **API key management** — create, copy-once, rotate, and revoke scoped keys (stored hashed)
- ✅ **KB Security console (`/app/kb-security`)** — admin dashboard for KBPDE assessments, conflicts, alerts, CLEVE claims, DDVE deletion jobs, and CTILD isolation monitor/self-check

### 🧠 RAG Pipeline & Chat

- ✅ **Hybrid retrieval** — Qdrant vector search + PostgreSQL GIN / SQLite FTS5 lexical search (`AND` with single `OR` fallback), reciprocal-rank fusion (RRF), and tenant/RBAC/revocation/KBPDE-scoped filename candidate boost
- ✅ **Reranking** — stopword-aware heuristic reranker (default, offline) or optional FastEmbed neural cross-encoder; honors tenant `retrieval_top_k` in chat
- ✅ **Streaming chat (SSE)** — `POST /api/v1/chat/conversations/{id}/messages/stream` with pre-stream auth, KBPDE, and permission checks, inline citations, source preview drawer, real error details, and Retry button
- ✅ **Conversation context & metadata catalog** — RELE-filtered recent history (up to 6 turns) and an untrusted, non-citable authorized document catalog for count/listing queries
- ✅ **Resilient ingestion** — off-thread PDF/DOCX extraction, empty-password PDF decryption attempt, per-page error isolation, configurable timeout (`INGESTION_TIMEOUT_SECONDS`), SHA-256 provenance, and private local or S3-compatible storage (Backblaze B2 / R2 / MinIO / AWS S3)
- ✅ **Qdrant safety guards** — additive, idempotent payload indexes (`tenant_id`, `collection_id`, `document_id`, `revoked_user_ids`), read-only dimension/distance guards (never recreates or deletes collections)

### 📊 Enterprise UI Controls

- ✅ **Dashboard & usage analytics** — retrieval metrics, activity charts, recent events
- ✅ **Collections & document library** — drag-and-drop multi-file uploads with per-file progress, status lifecycle, filters, pagination, and detail view
- ✅ **Settings** — general, profile, AI configuration, notifications, billing, and security
- ✅ **Organization switcher**, command palette (`Ctrl+K` / `⌘K`), interactive API docs (`/app/api-docs`), dark mode
- 🚧 Dedicated background ingestion worker queue (ingestion currently runs inline with timeout guards; RELE outbox loop runs in-process)
- 🚧 Enterprise SSO (SAML / SCIM), billing metering, and OpenTelemetry tracing

## Architecture

```mermaid
flowchart TD
    subgraph FE["Frontend — Next.js 15 App Router (Vercel)"]
        UI["29 Route Pages<br/>Chat · Docs · KB Security · Admin"]
        UI --> Q["TanStack Query v5 + Zustand"]
        Q --> CL["Typed API Client<br/>src/lib/api/"]
        CL -->|"NEXT_PUBLIC_USE_MOCKS=true"| MOCK["Mock API Layer<br/>src/lib/mock/"]
        CL -->|"NEXT_PUBLIC_USE_MOCKS=false"| API
    end

    subgraph BE["Backend — FastAPI (Render)"]
        API["/api/v1 (77 OpenAPI Paths)<br/>Auth · RBAC · CTILD Middleware"]
        API --> ING["Ingestion Pipeline<br/>Extract → Chunk → KBPDE → Embed"]
        ING --> OBJ[("Private Storage<br/>Local / S3-compatible")]
        ING --> VDB[("Qdrant<br/>384-dim COSINE")]
        ING --> DB[("PostgreSQL (Neon)<br/>SQLite in local dev")]
        API --> RET["Hybrid Retriever<br/>Vector + Lexical (RRF) + ACL"]
        RET --> VDB
        RET --> DB
        RET --> RR["Reranker<br/>Heuristic / FastEmbed"]
        RR --> LLM["OpenAI-Compatible LLM<br/>(Groq in render.yaml)"]
        LLM --> CLEVE["CLEVE Claim Verification<br/>& RELE Lineage"]
        CLEVE --> DB
        API --> DDVE["DDVE Multi-Store Purge<br/>& Checksummed Reports"]
        API --> CACHE[("RELE Cache<br/>Optional Redis")]
    end
```

## Tech Stack

| Layer | Technology |
| --- | --- |
| Frontend | Next.js 15.5 (App Router), React 19, TypeScript 5.9 |
| Styling & UI | Tailwind CSS 3.4, shadcn/ui, Radix UI, Lucide icons, Recharts |
| State & forms | TanStack Query v5, Zustand, React Hook Form + Zod |
| Frontend tests | Vitest (`8` test files, `31` tests), ESLint, `tsc --noEmit` |
| Backend | FastAPI, Python 3.12, SQLAlchemy (async), Alembic (`0001`–`0006`) |
| Primary DB | PostgreSQL (`asyncpg`, Neon in prod); SQLite (`aiosqlite`) for local dev |
| Vector DB | Qdrant (`:memory:` for dev/tests, Qdrant server/Cloud via `QDRANT_URL`) |
| Cache / queue | Optional Redis (`REDIS_URL`); in-process RELE outbox worker |
| Storage | Local filesystem default; optional private S3-compatible storage (`boto3`) |
| Embeddings & rerank | `hashing` (384-dim default) / optional `fastembed`; `heuristic` reranker / optional `fastembed` cross-encoder |
| LLM | OpenAI-compatible HTTP client (`LLM_BASE_URL` — e.g. Groq, OpenAI, Ollama) |
| Backend checks | pytest (`583` tests collected across `45` files), Ruff |
| Deployment | Vercel (`vercel.json`) + Render (`render.yaml`) + Neon + Qdrant Cloud |

## Project Structure

```text
SecureRag/
├── backend/                          # FastAPI backend (Python 3.12)
│   ├── app/
│   │   ├── api/v1/                   # auth, users, tenants, documents, collections,
│   │   │                             # chat, search, audit, api_keys, usage, settings,
│   │   │                             # rele, kbpde, cleve, ddve, ctild
│   │   ├── core/                     # config, security, permissions, exceptions, deps
│   │   ├── db/migrations/versions/   # Alembic migrations 0001..0006
│   │   ├── models/                   # SQLAlchemy ORM models
│   │   ├── repositories/             # Tenant-scoped data access
│   │   ├── schemas/                  # Pydantic contracts
│   │   ├── services/                 # rag/, ingestion/, kbpde_*, cleve_*, rele_*, ddve_*, ctild_*
│   │   └── main.py                   # App factory, CORS, lifespan worker, /health, /docs
│   ├── tests/                        # 45 pytest files (583 tests collected)
│   ├── alembic.ini
│   ├── requirements.txt              # Runtime dependencies (includes boto3)
│   ├── requirements-fastembed.txt    # Optional FastEmbed embeddings + cross-encoder
│   ├── requirements-dev.txt          # pytest + ruff
│   └── .env.example
├── docs/                             # Deployment, recovery, audit & security engine reports
├── src/
│   ├── app/
│   │   ├── (auth)/                   # login, signup, forgot-password, reset-password, accept-invite
│   │   ├── app/                      # Authenticated app shell:
│   │   │   ├── dashboard/            # Analytics overview
│   │   │   ├── chat/                 # Streaming RAG chat, citations, lineage, revalidate
│   │   │   ├── documents/            # Library, upload dialog, detail view [id]
│   │   │   ├── collections/          # Knowledge collections
│   │   │   ├── kb-security/          # KBPDE, CLEVE, DDVE & CTILD admin console
│   │   │   ├── users/                # Directory & invitations
│   │   │   ├── roles/                # Roles & permission matrix
│   │   │   ├── audit-logs/           # Audit explorer
│   │   │   ├── api-keys/             # API key lifecycle
│   │   │   ├── api-docs/             # Embedded API docs view
│   │   │   ├── usage/                # Usage analytics
│   │   │   ├── settings/             # general, profile, ai, notifications, billing, security
│   │   │   └── forbidden/            # 403 page
│   │   ├── privacy/ & terms/         # Legal pages
│   │   └── error.tsx & not-found.tsx
│   ├── components/                   # ui/, layout/, chat/, documents/, security/, dashboard/
│   ├── lib/                          # api/, mock/, queries.ts, types.ts, validators/
│   └── stores/                       # Zustand UI & auth state
├── docker-compose.yml                # Local Qdrant service (bound to 127.0.0.1)
├── render.yaml                       # Render backend blueprint
├── vercel.json                       # Vercel frontend config
├── .env.local.example
├── .env.production.example
└── package.json
```

## Getting Started

### Prerequisites

- **Node.js 18.18+** and npm 9+
- **Python 3.12+** (or [`uv`](https://docs.astral.sh/uv/))
- Optional: Docker (for local Qdrant via `docker-compose.yml`)

### Installation

```bash
git clone https://github.com/vishvendravadla007/SecureRag.git
cd SecureRag
git checkout testing
npm install
```

### Configure environment

```bash
# Frontend (repo root)
cp .env.local.example .env.local

# Backend
cp backend/.env.example backend/.env
```

For a dependency-free local run (no Postgres or Docker required), set in `backend/.env`:

```bash
DATABASE_URL=sqlite+aiosqlite:///./securerag_dev.db
QDRANT_URL=:memory:
```

### Run locally

**Backend (port 8000):**

```bash
cd backend
python -m venv .venv
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
# macOS / Linux:      source .venv/bin/activate
pip install -r requirements-dev.txt
alembic upgrade head
python -m uvicorn app.main:app --reload --port 8000
```

**Optional local Qdrant (persistent):**

```bash
docker compose up -d qdrant
# Set QDRANT_URL=http://localhost:6333 in backend/.env
```

**Frontend (port 3000):**

```bash
# From repo root
npm run dev
```

Open [http://localhost:3000](http://localhost:3000) (frontend) and [http://localhost:8000/docs](http://localhost:8000/docs) (Swagger UI).

### Quality checks

```bash
# Frontend (repo root)
npm run lint
npm run typecheck
npm test
npm run build

# Backend (from backend/)
ruff check .
pytest
```

## API Reference

Interactive docs: [Swagger UI](http://localhost:8000/docs) · [ReDoc](http://localhost:8000/redoc) · [OpenAPI JSON](http://localhost:8000/openapi.json) *(local)* — or [Render Swagger UI](https://securerag-3sxo.onrender.com/docs) *(live)*.

Canonical prefix: `/api/v1` (`77` OpenAPI paths total). Routes are also mounted at root without `/api/v1` for compatibility with the Next.js client (hidden from OpenAPI).

Authentication uses `Authorization: Bearer <accessToken>` **or** HttpOnly cookies (`sr_access_token`, `sr_refresh_token`). Tenant context is derived server-side from memberships; `X-Tenant-Id` / `sr_tenant` hints are verified, never trusted blindly.

| Group | Endpoints |
| --- | --- |
| **Health** | `GET /health`, `GET /health/ready` |
| **Auth** | `POST /api/v1/auth/{register,signup,login,refresh,logout,change-password,forgot-password,reset-password,accept-invite}`, `GET /api/v1/auth/me`, `PATCH /api/v1/auth/profile`, `GET /api/v1/auth/oauth/{provider}`, `GET /api/v1/auth/oauth/{provider}/callback` |
| **Tenants** | `GET /api/v1/tenants`, `GET,PATCH /api/v1/tenants/current` |
| **Users** | `GET /api/v1/users`, `GET,PATCH,DELETE /api/v1/users/{user_id}`, `POST /api/v1/users/invite` |
| **Collections** | `GET,POST /api/v1/collections`, `GET,PATCH,DELETE /api/v1/collections/{collection_id}`, `POST /api/v1/collections/{collection_id}/documents` |
| **Documents** | `GET,POST /api/v1/documents`, `POST /api/v1/documents/upload`, `GET,PATCH,DELETE /api/v1/documents/{document_id}`, `POST .../content`, `GET .../download`, `GET .../pages`, `GET .../activity`, `GET,PUT .../permissions`, `POST .../grant-access`, `POST .../revoke-access`, `GET .../revocations` |
| **Chat & Streaming** | `GET,POST /api/v1/chat/conversations`, `GET,DELETE /api/v1/chat/conversations/{conversation_id}`, `POST .../messages`, `POST .../messages/stream` (SSE), `POST /api/v1/chat/messages/{message_id}/feedback` |
| **RELE** | `GET /api/v1/chat/messages/{message_id}/lineage`, `POST /api/v1/chat/messages/{message_id}/revalidate`, `GET /api/v1/revocations/events`, `POST /api/v1/revocations/events/process`, `POST /api/v1/revocations/events/{event_id}/retry` |
| **KBPDE** | `GET /api/v1/security/kb/overview`, `GET /api/v1/security/kb/documents/{document_id}`, `POST .../rescan`, `POST .../review`, `GET /api/v1/security/kb/conflicts`, `POST /api/v1/security/kb/conflicts/{conflict_id}/resolve` |
| **CLEVE** | `POST /api/v1/chat/messages/{message_id}/verify-claims`, `GET /api/v1/security/claims/overview` |
| **DDVE** | `GET /api/v1/security/deletions/overview`, `POST /api/v1/security/deletions/documents/{document_id}`, `GET .../jobs/{job_id}`, `GET .../jobs/{job_id}/report`, `POST .../jobs/{job_id}/retry`, `POST .../process-pending` |
| **CTILD** | `GET /api/v1/security/isolation/overview`, `POST /api/v1/security/isolation/self-check` |
| **Search** | `GET /api/v1/search`, `POST /api/v1/search/retrieve` |
| **Audit & Alerts** | `GET /api/v1/audit` (`OWNER`/`ADMIN`), `GET /api/v1/notifications` |
| **API Keys** | `GET,POST /api/v1/api-keys`, `POST /api/v1/api-keys/{key_id}/rotate`, `DELETE /api/v1/api-keys/{key_id}` |
| **Usage & Analytics** | `GET /api/v1/usage`, `GET /api/v1/analytics/{dashboard,usage,activity}` |
| **Settings** | `GET,PUT /api/v1/settings/{general,security,ai,notifications,billing}`, `GET /api/v1/settings/billing/invoices` |

Error responses use one consistent envelope:

```json
{
  "detail": "This invitation has already been accepted.",
  "error": { "code": "INVITE_ALREADY_ACCEPTED", "message": "This invitation has already been accepted." }
}
```

## Environment Variables

### Frontend (`.env.local` / Vercel)

| Variable | Default | Description |
| --- | --- | --- |
| `NEXT_PUBLIC_USE_MOCKS` | `false` | `true` enables the offline mock API layer; keep `false` for real backend calls |
| `NEXT_PUBLIC_API_URL` | `http://localhost:8000` | Base URL of the FastAPI backend (e.g. `https://securerag-3sxo.onrender.com`) |

### Backend (`backend/.env` / Render)

| Variable | Default | Description |
| --- | --- | --- |
| `APP_ENV` | `development` | `production` enforces `JWT_SECRET_KEY`, `DEBUG=false`, and explicit `CORS_ORIGINS` |
| `DATABASE_URL` | PostgreSQL URL | Auto-normalizes `postgres://` / `postgresql://` and Neon `-pooler` URLs for `asyncpg`; supports SQLite for local dev |
| `REDIS_URL` | *(empty)* | Optional Redis URL for RELE cache / rate limiting |
| `JWT_SECRET_KEY` | *(empty)* | Ephemeral in dev; **required** in production |
| `ACCESS_TOKEN_EXPIRE_MINUTES` / `REFRESH_TOKEN_EXPIRE_DAYS` | `30` / `14` | JWT lifetimes |
| `CORS_ORIGINS` | `http://localhost:3000` | Comma-separated explicit origins (wildcard `*` rejected in production) |
| `COOKIE_SECURE` / `COOKIE_SAMESITE` | `false` / `lax` | Use `true` and `none` for cross-site HTTPS deployments (e.g. Vercel → Render) |
| `FRONTEND_URL` | *(empty)* | Frontend origin used for OAuth / password-reset links |
| `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` / `GOOGLE_REDIRECT_URI` | *(empty)* | Optional Google OAuth (same pattern for `GITHUB_*`) |
| `SMTP_HOST` / `SMTP_PORT` / `SMTP_USERNAME` / `SMTP_PASSWORD` / `SMTP_FROM` | *(empty)* | Optional SMTP for password-reset emails (`SMTP_USE_TLS=true`) |
| `QDRANT_URL` / `QDRANT_API_KEY` / `QDRANT_COLLECTION` | *(empty)* / *(empty)* / `securerag` | Qdrant endpoint (`:memory:` for dev/tests) and shared collection |
| `EMBEDDING_PROVIDER` / `EMBEDDING_MODEL` / `EMBEDDING_DIM` | `hashing` / *(empty)* / `384` | `hashing` (offline default) or `fastembed` (optional semantic model; dim must match collection) |
| `RERANKER_PROVIDER` / `RERANKER_TOP_K` / `RERANKER_MAX_CANDIDATES` | `heuristic` / `5` / `40` | `heuristic` or `fastembed` cross-encoder (`render.yaml` sets `RERANKER_TOP_K=8`) |
| `RETRIEVAL_MODE` | `vector` | `vector` or `hybrid` (`render.yaml` sets `hybrid`) |
| `LLM_PROVIDER` / `LLM_MODEL` / `LLM_API_KEY` / `LLM_BASE_URL` / `LLM_TIMEOUT_SECONDS` | *(empty)* / *(empty)* / *(empty)* / OpenAI / `30` | OpenAI-compatible provider (`render.yaml` uses Groq: `https://api.groq.com/openai/v1`) |
| `STORAGE_PROVIDER` / `STORAGE_DIR` / `STORAGE_BUCKET` | `local` / `data/uploads` / *(empty)* | Local disk or private S3-compatible bucket (`STORAGE_ENDPOINT_URL`, `STORAGE_REGION`, `STORAGE_ACCESS_KEY_ID`, `STORAGE_SECRET_ACCESS_KEY`) |
| `MAX_UPLOAD_BYTES` / `INGESTION_TIMEOUT_SECONDS` | `10485760` / `90` | Upload cap (10 MiB) and inline ingestion timeout |
| `KBPDE_ENABLED` / `KBPDE_MEDIUM_RISK_THRESHOLD` / `KBPDE_HIGH_RISK_THRESHOLD` / `KBPDE_CRITICAL_RISK_THRESHOLD` | `true` / `20` / `50` / `80` | KBPDE toggle and risk bands (`KBPDE_NEAR_DUPLICATE_SIMILARITY=0.85`, `KBPDE_BURST_UPLOAD_THRESHOLD=6`) |
| `CLEVE_ENABLED` / `CLEVE_MAX_REGENERATIONS` / `CLEVE_SUPPORT_THRESHOLD` | `true` / `1` / `0.65` | CLEVE toggle, bounded regeneration cap, and support threshold |
| `DDVE_ENABLED` / `DDVE_MAX_RETRIES` | `true` / `5` | DDVE deletion verification toggle and retry limit |
| `CTILD_ENABLED` / `CTILD_ALERT_THRESHOLD` / `CTILD_ALERT_WINDOW_MINUTES` / `PLATFORM_ADMIN_EMAILS` | `true` / `3` / `15` / *(empty)* | CTILD anomaly alerting and optional platform-admin telemetry scope |

> Only `.env.local.example`, `.env.production.example`, and [`backend/.env.example`](./backend/.env.example) are committed. Never commit real `.env` files, API keys, OAuth secrets, or database URLs.

### Semantic embeddings & non-destructive migration

`EMBEDDING_PROVIDER=hashing` remains the default (zero extra RAM/downloads, compatible with Render Free tier). To switch to local semantic embeddings:

```bash
cd backend
pip install -r requirements-fastembed.txt
```

Set `EMBEDDING_PROVIDER=fastembed`, `EMBEDDING_MODEL=BAAI/bge-small-en-v1.5`, and `EMBEDDING_DIM=384`. Existing Qdrant collections are **never** recreated or modified in place; use [`backend/app/services/ingestion/embedding_migration.py`](./backend/app/services/ingestion/embedding_migration.py) (`build_embedding_migration_plan` → `reembed_document` → `validate_embedding_migration`) to migrate into a new collection and cut over manually after validation.

## Deployment (Render + Vercel + Neon + Qdrant Cloud)

Full step-by-step guides: [`docs/DEPLOYMENT.md`](./docs/DEPLOYMENT.md) and [`docs/VERCEL_DEPLOYMENT.md`](./docs/VERCEL_DEPLOYMENT.md).

- **Backend (`render.yaml`):** Python 3.12 Web Service on Render (`autoDeploy: false`, `COOKIE_SAMESITE=none`, `COOKIE_SECURE=true`, `RETRIEVAL_MODE=hybrid`, `RERANKER_TOP_K=8`, `EMBEDDING_PROVIDER=hashing`, `EMBEDDING_DIM=384`, Groq OpenAI-compatible LLM).
- **Database:** Neon PostgreSQL (`alembic upgrade head` currently at revision `0006_cleve_ddve_ctild`).
- **Vectors:** Qdrant Cloud (`384`-dim `COSINE` collection; keyword payload indexes including `revoked_user_ids` are created additively if missing).
- **Frontend (`vercel.json`):** Next.js 15 on Vercel with `NEXT_PUBLIC_API_URL` and `NEXT_PUBLIC_USE_MOCKS=false`. Keep `CORS_ORIGINS` on Render aligned with every active Vercel origin (production and any preview URL you use).
- **OAuth callback URLs:** Register `<backend-url>/api/v1/auth/oauth/google/callback` (and `http://localhost:8000/api/v1/auth/oauth/google/callback` for local dev) in Google Cloud Console when enabling Google Sign-In.

## Development Workflow

```text
main     ──●              stable releases
            \
testing  ───●──●──●      active development & deployed preview/backend
                 \
               (PR)       review → merge → main
```

1. Branch from **`testing`** (do not push experimental changes directly to `main`).
2. Run frontend gates (`npm run lint && npm run typecheck && npm test && npm run build`) and backend gates (`cd backend && ruff check . && pytest`).
3. Open a pull request into `testing`; promote `testing` → `main` after review.

## Known Limitations

- **Default embeddings are deterministic hashing (`384`-dim).** Good for zero-cost / low-RAM deployments (e.g., Render Free 512 MB), but less semantically accurate than dense neural embeddings (`EMBEDDING_PROVIDER=fastembed`).
- **Render Free tier cold starts & memory limits.** Idle instances spin down and take ~30–60s to wake; very large PDFs run inline with `INGESTION_TIMEOUT_SECONDS=90` instead of a dedicated background worker queue.
- **No `redis` required, but in-memory caching does not persist** across restarts when `REDIS_URL` is empty.
- **Embedding migration is manual/library-level** (no CLI runner or background migration worker yet).
- **Heuristic verification scores are not calibrated probabilities.** KBPDE risk/trust scores and CLEVE entailment scores are transparent rule/lexical indicators designed to surface evidence for human review.
- **Optional OAuth/SMTP require external credentials** to send emails or complete Google/GitHub sign-in.
- **Automated browser E2E suite is not configured in CI** (frontend uses ESLint, `tsc`, Vitest, and `next build`).

## License

This project is licensed under the [MIT License](LICENSE).

---

<div align="center">
<sub>Built for teams that need answers they can verify — and audits that prove them.</sub>
</div>
