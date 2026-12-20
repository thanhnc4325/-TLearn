from functools import lru_cache
from pathlib import Path

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# repo-root .env — one source of truth shared with docker-compose.yml
ROOT_ENV_FILE = Path(__file__).resolve().parents[3] / ".env"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(ROOT_ENV_FILE),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    environment: str = "development"

    # Postgres (also used by docker-compose to provision the container)
    postgres_db: str = "tlearn"
    postgres_user: str = "tlearn"
    postgres_password: str = "tlearn"
    postgres_port: int = 5432
    postgres_host: str = "localhost"

    database_url: str | None = None

    # Redis
    redis_port: int = 6379
    redis_host: str = "localhost"
    redis_url: str | None = None

    # JWT / auth
    jwt_secret_key: str = "change-me-in-env"
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 60
    refresh_token_expire_days: int = 14

    # OpenAI — NOT used by any production call site, as of the local-AI
    # provider audit (2026-10-28) AND the 2026-10-28 provider-hardening
    # round that followed it. `openai_embedding_provider.py` is kept in the
    # codebase as a dormant/legacy module (never deleted, per the audit's
    # own no-data-loss constraint) — slide ingestion
    # (`ingestion_service.process_slide_deck()`) embeds exclusively via
    # Ollama. The provider-hardening round removed the *silent default*
    # that previously let `rag_service.retrieve_relevant_chunks()`/
    # `embed_and_store_page_chunks()` construct this provider on their own
    # if a caller omitted `provider` — both now require it explicitly, so
    # this module is only ever reachable by a caller that deliberately
    # imports and passes it. Leave `openai_api_key` empty unless something
    # explicitly, deliberately reverts to this provider; no production flow
    # requires it or spends OpenAI credits.
    openai_api_key: str = ""
    openai_embedding_model: str = "text-embedding-3-small"

    # Gemini — NOT used by any production call site either, as of the same
    # audit and the same 2026-10-28 provider-hardening round. Before that
    # round, `gemini_chat_provider.py` was the *default* parameter of
    # `grading_service.grade_writing()`, `speaking_evaluation_service.
    # evaluate_speaking()`, and `chat_service.send_chat_message()` — all
    # three production call sites (`assignment_service.submit_writing`,
    # `speaking/pipeline.py`, `api/v1/chat.py`) already overrode that
    # default with the local Ollama chat provider, but the default itself
    # meant a future caller that forgot to override it would have silently
    # incurred real Gemini billing. All three functions now require their
    # provider argument explicitly — omitting it raises `TypeError`
    # immediately instead. Leave `gemini_api_key` empty unless something
    # explicitly, deliberately reverts to this provider.
    gemini_api_key: str = ""
    gemini_chat_model: str = "gemini-3.8-flash"

    # Ollama — the local provider for every AI task in production: AI
    # Tutor chat generation AND retrieval (chat.py always passes
    # get_ollama_chat_provider()/get_ollama_retrieval_identity()), Writing
    # grading (assignment_service.submit_writing), Speaking evaluation
    # (speaking/pipeline.py), and slide ingestion embeddings
    # (ingestion_service.process_slide_deck, via
    # ollama_embedding_provider.py's mxbai-embed-large, 1024-dim —
    # ollama_embedding_model/base URL are intentionally hardcoded in that
    # module, not settings-driven, see its own docstring). No remaining
    # production path depends on OpenAI or Gemini API credits.
    ollama_chat_base_url: str = "http://host.docker.internal:11434"
    ollama_chat_model: str = "qwen3:8b"
    # How long Ollama keeps the model in GPU memory after a chat/scoring request (Ollama's own default is 5 minutes, after which the next request pays a 10-70 s load inside its 60 s
    # budget). Empty string = do not send the field.
    ollama_chat_keep_alive: str = "30m"

    # Ollama chat concurrency limiter (AI_PROVIDER_DEPENDENCY_AUDIT.md §10-§13):
    # measured real timeouts at 15 concurrent chat requests on this host's
    # single RTX 2060 (5/15 requests exceeded the 60s DEFAULT_TIMEOUT_SECONDS;
    # GPU at 96% util/81°C). §12's combined-load test then proved a PER-PROCESS
    # limiter alone is insufficient (2/3 real Speaking submissions still hit
    # the raw 60s timeout when `api` and `worker` were both loaded at once) —
    # §13 moved enforcement to Redis (`redis_concurrency_limiter.py`) so this
    # is now a single TOTAL budget shared across every process (AI Tutor chat
    # + Writing grading in `api`, Speaking evaluation in `worker`), not a
    # per-process one. `concurrency_limiter.py`'s in-memory limiter is kept in
    # the codebase (dormant, used only when a caller constructs
    # `OllamaChatProvider` directly without passing `limiter=`, e.g. every
    # existing test) but is no longer what `get_ollama_chat_provider()`
    # constructs in production.
    #
    # 2026-12-16: 5 -> 1. The host's Ollama runs ONE generation at a time (measured: three simultaneous requests finished one after another), so a budget of 5 only moved the queue into Ollama, where the
    # waiting already consumed the 60 s request timeout. With 1 there is provably never more than one AI request on the GPU, and the timeout starts when the request really runs.
    ollama_chat_max_concurrent: int = 1
    # Additional callers beyond max_concurrent that may wait in the queue
    # (now a system-wide queue, not per-process) before being rejected
    # outright (fail-fast, no wait at all) with
    # ConcurrencyLimitExceededError -> OllamaChatError -> 503. Never
    # unbounded.
    ollama_chat_max_queued: int = 10
    # Per-queued-caller max wait for a free slot before giving up with the
    # same ConcurrencyLimitExceededError -> 503 path. Separate budget from
    # DEFAULT_TIMEOUT_SECONDS (the actual Ollama HTTP call's own timeout,
    # unchanged at 60s) — this only bounds time spent waiting IN QUEUE. Also
    # doubles as the Redis-backed waiting ticket's own TTL (see
    # redis_concurrency_limiter.py) — no client-side deadline tracking.
    ollama_chat_queue_wait_seconds: float = 60.0      # one scoring takes 15-25 s
    # Host-side, loopback-only temperature monitor (backend/scripts/gpu_temperature_monitor.py); the limits themselves are constants in services/ai/gpu_guard.py
    gpu_monitor_url: str = "http://host.docker.internal:11435/"

    # Redis-backed semaphore internals (§13) — sane defaults, rarely need
    # tuning. `ollama_redis_semaphore_name` is the Redis key namespace for
    # the shared budget; change it only if you deliberately want a second,
    # independent budget (e.g. for A/B testing a different limit) rather
    # than the one all of Chat/Writing/Speaking share today.
    ollama_redis_semaphore_name: str = "ollama_chat"
    # How long an active slot's lease lasts without renewal before it
    # self-expires and is reclaimed by someone else — deliberately much
    # shorter than the 60s Ollama HTTP timeout, so a process that dies
    # mid-request doesn't hold a slot hostage for up to 60+s.
    ollama_semaphore_lease_seconds: float = 15.0
    # How often a background task extends the lease while the real Ollama
    # call is still genuinely in flight. Must be < lease_seconds (enforced
    # at construction) — 1/3 of the lease is the chosen margin.
    ollama_semaphore_renew_interval_seconds: float = 5.0
    # How often a queued caller polls Redis to check if a slot has freed up.
    ollama_semaphore_poll_interval_seconds: float = 0.2

    # Uploads
    upload_dir: str = "./uploads"
    max_upload_size_mb: int = 25

    # Speaking (Vosk STT + Gemini evaluation) — worker-only, see workers/tasks.py
    vosk_model_path: str = "/app/vosk-model"
    max_audio_upload_size_mb: int = 15
    # Round 10: upload-time audio validation bounds (see services/speaking/audio_validation.py). The worker's arq job
    # limit is 300 s, so a single recording longer than that could never be processed anyway.
    audio_min_duration_seconds: float = 0.3
    audio_max_duration_seconds: float = 300.0

    # LOCAL-SPEAKUP-P0-FIX: audio-level silence check, run before Vosk (see
    # audio_processing.py::validate_normalized_audio). RMS is normalized to
    # [0, 1] by the 16-bit PCM full-scale value. Calibrated against two
    # real, measured fixtures (not guessed): a genuinely silent 2s clip
    # (ffmpeg anullsrc) measured at rms=0.0 exactly, and a deliberately
    # quiet pink-noise clip (ffmpeg anoisesrc, volume=0.02) measured at
    # rms≈0.00374 — meant to represent a soft-but-real signal, not an
    # actual human voice sample (none was available to calibrate against
    # directly). 0.0005 sits comfortably above true digital silence and
    # ~7x below that quiet-noise measurement, so a real recording with any
    # meaningful signal should clear it; a provisional starting point, same
    # spirit as MIN_TRANSCRIPT_WORD_COUNT in speaking/pipeline.py — expected
    # to be revisited once real learner audio is available to tune against.
    speaking_silence_rms_threshold: float = 0.0005

    # Speaking content catalog (SpeakUp CSV import) — read-only at runtime,
    # only ever read by the one-off importer script
    # (app/db/import_speaking_content.py), never by request-handling code.
    speaking_content_data_dir: str = "./data/speakup"

    # Pronunciation scoring — EXPERIMENTAL prototype, feature-flagged, OFF by
    # default (LOCAL-PRONUNCIATION-PROTOTYPE). When False, the worker's main
    # Vosk+LLM Speaking pipeline behaves byte-for-byte as before this
    # feature existed — see services/speaking/pipeline.py. When True, a
    # worker process must also have the optional `pronunciation` dependency
    # group installed (torch/torchaudio/transformers/phonemizer — see
    # pyproject.toml's `[project.optional-dependencies]`); if it isn't, the
    # scoring stage logs and skips itself rather than crashing the task
    # (see services/speaking/pronunciation/service.py).
    speech_pronunciation_enabled: bool = False
    # Exact Word Matching (50) + AI rubric (50) scoring for Speaking submissions that have a reference sentence. OFF by default: every submission keeps the previous 100-point rubric scoring.
    speaking_exact_match_scoring_enabled: bool = False
    # Automatic hand-over of a scored Student recording to Teacher review (needs the participation migration, an approved student policy, an adult attestation and the student's own standing
    # participation). OFF by default: nothing is ever offered for training unless this is switched on AND every consent / eligibility check passes.
    training_auto_submission_enabled: bool = False
    # Final acceptance: operational recovery services (app/services/speaking/recovery.py). Both are OFF by default and NOT scheduled by this repository (a cron entry / one-off
    # command is a deployment decision). Without the flag only the read-only dry run works.
    speaking_run_reaper_enabled: bool = False
    speaking_run_reaper_min_age_seconds: int = 1800     # a re-score is synchronous inside one API request: nothing legitimate stays in_progress this long (floor 600 is enforced in code)
    training_reconciliation_enabled: bool = False
    # F-4 (owner decision): a submission stuck in PROCESSING for 15 minutes with no live worker lease is marked FAILED (no quota refund; the student may submit again). OFF by default, NOT scheduled
    # unless this flag is on at worker start-up. The timeout has a hard floor of 900 s in code.
    speaking_processing_reaper_enabled: bool = False
    speaking_processing_timeout_seconds: int = 900
    training_reconciliation_lookback_hours: int = 24         # scheduled reconciliation window (hard cap 7 days in code)
    recovery_sweep_interval_minutes: int = 5                 # only used when at least one recovery flag is ON at worker start-up
    speech_pronunciation_model: str = "facebook/wav2vec2-lv-60-espeak-cv-ft"
    # Pinned to the exact commit SHA of the `refs/pr/4` safetensors-conversion
    # PR (still unmerged upstream as of Stage 1 — see
    # SPEAKING_STAGE1_FEASIBILITY_REPORT.md §2/§7), not the mutable PR ref
    # itself: Stage 1 measured the mutable ref re-resolving over the network
    # on every process start (~45s), while pinning the commit avoids that.
    speech_pronunciation_model_revision: str = "0c380a877907192512147c466ead03055f200cad"
    speech_pronunciation_device: str = "cpu"
    speech_alignment_device: str = "cpu"

    # AI usage / cost control
    max_ai_requests_per_day_per_user: int = 50
    # Round 17: the quota day boundary, stated explicitly (it used to be the container's local date, which is UTC in the
    # project images). "UTC" keeps exactly that behaviour; another IANA name (e.g. Asia/Ho_Chi_Minh) is an owner decision.
    ai_quota_timezone: str = "UTC"

    # Feature flags. The Model Registry admin API needs the (unapproved) registry migration chain;
    # it stays OFF until that is applied -- with the flag off its routes do not exist.
    model_registry_api_enabled: bool = False
    # Admin AI Center API (datasets, training jobs, evaluations, model approval, serving view). Needs migration n5j0f2h4c6e8 and the registry chain; OFF by default.
    ai_center_api_enabled: bool = False
    # Training-data HTTP API (external imports, teacher tasks, review, consent, datasets). Needs the
    # unapplied migration chain; OFF until it is applied -- with the flag off the routes do not exist.
    training_data_api_enabled: bool = False
    # Plan A: STUDENT accounts must hold BOTH login consents (migration s1o5k7m9h1j3). OFF = no enforcement (the table need not exist).
    consent_enforcement_enabled: bool = False
    # Round 14 owner decision D: adult verification is limited to consenting adult TEACHER/STAFF accounts. A Student account can be marked `adult` only when the owner separately
    # enables this (default OFF). Revocations (`minor` / `unknown`) are always allowed. Enforced again by the database trigger (session setting tlearn.allow_student_adult).
    adult_verification_student_accounts_enabled: bool = False
    # SCRATCH TESTS ONLY: accept the method `synthetic_test_only` for a synthetic account. Never set on Dev/production (database trigger: tlearn.allow_synthetic_adult).
    adult_verification_allow_synthetic: bool = False
    # Round 7: synthetic gold-label workflow (migration t2p6l8n0i2k4). Developer-made TTS recordings only; OFF until that migration is applied.
    synthetic_gold_enabled: bool = False
    # D9 track (Round 11): server-timed live capture sessions. OFF by default. Turning it on does NOT open D9: training_student_capture_time() stays NULL until the owner approves the swap.
    capture_v2_enabled: bool = False
    # Admin account deletion (owner decisions D1-D6, 2026-12-07). Needs migration g5d0b2c4e6f8 + db_roles 10/20/30. OFF by default: with the flag off the
    # endpoints answer 404 `feature_disabled` and the Admin UI hides "Xóa". Turning it on anywhere needs a separate owner approval (D5/D6).
    admin_account_deletion_enabled: bool = False
    # Consent can only be GRANTED when this equals consent_policy.POLICY_VERSION (owner approves the text).
    training_consent_policy_approved_version: str | None = None

    # CORS
    cors_origins: str = "http://localhost:3000"

    # Auth rate limiting (Production Round 2). Fixed windows; per-email is the
    # brute-force guard, per-IP is a generous backstop (see rate_limit.client_ip).
    auth_login_window_seconds: int = 900
    auth_login_max_per_email: int = 10
    auth_login_max_per_ip: int = 100
    auth_sensitive_window_seconds: int = 3600
    auth_register_max_per_ip: int = 20
    auth_forgot_max_per_email: int = 5
    auth_forgot_max_per_ip: int = 30
    auth_reset_max_per_ip: int = 20

    # Round 17: password-reset mail. No e-mail provider is configured (choosing one and its credentials is the owner's decision), so
    # the only transports are "disabled" (nothing is sent; the reset request is still accepted and audited) and "local_outbox" (writes
    # the message to MAIL_OUTBOX_DIR as a file; development/test only, refused otherwise). Real e-mail is never sent by this code.
    mail_transport: str = "disabled"
    mail_outbox_dir: str = "./mail_outbox"
    mail_from: str = "TLearn <no-reply@tlearn.invalid>"
    frontend_base_url: str = "http://localhost:3100"
    password_reset_token_minutes: int = 30
    # Round 17 closure (R17-D01): forgot-password answers no faster than this, so the extra work done for an existing account
    # (token row, audit, mail hand-off) is not visible in the response time. 0 disables the floor.
    password_reset_min_response_ms: int = 600

    # Request body limits. JSON bodies are tiny; uploads are bounded by the
    # upload limits above (+1 MB multipart overhead).
    max_json_body_kb: int = 1024
    # Round 16 (R16-D07): how long the API/worker wait at startup for PostgreSQL to accept connections (crash recovery
    # on the DEV HDD took ~2.5 min in Round 15). Only connection-level errors are retried. 0 = no wait.
    startup_db_wait_seconds: float = 300

    @model_validator(mode="after")
    def _require_safe_production_settings(self) -> "Settings":
        # Anything other than the local "development" environment must not run
        # with the placeholder / short JWT secret.
        if self.environment != "development" and (
            self.jwt_secret_key == "change-me-in-env" or len(self.jwt_secret_key) < 32
        ):
            raise ValueError(
                "JWT_SECRET_KEY must be a random value of at least 32 characters "
                "when ENVIRONMENT is not 'development'."
            )
        if self.mail_transport not in ("disabled", "local_outbox"):
            raise ValueError("MAIL_TRANSPORT must be 'disabled' or 'local_outbox' (no real e-mail provider is configured).")
        if self.mail_transport == "local_outbox" and self.environment not in ("development", "test"):
            raise ValueError("MAIL_TRANSPORT=local_outbox is for development/test only.")
        if not (5 <= self.password_reset_token_minutes <= 120):
            raise ValueError("PASSWORD_RESET_TOKEN_MINUTES must be between 5 and 120.")
        if not (0 <= self.password_reset_min_response_ms <= 5000):
            raise ValueError("PASSWORD_RESET_MIN_RESPONSE_MS must be between 0 and 5000.")
        return self

    @property
    def is_development(self) -> bool:
        return self.environment == "development"

    @property
    def environment_is_explicit(self) -> bool:
        """True when ENVIRONMENT was supplied by the process environment / .env (not the built-in default). Used by the superuser startup guard (fail closed)."""
        return "environment" in self.model_fields_set

    @property
    def sqlalchemy_database_url(self) -> str:
        if self.database_url:
            return self.database_url
        return (
            f"postgresql+asyncpg://{self.postgres_user}:{self.postgres_password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )

    @property
    def redis_connection_url(self) -> str:
        if self.redis_url:
            return self.redis_url
        return f"redis://{self.redis_host}:{self.redis_port}/0"

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
