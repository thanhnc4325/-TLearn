"""Unit-level checks of the training-data HTTP layer: feature flag, role isolation on every route,
error mapping, audio-path/upload safety, consent-policy gating, request validation. No database."""

import asyncio
import importlib
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.v1 import training_admin, training_http, training_student, training_teacher
from app.core import config
from app.core.deps import get_current_user
from app.models.enums import AccountStatus, UserRole
from app.schemas.training_data import ExternalImportCreate, LicenseReviewRequest, LockRequest, MembersRequest
from app.services.ai.model_registry.lifecycle import TransitionError
from app.services.training_data import audio_store
from app.services.training_data.domain import DomainError

ID = "00000000-0000-0000-0000-000000000001"


# ---- feature flag ------------------------------------------------------------------------------------


def test_flags_default_off_and_policy_unapproved() -> None:
    s = config.Settings(_env_file=None)
    assert s.training_data_api_enabled is False


@pytest.fixture
def reload_router(monkeypatch):
    import app.api.v1.router as router_mod

    def _load(flag: bool):
        monkeypatch.setattr(config, "get_settings", lambda: SimpleNamespace(
            training_data_api_enabled=flag, model_registry_api_enabled=False, ai_center_api_enabled=False))
        return importlib.reload(router_mod)

    yield _load
    monkeypatch.undo()
    importlib.reload(router_mod)


def _paths(api_router) -> list[str]:
    app = FastAPI()
    app.include_router(api_router, prefix="/api/v1")
    return list(app.openapi()["paths"])


def test_training_routes_exist_only_when_flag_is_on(reload_router) -> None:
    off = _paths(reload_router(False).api_router)
    assert not [p for p in off if "training-data" in p or "training-consent" in p]
    assert any("/admin/ai" in p for p in off)  # sanity: the helper does see routes
    on = _paths(reload_router(True).api_router)
    for needle in ("/admin/training-data/external-imports", "/teacher/training-data/tasks",
                   "/speaking/submissions/{submission_id}/training-consent"):
        assert any(needle in p for p in on), needle
    assert not any("/admin/ai/registry" in p for p in on)  # the Registry flag stays independent and OFF


def test_the_speaking_review_never_depends_on_the_training_flag(reload_router) -> None:
    """Owner decision 2026-12-16: the flag gates datasets and training data; Student progress, Teacher queue and Admin decision always exist."""
    off, on = _paths(reload_router(False).api_router), _paths(reload_router(True).api_router)
    review = [p for p in on if "speaking-reviews" in p or p.endswith(("/{submission_id}/review", "/{submission_id}/retry-scoring"))]
    assert len(review) == 14 and set(review) <= set(off)


def test_the_training_data_flag_opens_no_automatic_ingestion() -> None:
    s = config.Settings(_env_file=None, training_data_api_enabled=True)
    assert (s.training_auto_submission_enabled, s.training_reconciliation_enabled, s.training_consent_policy_approved_version) == (False, False, None)


# ---- role isolation on EVERY route ----------------------------------------------------------------------


def user(role: UserRole, status: AccountStatus = AccountStatus.ACTIVE):
    return SimpleNamespace(id=ID, role=role, is_active=True, account_status=status)


def client(u) -> TestClient:
    app = FastAPI()
    for r in (training_admin.router, training_teacher.router, training_student.router):
        app.include_router(r, prefix="/api/v1")
    app.include_router(training_student.overview_router, prefix="/api/v1")
    if u is not None:
        app.dependency_overrides[get_current_user] = lambda: u
    return TestClient(app, raise_server_exceptions=False)


def _routes(router):
    for route in router.routes:
        for method in route.methods - {"HEAD", "OPTIONS"}:
            yield method, route.path


def _fill(path: str) -> str:
    return (path.replace("{task_id}", ID).replace("{sample_id}", ID).replace("{import_id}", ID)
            .replace("{dataset_id}", ID).replace("{version_id}", ID).replace("{submission_id}", ID).replace("{action}", "publish"))


def _call(c: TestClient, method: str, path: str):
    url = "/api/v1" + _fill(path)
    if "package" in url or url.endswith("/recordings"):
        field = "file" if "package" in url else "audio"
        return c.request(method, url, files={field: ("x.bin", b"x", "application/octet-stream")})
    return c.request(method, url, json={})


ADMIN_ROUTES = list(_routes(training_admin.router))
TEACHER_ROUTES = list(_routes(training_teacher.router))
STUDENT_ROUTES = list(_routes(training_student.router)) + list(_routes(training_student.overview_router))


def test_route_inventory_is_not_trivially_empty() -> None:
    assert len(ADMIN_ROUTES) >= 33 and len(TEACHER_ROUTES) >= 12 and len(STUDENT_ROUTES) == 6


