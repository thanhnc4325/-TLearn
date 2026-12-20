# TLearn

TLearn is an AI-assisted language learning platform built with **Next.js** (frontend), **FastAPI** (backend API), **PostgreSQL + pgvector**, **Redis + ARQ** (background workers), **Ollama** (local LLM & embeddings), and **Vosk** (local speech-to-text).

> **Status notice:** This repository contains the cleaned development source code of TLearn. It is **not** declared production-ready. Cloud deployment hardening, external email delivery, legal/consent policy sign-off, and final production load/security verification remain outside the scope of this release.

> **Tóm tắt tiếng Việt:** Đây là mã nguồn phát triển đã được làm sạch của nền tảng học ngoại ngữ tích hợp AI **TLearn** (không chứa `.env`, secrets, dữ liệu học viên, audio người dùng, bản backup, ảnh chụp nội bộ hay lịch sử Git nội bộ). Các mô hình AI (`Ollama`, `Vosk`) **không** được đóng gói trong repo và cần được tải riêng theo hướng dẫn bên dưới.

---

## 1. Project Overview

TLearn supports role-based learning workflows for **Students**, **Teachers**, and **Administrators**:

- Course browsing, slide-based lessons (PDF/PPTX ingestion), and lesson progress tracking.
- AI Tutor chat with lesson-grounded Retrieval-Augmented Generation (RAG) and citations.
- Speaking practice (read-aloud sentences and open-ended topic questions), client-side browser sample pronunciation (`Web Speech API`), audio submission, Vosk transcription, and rubric-based AI evaluation.
- Unified speaking review workflow (AI result → designated Teacher review → Admin decision).
- Writing assignment grading using local LLM evaluation.
- Consent management, least-privilege database role scripts, account deletion protection, and append-only audit trails.
- Admin AI Center pages for model lifecycle governance, datasets, evaluations, and limits (feature-flag gated).

---

## 2. Main Features

| Area | Included in this source release | Default / Gate |
|---|---|---|
| Auth & Roles | JWT auth (PyJWT HS256), Argon2 password hashing (`pwdlib`), Student/Teacher/Admin RBAC | Enabled |
| Courses & Lessons | Course management, lesson viewer, slide ingestion & embeddings | Enabled |
| AI Tutor (RAG) | Streaming SSE chat over indexed lesson chunks via Ollama (`qwen3:8b`, `mxbai-embed-large`) | Requires local Ollama |
| Speaking Practice | Browser audio recording, read-aloud reference UX with browser TTS (`Web Speech API`), Vosk STT, AI scoring | Requires Vosk model & Ollama |
| Speaking Review | Student progress view, Teacher review queue, Admin decision inbox | Enabled (see routing migrations) |
| Writing Grading | Rubric evaluation via Ollama | Requires local Ollama |
| Pronunciation Scoring (Experimental) | Optional CPU ML stack (`torch`/`torchaudio`/`transformers`/`phonemizer`) | **OFF by default** (`INSTALL_PRONUNCIATION=false`, `SPEECH_PRONUNCIATION_ENABLED=false`) |
| AI Center / Training Data / Model Registry | APIs, UI pages, governance models & runners | Feature-flag gated (see `.env.example` / `backend/app/core/config.py`) |
| Cloud LLM Providers (OpenAI / Gemini) | Dormant legacy provider modules kept for compatibility/tests | **Unused by default** (leave API keys empty) |

---

## 3. Architecture

```text
Browser (Student / Teacher / Admin)
        │
        ▼
Next.js Frontend (port 3000 / configurable)
        │  HTTP / SSE (/api/v1/*)
        ▼
FastAPI Backend API (127.0.0.1:8000) ──► PostgreSQL 16 + pgvector (127.0.0.1:5432)
        │                            ──► Redis 7 (127.0.0.1:6379)
        │                            ──► Ollama (host :11434, local LLM & embeddings)
        ▼
ARQ Worker (background jobs)         ──► Vosk STT model (read-only volume /app/vosk-model)
                                     ──► ffmpeg / espeak-ng (external subprocesses)
                                     ──► Optional host GPU temperature monitor (:11435)
```

