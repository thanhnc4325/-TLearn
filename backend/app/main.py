import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.health import router as health_router
from app.api.v1.router import api_router
from app.core.config import get_settings
from app.db.session import engine
from app.db.superuser_guard import enforce_database_identity, wait_for_database
from app.middleware.error_handlers import UnhandledErrorMiddleware, register_error_handlers
from app.middleware.security import RequestSizeLimitMiddleware, SecurityHeadersMiddleware
from app.services.ai import gpu_guard

settings = get_settings()

logging.basicConfig(level=logging.INFO)


@asynccontextmanager
async def lifespan(_: FastAPI):
    # R16-D07: wait (bounded) for a PostgreSQL that is still starting/recovering instead of dying at startup.
    await wait_for_database(engine, max_wait_seconds=settings.startup_db_wait_seconds, component="api")
    # Day 5M (D4.2): refuse to serve with a PostgreSQL superuser database identity outside development (fail closed).
    await enforce_database_identity(engine, environment=settings.environment, explicit=settings.environment_is_explicit, component="api")
    gpu_guard.activate()      # hard stop for AI requests made by the API (tutor, writing, re-score)
    yield


# API docs / OpenAPI schema are a development convenience only.
app = FastAPI(
    lifespan=lifespan,
    title="TLearn API",
    version="0.1.0",
    docs_url="/docs" if settings.is_development else None,
    redoc_url="/redoc" if settings.is_development else None,
    openapi_url="/openapi.json" if settings.is_development else None,
)

# Innermost user middleware: unhandled exceptions become a JSON 500 that still passes through CORS (R16-D04).
app.add_middleware(UnhandledErrorMiddleware)
app.add_middleware(
    RequestSizeLimitMiddleware,
    max_json_bytes=settings.max_json_body_kb * 1024,
    max_upload_bytes=(max(settings.max_upload_size_mb, settings.max_audio_upload_size_mb) + 1)
    * 1024
    * 1024,
)
app.add_middleware(SecurityHeadersMiddleware, enable_hsts=not settings.is_development)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "Accept", "Idempotency-Key"],  # Idempotency-Key: browser re-score calls send it; without it the preflight is refused (found in the real-browser UAT)
)

register_error_handlers(app)
app.include_router(api_router, prefix="/api/v1")
app.include_router(health_router)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}