@pytest.mark.parametrize("method,path", ADMIN_ROUTES)
def test_admin_routes_reject_every_non_admin_and_anonymous(method, path) -> None:
    for role in (UserRole.TEACHER, UserRole.STUDENT):
        assert _call(client(user(role)), method, path).status_code == 403, (role, method, path)
    assert _call(client(None), method, path).status_code in (401, 403)


@pytest.mark.parametrize("method,path", TEACHER_ROUTES)
def test_teacher_routes_reject_admin_student_pending_and_anonymous(method, path) -> None:
    for u in (user(UserRole.STUDENT), user(UserRole.ADMIN)):
        assert _call(client(u), method, path).status_code == 403, (u.role, method, path)
    pending = user(UserRole.TEACHER, AccountStatus.PENDING_ACTIVATION)
    assert _call(client(pending), method, path).status_code == 403
    assert _call(client(None), method, path).status_code in (401, 403)


@pytest.mark.parametrize("method,path", STUDENT_ROUTES)
def test_consent_routes_reject_teacher_admin_and_anonymous(method, path) -> None:
    for role in (UserRole.TEACHER, UserRole.ADMIN):
        assert _call(client(user(role)), method, path).status_code == 403, (role, method, path)
    assert _call(client(None), method, path).status_code in (401, 403)


# ---- error mapping -------------------------------------------------------------------------------------


def test_domain_errors_map_to_clean_http_statuses() -> None:
    cases = {"not_found": 404, "not_assigned": 404, "forbidden": 403, "too_large": 413, "unsupported_type": 415,
             "audio_invalid": 422, "confirmation_required": 422, "license_required": 422,
             "bad_state": 409, "quota_reached": 409, "deadline_passed": 409, "benchmark_leakage": 409, "consent_required": 409}
    for code, status in cases.items():
        assert training_http.http_error(DomainError(code, "msg")).status_code == status, code
    assert training_http.http_error(TransitionError("admin_required", "m")).status_code == 403
    assert training_http.http_error(DomainError("anything_new", "m")).status_code == 409  # unknown => conflict, never 500


def test_db_integrity_errors_do_not_leak_sql() -> None:
    from sqlalchemy.exc import IntegrityError

    class FakeSession:
        rolled = False

        async def rollback(self):
            self.rolled = True

    async def boom():
        raise IntegrityError("INSERT INTO secret_table ...", {}, Exception("trigger said: internal detail"))

    db = FakeSession()
    with pytest.raises(Exception) as e:
        asyncio.run(training_http.call(db, boom()))
    assert e.value.status_code == 409 and "secret_table" not in str(e.value.detail) and db.rolled


# ---- audio paths & uploads -------------------------------------------------------------------------------


@pytest.fixture
def upload_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(config.get_settings(), "upload_dir", str(tmp_path))
    return tmp_path


def test_audio_refs_resolve_inside_their_roots_and_never_escape(upload_dir) -> None:
    (upload_dir / "training" / "teacher").mkdir(parents=True)
    (upload_dir / "training" / "teacher" / "a.wav").write_bytes(b"RIFF")
    (upload_dir / "speaking").mkdir()
    (upload_dir / "speaking" / "s.webm").write_bytes(b"x")
    assert audio_store.resolve_audio_path("teacher/a.wav") == (upload_dir / "training" / "teacher" / "a.wav").resolve()
    assert audio_store.resolve_audio_path("uploads:speaking/s.webm") == (upload_dir / "speaking" / "s.webm").resolve()
    for bad in ("../../etc/passwd", "teacher/../../../secret", "/etc/passwd", "uploads:../x", "", "teacher/missing.wav",
                "teacher", "uploads:", "a\x00b.wav"):
        with pytest.raises(DomainError) as e:
            audio_store.resolve_audio_path(bad)
        assert e.value.code == "not_found", bad


def test_write_limited_refuses_oversize_and_cleans_up(tmp_path) -> None:
    class Reader:
        def __init__(self, data: bytes):
            self.data, self.pos = data, 0

        async def read(self, n: int) -> bytes:
            chunk = self.data[self.pos:self.pos + n]
            self.pos += n
            return chunk

    ok = tmp_path / "ok.bin"
    assert asyncio.run(audio_store.write_limited(Reader(b"x" * 100).read, ok, 100)) == 100
    big = tmp_path / "big.bin"
    with pytest.raises(DomainError) as e:
        asyncio.run(audio_store.write_limited(Reader(b"x" * (audio_store.CHUNK * 3)).read, big, audio_store.CHUNK))
    assert e.value.code == "too_large" and not big.exists()  # the partial file is removed
    empty = tmp_path / "e.bin"
    with pytest.raises(DomainError) as e:
        asyncio.run(audio_store.write_limited(Reader(b"").read, empty, 10))
    assert e.value.code == "empty_upload" and not empty.exists()
    with pytest.raises(FileExistsError):  # never overwrites
        asyncio.run(audio_store.write_limited(Reader(b"x").read, ok, 10))
    assert Path(ok).read_bytes() == b"x" * 100