---

## 4. Technology Stack

- **Frontend:** Next.js `16.4.6`, React `19.2.8`, TypeScript `5`, Tailwind CSS `4`, Radix UI, TanStack Query, Zustand, Recharts, `react-markdown`.
- **Backend:** Python `>=3.11,<3.13`, FastAPI, SQLAlchemy 2 (async), `asyncpg`, Alembic, Pydantic v2, PyJWT, `pwdlib[argon2]`, `httpx`, `sse-starlette`, `pymupdf`, `python-pptx`, `tiktoken`.
- **Data & Queue:** PostgreSQL 16 (`pgvector/pgvector:pg16`), Redis 7 (`redis:7-alpine`), ARQ.
- **AI & Audio (self-hosted):** Ollama (`qwen3:8b`, `mxbai-embed-large`), Vosk (`vosk-model-small-en-us-0.15`), `ffmpeg`, `espeak-ng` (invoked as external subprocesses).
- **Testing:** `pytest`, `pytest-asyncio`, `ruff`, `mypy`, ESLint, TypeScript `tsc`, Node built-in test runner (`node --test`).

---

## 5. Repository Structure

```text
.
├── backend/
│   ├── alembic/                  # Database migrations, preflight helpers & manifests
│   ├── app/
│   │   ├── api/v1/               # FastAPI routers
│   │   ├── core/                 # Settings, auth deps, rate limiting, security helpers
│   │   ├── db/                   # SQLAlchemy session, dev-only seeder, importers
│   │   ├── middleware/           # Security headers & request middleware
│   │   ├── models/               # SQLAlchemy ORM models
│   │   ├── schemas/              # Pydantic request/response schemas
│   │   ├── services/             # Business logic, AI/RAG, speaking, review, training data
│   │   └── workers/              # ARQ worker settings & background tasks
│   ├── db_roles/                 # Least-privilege PostgreSQL role & verification SQL scripts
│   ├── scripts/                  # Vosk model downloader & host GPU temperature monitor
│   ├── tests/                    # Unit and integration tests
│   ├── uploads/                  # Empty placeholder (.gitkeep); runtime uploads are gitignored
│   ├── Dockerfile
│   ├── Dockerfile.runtime
│   ├── alembic.ini
│   └── pyproject.toml
├── frontend/
│   ├── public/brand/             # Brand SVG assets
│   ├── src/
│   │   ├── app/                  # Next.js App Router pages (public, student, teacher, admin)
│   │   ├── components/           # Shared UI, layout, brand, consent components
│   │   ├── features/             # Speaking, speaking-review, lesson-viewer, AI chat, training-data
│   │   ├── lib/                  # Utilities & unit tests (*.test.mts)
│   │   ├── services/             # Typed API client wrappers
│   │   ├── stores/               # Zustand stores
│   │   └── types/                # TypeScript domain types
│   ├── tests/                    # Frontend verification tests (*.test.mjs)
│   ├── next.config.ts
│   ├── package.json
│   └── tsconfig.json
├── scripts/
│   ├── backup_tlearn.sh          # Read-only Docker backup helper
│   ├── gen_env_secrets.sh        # CSPRNG env secret generator (never prints values)
│   ├── migration_preflight.sh    # Pre-migration safety checks
│   └── secret_scan.py            # Non-disclosing secret scanner
├── docker-compose.yml            # Local stack (postgres, redis, api, worker)
├── docker-compose.dev-roles.yml  # Optional least-privilege DB role override (tl_app)
├── .env.example                  # Environment variable template (no secrets)
├── .gitleaks.toml                # Gitleaks rules for secret scanning
└── README.md
```

