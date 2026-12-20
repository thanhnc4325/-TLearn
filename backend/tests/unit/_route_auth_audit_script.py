"""Master 4 security audit: every route of the real application (all feature flags ON) must refuse an anonymous request. Run with the backend importable (cwd = backend root; copy kept under backend/tests/unit and wrapped by test_route_authorization_inventory.py)
and the flags set in the environment; makes no network or database call (anonymous requests are refused by the auth dependency before any query). Prints one JSON object:
{"routes": n, "anonymous_allowed": [...], "failures": [...]}  (exit 1 if a non-public route answers something other than 401/403/405)."""
import json
import os
import sys

for flag in ("AI_CENTER_API_ENABLED", "MODEL_REGISTRY_API_ENABLED", "TRAINING_DATA_API_ENABLED", "AI_RUN_PERSISTENCE_ENABLED", "AI_MODEL_SELECTION_ENABLED", "TEACHER_SELF_SCORING_ENABLED",
             "TEACHER_RESCORE_ENABLED", "FREE_TOPIC_SHARING_ENABLED"):
    os.environ[flag] = "true"
os.environ.setdefault("JWT_SECRET_KEY", "audit-only-secret-0123456789abcdef0123456789")
os.environ.setdefault("ENVIRONMENT", "development")

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

# Routes that are public BY DESIGN (each answered anonymously on purpose): credential endpoints, the cookie-based refresh/logout, the public course catalogue (list + detail),
# liveness/readiness. Anything else that answers an anonymous request with something other than 401/403/405 is a failure.
PUBLIC = {("POST", "/api/v1/auth/login"), ("GET", "/api/v1/auth/consent-documents"), ("POST", "/api/v1/auth/register"), ("POST", "/api/v1/auth/forgot-password"), ("POST", "/api/v1/auth/reset-password"),
          ("POST", "/api/v1/auth/refresh"), ("POST", "/api/v1/auth/logout"), ("GET", "/api/v1/courses"), ("GET", "/api/v1/courses/{course_id}"), ("GET", "/health"), ("GET", "/health/ready")}
client = TestClient(app, raise_server_exceptions=False)
routes = []
for path, ops in app.openapi()["paths"].items():
    for m in ops:
        if m.upper() in ("GET", "POST", "PUT", "PATCH", "DELETE"):
            routes.append((m.upper(), path))
routes += [("GET", "/openapi.json"), ("GET", "/docs"), ("GET", "/redoc")]
anon, fails = [], []
for m, p in routes:
    url = p
    import re
    url = re.sub(r"\{[^}]+\}", "00000000-0000-0000-0000-000000000000", p)
    try:
        resp = client.request(m, url, headers={"Idempotency-Key": "audit-anonymous-0001"})
    except Exception as exc:  # noqa: BLE001
        fails.append({"route": f"{m} {p}", "error": type(exc).__name__})
        continue
    code = resp.status_code
    if (m, p) in PUBLIC or p in ("/", "/docs", "/openapi.json", "/redoc", "/docs/oauth2-redirect", "/health"):
        anon.append({"route": f"{m} {p}", "status": code})
    elif code not in (401, 403, 405):
        fails.append({"route": f"{m} {p}", "status": code})
print(json.dumps({"routes": len(routes), "anonymous_allowed": anon, "failures": fails}, indent=1))
sys.exit(1 if fails else 0)