# ---- consent policy --------------------------------------------------------------------------------------


def test_the_environment_variable_no_longer_approves_anything() -> None:
    """Master 4.2 (G1): approval is a database record (approver, time, hash, reason, legal reference); the old env var is not consulted by any decision."""
    import inspect

    from app.services.training_data import policy_service, student_consent_service

    for mod in (policy_service, student_consent_service):
        assert "training_consent_policy_approved_version" not in inspect.getsource(mod)


def test_proposed_policy_texts_cover_the_required_points_and_are_blocked_for_activation() -> None:
    from app.services.training_data import policy_proposals as pp
    from app.services.training_data.policy_service import PLACEHOLDER, text_sha256

    # the SUPERSEDED v2 proposal (automatic submission) is kept unchanged for history
    for needle in ("24 tháng", "30 ngày", "Rút đồng ý", "KHÔNG cam kết", "Không, cảm ơn", "trưởng thành", "MỘT LẦN", "TỰ ĐỘNG"):
        assert needle in pp.STUDENT_V2_BODY, needle
    # Round 14 owner decision A: the CURRENT proposal is an explicit consent for ONE recording, purpose Teacher Review; AI training is a separate purpose
    import re

    numbered = [int(m) for m in re.findall(r"^(\d+)\. ", pp.STUDENT_BODY, flags=re.M)]
    assert numbered == list(range(1, len(numbered) + 1)) and len(numbered) >= 15, numbered
    for needle in ("ĐÚNG MỘT bản ghi", "không bao giờ được đánh dấu sẵn", "KHÔNG có nghĩa là đồng ý cho huấn luyện AI", "hai giáo viên khác nhau review độc lập",
                   "KHÔNG xác minh người đang nói", "Rút đồng ý", "Không, cảm ơn", "24 tháng", "KHÔNG cam kết", "trưởng thành", "đối tác hoặc nhà cung cấp bên ngoài"):
        assert needle in pp.STUDENT_BODY, needle
    for forbidden in ("TỰ ĐỘNG gửi", "không cần xác nhận lại từng bản ghi", "MỘT LẦN cho tài khoản", "[[ERASURE_CHANNEL_REQUIRED]]"):
        assert forbidden not in pp.STUDENT_BODY, forbidden
    assert set(PLACEHOLDER.findall(pp.STUDENT_BODY)) == {pp.LEGAL_PLACEHOLDER, pp.EFFECTIVE_DATE_PLACEHOLDER, pp.CONTACT_PLACEHOLDER}   # blocked for activation until the owner/legal fill them
    assert pp.STUDENT_VERSION == "2026-12-v3" and pp.STUDENT_VERSION in pp.STUDENT_BODY and ("student", pp.STUDENT_V2_VERSION) in pp.PROPOSALS
    assert pp.STUDENT_VERSION != pp.STAFF_VERSION
    assert "24 tháng" in pp.STAFF_BODY and "Không, cảm ơn" in pp.STAFF_BODY
    for body in (pp.STUDENT_BODY, pp.STAFF_BODY):
        assert PLACEHOLDER.search(body), "the erasure channel is not supplied: the text must stay BLOCKED FOR ACTIVATION"
        assert len(text_sha256(body)) == 64


def test_text_hash_is_sha256_of_the_exact_utf8_text() -> None:
    import hashlib

    from app.services.training_data.policy_service import text_sha256

    t = "Đồng ý — thử"
    assert text_sha256(t) == hashlib.sha256(t.encode("utf-8")).hexdigest()
    assert text_sha256(t) != text_sha256(t + " ")


# ---- request validation -----------------------------------------------------------------------------------


def test_request_schemas_validate() -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        LicenseReviewRequest(license_name="x", usage_rights="y")  # `confirmed` has no default
    LicenseReviewRequest(license_name="x", usage_rights="y", confirmed=False)  # accepted by the schema, refused by the service
    with pytest.raises(ValidationError):
        MembersRequest(sample_ids=[])
    with pytest.raises(ValidationError):
        MembersRequest(sample_ids=[ID] * 501)
    with pytest.raises(ValidationError):
        LockRequest(seed=-1)
    with pytest.raises(ValidationError):
        ExternalImportCreate(name="", provider="p", dataset_version="v", language="en", intended_task="asr")
    with pytest.raises(ValidationError):
        ExternalImportCreate(name="n", provider="p", dataset_version="v", language="en", intended_task="not_a_task")
    assert training_admin.router.prefix == "/admin/training-data"


def test_audio_media_types() -> None:
    assert audio_store.media_type_for(Path("a.wav")) == "audio/wav" and audio_store.media_type_for(Path("a.xyz")) == "application/octet-stream"