---

## 6. Prerequisites

- **Docker & Docker Compose** (for PostgreSQL, Redis, API, and Worker containers)
- **Node.js 20+** and **npm** (for frontend development/build; tested locally with Node 24)
- **Python 3.11 or 3.12** (if running backend/tests outside Docker; note `backend/pyproject.toml` pins `>=3.11,<3.13`)
- **Ollama** running on the host (or reachable via `OLLAMA_CHAT_BASE_URL`) with required models pulled
- **GPU (optional but recommended):** local LLM latency depends on GPU VRAM/compute; see `OLLAMA_CHAT_MAX_CONCURRENT` and `backend/scripts/gpu_temperature_monitor.py`

---

## 7. Installation

```bash
git clone https://github.com/thanhnc4325/-TLearn.git
cd -TLearn
cp .env.example .env
```

> Never commit `.env` or any real credential. Use strong random values for `POSTGRES_PASSWORD` and `JWT_SECRET_KEY`.

You can generate a strong secret file (without printing values) using:

```bash
bash scripts/gen_env_secrets.sh .env.generated JWT_SECRET_KEY POSTGRES_PASSWORD
```

Then copy those values into your local `.env` and remove `.env.generated` once configured.

---

## 8. Environment Configuration

Key variables in `.env.example`:

| Variable | Purpose | Notes |
|---|---|---|
| `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_PORT`, `POSTGRES_HOST` | PostgreSQL connection | Set a strong password |
| `REDIS_HOST`, `REDIS_PORT` | Redis connection | Used by ARQ & rate limiting |
| `JWT_SECRET_KEY`, `JWT_ALGORITHM` | JWT signing | Generate a 64-char hex secret |
| `OLLAMA_CHAT_BASE_URL`, `OLLAMA_CHAT_MODEL` | Local LLM endpoint & model | Default `qwen3:8b` |
| `OLLAMA_CHAT_MAX_CONCURRENT`, `OLLAMA_CHAT_MAX_QUEUED`, `OLLAMA_CHAT_QUEUE_WAIT_SECONDS` | Ollama concurrency guard | Tune for your GPU |
| `VOSK_MODEL_PATH` | Path to Vosk model directory | Container uses `/app/vosk-model` |
| `SPEECH_PRONUNCIATION_ENABLED` | Optional pronunciation scoring prototype | Keep `false` unless explicitly installed |
| `OPENAI_API_KEY`, `GEMINI_API_KEY` | Dormant legacy fallback providers | Leave empty; not required |
| `CORS_ORIGINS` | Allowed frontend origins | Set to your frontend URL |
| `ENVIRONMENT` | `development` / `test` / `production` | Controls dev-only guards (e.g. mail outbox & seeder) |

**What you must provide separately:**
- Speaking content CSV catalog (`./data/speakup` mounted read-only into `api`; not included in this repository).
- Local Ollama models (`qwen3:8b`, `mxbai-embed-large`).
- Vosk STT model (`vosk-model-small-en-us-0.15`).
- Transactional email provider if deploying beyond local development (`MAIL_TRANSPORT=local_outbox` is development/test only).

---

## 9. PostgreSQL and pgvector Setup

Start PostgreSQL (with `pgvector`) and Redis via Docker Compose:

```bash
docker compose up -d postgres redis
```

Apply Alembic migrations from the `api` container (or a configured Python 3.11/3.12 venv):

```bash
docker compose run --rm api alembic upgrade head
```

### Optional least-privilege database roles

`backend/db_roles/` contains SQL scripts (`10_create_roles.sql`, `20_ownership_and_schema.sql`, `30_privilege_policy.sql`, `40_verify_privileges.sql`) and example env files (`backend/db_roles/env/*.example`) to separate `tl_owner`, `tl_migrator`, and `tl_app`. Review `backend/db_roles/README.md` before applying them.

### Optional development-only seed accounts

