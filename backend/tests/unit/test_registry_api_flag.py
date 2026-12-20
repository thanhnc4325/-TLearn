"""The Model Registry admin API is feature-flagged (default OFF) and Admin-only. No database needed."""

import importlib
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.v1 import admin_registry
from app.core import config
from app.core.deps import get_current_user
from app.models.enums import UserRole


def test_flag_defaults_to_off() -> None:
    assert config.Settings(_env_file=None).model_registry_api_enabled is False


@pytest.fixture
def reload_router(monkeypatch):
    import app.api.v1.router as router_mod

    def _load(flag: bool):
        monkeypatch.setattr(config, "get_settings", lambda: SimpleNamespace(
            model_registry_api_enabled=flag, training_data_api_enabled=False, ai_center_api_enabled=False))
        return importlib.reload(router_mod)

    yield _load
    monkeypatch.undo()
    importlib.reload(router_mod)  # leave the module in its real state for the other tests


def FastAPI_paths(api_router) -> list[str]:
    app = FastAPI()
    app.include_router(api_router, prefix="/api/v1")
    return list(app.openapi()["paths"])


def _registry_paths(api_router) -> list[str]:
    app = FastAPI()
    app.include_router(api_router, prefix="/api/v1")
    # OpenAPI lists every real path (nested/included routers do not expose `.path` on app.routes)
    return [p for p in app.openapi()["paths"] if "/admin/ai/registry" in p]


def test_routes_do_not_exist_when_flag_is_off(reload_router) -> None:
    router_mod = reload_router(False)
    assert any("/admin/ai" in p for p in FastAPI_paths(router_mod.api_router))  # sanity: the helper does see routes
    assert _registry_paths(router_mod.api_router) == []


def test_routes_are_mounted_only_when_flag_is_on(reload_router) -> None:
    paths = _registry_paths(reload_router(True).api_router)
    assert "/api/v1/admin/ai/registry/models" in paths and "/api/v1/admin/ai/registry/audit-logs" in paths
    assert len(paths) >= 12


def _client(user) -> TestClient:
    app = FastAPI()
    app.include_router(admin_registry.router, prefix="/api/v1")
    if user is not None:
        app.dependency_overrides[get_current_user] = lambda: user
    return TestClient(app, raise_server_exceptions=False)


ROUTES = [
    ("GET", "/models", None), ("GET", "/tasks", None), ("GET", "/audit-logs", None),
    ("GET", "/versions/00000000-0000-0000-0000-000000000001", None),
    ("POST", "/baseline/bootstrap", None),
    ("POST", "/versions", {"modelKey": "x", "displayName": "x", "modelType": "base", "versionLabel": "v", "origin": "external_pull",
                           "artifactRef": "x", "tasks": ["asr"]}),
    ("POST", "/versions/00000000-0000-0000-0000-000000000001/transition", {"toStatus": "approved"}),
    ("POST", "/bindings", {"task": "tutor_chat", "versionId": "00000000-0000-0000-0000-000000000001"}),
    ("POST", "/bindings/00000000-0000-0000-0000-000000000001/deactivate", {"reason": "x"}),
    ("PATCH", "/bindings/00000000-0000-0000-0000-000000000001/audience", {"selectableByStudents": True, "selectableByTeachers": True}),
    ("PUT", "/tasks/tutor_chat/recommended", {"bindingId": "00000000-0000-0000-0000-000000000001", "reason": "x"}),
    ("PUT", "/tasks/tutor_chat/resolution-mode", {"mode": "registry", "reason": "x"}),
    ("PUT", "/tasks/tutor_chat/fallback", {"policy": "none", "reason": "x"}),
]


@pytest.mark.parametrize("role", [UserRole.STUDENT, UserRole.TEACHER])
@pytest.mark.parametrize("method,path,body", ROUTES)
def test_every_route_rejects_non_admins(role, method, path, body) -> None:
    c = _client(SimpleNamespace(role=role, is_active=True))
    r = c.request(method, "/api/v1/admin/ai/registry" + path, json=body)
    assert r.status_code == 403


@pytest.mark.parametrize("method,path,body", ROUTES)
def test_every_route_requires_authentication(method, path, body) -> None:
    r = _client(None).request(method, "/api/v1/admin/ai/registry" + path, json=body)
    assert r.status_code in (401, 403)


def test_every_registry_route_declares_the_admin_dependency() -> None:
    for route in admin_registry.router.routes:
        names = {d.call.__name__ for d in route.dependant.dependencies}
        assert "_dependency" in names, route.path  # require_role(...)'s inner dependency


def test_ai_center_routes_exist_only_when_its_own_flag_is_on(monkeypatch) -> None:
    """Master 3: the Admin AI Center API has its own flag (default OFF); with the flag off its routes do not exist."""
    import app.api.v1.router as router_mod
    assert config.Settings(_env_file=None).ai_center_api_enabled is False

    def load(flag: bool):
        monkeypatch.setattr(config, "get_settings", lambda: SimpleNamespace(model_registry_api_enabled=False, training_data_api_enabled=False, ai_center_api_enabled=flag))
        return importlib.reload(router_mod)

    try:
        off = [p for p in FastAPI_paths(load(False).api_router) if "/admin/ai/center" in p]
        app = FastAPI()
        app.include_router(load(True).api_router, prefix="/api/v1")
        spec = app.openapi()["paths"]
    finally:
        monkeypatch.undo()
        importlib.reload(router_mod)
    on = {p: set(m) for p, m in spec.items() if "/admin/ai/center" in p}
    assert off == [] and "/api/v1/admin/ai/center/dashboard" in on and len(on) >= 15
    assert not any(m in ("delete", "put", "patch") for methods in on.values() for m in methods), "the center never deletes or overwrites"
