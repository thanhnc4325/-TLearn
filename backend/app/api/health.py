"""Readiness probe (Production Round 3). `/health` (liveness) stays as-is in main.py.

`GET /health/ready` reports whether the dependencies the app cannot work without are reachable.
It exposes booleans only -- never hostnames, versions, error text or credentials -- so it is safe
to leave unauthenticated for a load balancer / uptime monitor. Ollama is reported but does NOT
make the service "not ready": Tutor/Speaking degrade (503 per request) while the rest of the
platform keeps working.
"""

import asyncio

import httpx
from fastapi import APIRouter, Response, status
from sqlalchemy import text

from app.core import rate_limit
from app.core.config import get_settings
from app.db.session import engine

router = APIRouter(tags=["health"])
_TIMEOUT = 3.0


async def _check_db() -> bool:
    try:
        async with engine.connect() as conn:
            await asyncio.wait_for(conn.execute(text("SELECT 1")), _TIMEOUT)
        return True
    except Exception:  # noqa: BLE001 -- report only a boolean
        return False


async def _check_redis() -> bool:
    try:
        return bool(await asyncio.wait_for(rate_limit.get_redis().ping(), _TIMEOUT))
    except Exception:  # noqa: BLE001
        return False


async def _check_ollama() -> bool:
    base = get_settings().ollama_chat_base_url.rstrip("/")
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            return (await client.get(f"{base}/api/tags")).status_code == 200
    except Exception:  # noqa: BLE001
        return False


@router.get("/health/ready")
async def ready(response: Response) -> dict[str, object]:
    db, redis, ollama = await asyncio.gather(_check_db(), _check_redis(), _check_ollama())
    ok = db and redis
    if not ok:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return {"status": "ready" if ok else "not_ready", "database": db, "redis": redis, "ollama": ollama}