`backend/app/db/seed.py` **refuses to run outside `ENVIRONMENT=development` or `test`**, contains **no hardcoded passwords**, and never prints passwords:

```bash
SEED_STUDENT_PASSWORD="your-dev-password-1" \
SEED_TEACHER_PASSWORD="your-dev-password-2" \
SEED_ADMIN_PASSWORD="your-dev-password-3" \
docker compose exec api python -m app.db.seed
```

Created demo emails are synthetic (`student.demo@example.com`, `teacher.demo@example.com`, `admin.demo@example.com`).

---

## 10. Redis Setup

Redis is started by `docker compose up -d redis` (`redis:7-alpine`, AOF enabled, bound to `127.0.0.1:${REDIS_PORT}`). No manual setup is needed for local development.

---

## 11. Ollama Setup

1. Install [Ollama](https://ollama.com/) on your host machine.
2. Pull the models referenced by the codebase:

```bash
ollama pull qwen3:8b
ollama pull mxbai-embed-large
```

3. Ensure Ollama is listening and reachable from containers at `OLLAMA_CHAT_BASE_URL` (default `http://host.docker.internal:11434`).

*Model weights are downloaded directly from Ollama and are not included in this repository. Review each model's license before commercial or redistributed use.*

---

## 12. Vosk Setup

Download the English speech-to-text model (`vosk-model-small-en-us-0.15`, ~40 MB, Apache-2.0) into the Docker volume using the included helper script:

```bash
docker compose run --rm -v tlearn_vosk_models:/app/vosk-model worker \
    python scripts/download_vosk_model.py
```

*Model weights are never committed to Git. Verify model terms at [alphacephei.com/vosk/models](https://alphacephei.com/vosk/models).*

---

## 13. Frontend Startup

```bash
cd frontend
npm ci
NEXT_PUBLIC_API_BASE_URL=http://localhost:8000/api/v1 npm run dev
```

For a production-like build check:

```bash
cd frontend
npx tsc --noEmit
npm run lint
npm run build
```

---

## 14. Backend Startup

With PostgreSQL, Redis, and Ollama running:

```bash
docker compose up -d --build api
```

API binds to `127.0.0.1:8000` (health check: `GET /health`).

---

## 15. Worker Startup

After downloading the Vosk model:

```bash
docker compose up -d --build worker
```

The worker runs `arq app.workers.worker.WorkerSettings`. Keep `INSTALL_PRONUNCIATION=false` unless you explicitly opt into the experimental pronunciation-scoring extra (`backend/pyproject.toml`).

### Optional host GPU temperature monitor

Containers cannot invoke `nvidia-smi` directly. On hosts with an NVIDIA GPU, you can optionally run the loopback-only monitor:

```bash
python backend/scripts/gpu_temperature_monitor.py
```

It binds to `127.0.0.1:11435` and is read-only.

---

## 16. Test Execution

### Frontend

```bash
cd frontend
npx tsc --noEmit
npm run lint
npm run build
node --test src/lib/*.test.mts tests/*.test.mjs
```

### Backend

Run unit tests (inside a Python 3.11/3.12 environment or the `api` container):

```bash
cd backend
pytest tests/unit
```

PostgreSQL integration tests (`tests/integration/*_pg.py`) require a dedicated **scratch** PostgreSQL database (never run them against live/shared data).

### Configuration & secret checks

```bash
docker compose config
python scripts/secret_scan.py --generic --root .
```

---

## 17. Troubleshooting

- **Ollama unreachable from Docker:** Check that Ollama is running on the host and `OLLAMA_CHAT_BASE_URL` matches (`host.docker.internal:11434` on Docker Desktop; host IP or `extra_hosts` on Linux).
- **Speaking transcription fails:** Confirm the `tlearn_vosk_models` volume is populated (`scripts/download_vosk_model.py`) and `ffmpeg` is present in the worker image.
- **Browser sample pronunciation unavailable:** The read-aloud "Listen" button uses the browser/OS `Web Speech API` (`en-US`/`en-GB`). If no English voice is installed on the device, recording and submission continue to work normally without TTS.
- **Migrations conflict or missing `pgvector`:** Confirm the PostgreSQL container uses `pgvector/pgvector:pg16` and run `alembic upgrade head` against an empty database.
- **Slow first AI Tutor / Scoring response:** Local LLM cold-starts can take 10–70s on consumer GPUs while loading `qwen3:8b` into VRAM. Keep `OLLAMA_CHAT_MAX_CONCURRENT=1` on single-GPU hosts to avoid queueing timeouts.

---

## 18. Security Notes

- **Secrets:** No `.env`, API keys, tokens, database passwords, or private keys are included in this repository. All real secrets must be supplied at runtime via untracked `.env` or a secret manager.
- **Local-only ports:** `docker-compose.yml` binds PostgreSQL, Redis, and the API to `127.0.0.1` only.
- **Subprocess license boundary:** `espeak-ng` (GPL-3.0) and `ffmpeg` are invoked strictly as external OS subprocesses inside the backend container, never imported as Python libraries.
- **Protected-account identifiers in migrations:** Earlier migrations (`g5d0b2c4e6f8`, `h6e1c3d5f7a9`, `i7f2d4e6a8b0`) and `backend/app/core/account_protection.py` pin synthetic app-domain strings (`admin@tlearn.edu.vn`, `student@tlearn.edu.vn`, `teacher@tlearn.com`, `thanh@tlearn.com`) as deletion-protection constants. They carry no passwords and are not personal email addresses.
- **Dormant legacy providers:** OpenAI and Gemini provider files exist for historical compatibility/unit tests only; no active production path calls them when keys are empty.
- **Experimental pronunciation extra:** `INSTALL_PRONUNCIATION=true` pulls older ML pins (`transformers<5.0`, `torch<2.6`) that may carry unresolved dependency advisories; it is disabled by default.
- **Production checklist:** Configure HTTPS/reverse proxy, real transactional email delivery, secret management, centralized logging, backups, and legal/privacy review before exposing this application publicly.

---

## 19. Known Limitations

- **Not production-verified:** Published as a cleaned development source snapshot.
- **External assets omitted:** SpeakUp catalog CSVs, sample audio, Ollama model weights, Vosk model binaries, internal evaluation evidence, screenshots, and deployment tunnels are excluded.
- **Email delivery:** `MAIL_TRANSPORT=local_outbox` writes password-reset emails to disk for development/testing only and is rejected outside `development`/`test`.
- **Single-GPU AI throughput:** Local Ollama serializes generation; concurrent users share one queue.
- **Feature-flagged modules:** Several AI Center / Training Data / Model Registry workflows default to disabled or require additional governance configuration and migrations.
- **Real-device testing:** Client-side TTS (`Web Speech API`) and microphone capture vary across browsers and operating systems; online browser voices may send only the displayed sample sentence text to the browser vendor's speech service.

---

## 20. License Status

**No repository-wide open-source license file (`LICENSE`) is currently included.** Until the repository owner explicitly chooses and adds a license, all rights to the TLearn source code remain reserved by the owner.

Third-party dependencies and separately downloaded models retain their own respective licenses:

- Application dependencies: see `backend/pyproject.toml` and `frontend/package.json` / `frontend/package-lock.json`.
- `espeak-ng` (invoked as external subprocess in Docker image): GPL-3.0.
- `ffmpeg` (invoked as external subprocess in Docker image): LGPL/GPL depending on Debian build.
- `vosk-model-small-en-us-0.15` (downloaded separately): Apache-2.0.
- Ollama models (`qwen3:8b`, `mxbai-embed-large`, downloaded separately): verify upstream model cards and licenses before redistribution or commercial use.
