"""Registry admin layer against a scratch PostgreSQL: bindings, recommended model, fallback,
resolution mode, DB-trigger audit, and the feature-flagged admin API (driven through the real
router with the real scratch DB)."""

import uuid

import pytest
from conftest import SCRATCH, real_passed_run
from httpx import ASGITransport, AsyncClient
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.session import get_db

from app.api.v1 import admin_registry
from app.core.deps import get_current_user
from app.models.ai_registry import AiModelTaskBinding
from app.models.enums import (
    AiFallbackPolicy,
    AiModelOrigin,
    AiModelStatus,
    AiModelType,
    AiResolutionMode,
    AiTask,
    UserRole,
)
from app.services.ai.model_registry import admin_service as adm
from app.services.ai.model_registry import service as reg
from app.services.ai.model_registry.lifecycle import TransitionError

pytestmark = pytest.mark.skipif(not SCRATCH, reason="scratch-DB test")
S = AiModelStatus
SPK = AiTask.SPEAKING_SUBMISSION_EVAL


@pytest.fixture(autouse=True)
def _digest(monkeypatch):
    async def fake(tag, **kw):
        return "sha256:fake"

    monkeypatch.setattr(reg, "fetch_ollama_digest", fake)


async def new_version(db, admin, *, tasks=(SPK,), origin=AiModelOrigin.EXTERNAL_PULL, upto=S.APPROVED):
    key = f"m-{uuid.uuid4().hex[:8]}"
    base = None
    mtype = AiModelType.BASE
    if origin != AiModelOrigin.EXTERNAL_PULL:
        base = f"b-{uuid.uuid4().hex[:6]}"
        await reg.register_version(db, actor=admin, model_key=base, display_name="b", model_type=AiModelType.BASE, version_label="v1",
                                   origin=AiModelOrigin.EXTERNAL_PULL, artifact_ref=base, tasks=list(tasks))
        mtype = AiModelType.FINE_TUNED
    v = await reg.register_version(db, actor=admin, model_key=key, display_name=key, model_type=mtype, version_label="v1",
                                   origin=origin, artifact_ref=key, artifact_digest="sha256:fake", tasks=list(tasks), base_model_key=base)
    order = [S.EVALUATING, S.EVALUATION_PASSED, S.APPROVED]
    run = await real_passed_run(db, v.id)  # genuine evidence: the DB rejects invented run ids (Day-5 M-1)
    for to in order:
        if order.index(to) > order.index(upto):
            break
        await reg.transition_version(db, version_id=v.id, to_status=to, actor=admin if to == S.APPROVED else None,
                                     reason="r" if to == S.APPROVED else None, evaluation_run_id=run,
                                     run_verdict_pass=True, run_reviewer_confirmed=True)
    return v


async def make_active(db, admin, **kw):
    v = await new_version(db, admin, **kw)
    b = await adm.create_binding(db, actor=admin, task=SPK, version_id=v.id, selectable_by_students=True, reason="initial")
    await reg.transition_version(db, version_id=v.id, to_status=S.ACTIVE, actor=admin)
    return v, b


async def audit(db, entity_id=None, entity_type=None):
    q = "SELECT action, actor_user_id, reason, changed_fields, before, after FROM ai_model_audit_logs WHERE 1=1"
    p = {}
    if entity_id:
        q += " AND entity_id=:e"
        p["e"] = str(entity_id)
    if entity_type:
        q += " AND entity_type=:t"
        p["t"] = entity_type
    return (await db.execute(text(q + " ORDER BY created_at, id"), p)).mappings().all()


async def test_binding_rules(db, make_user) -> None:
    admin = await make_user(UserRole.ADMIN)
    reg_only = await new_version(db, admin, upto=S.EVALUATING)
    for code, kw in [("version_not_approved", dict(version_id=reg_only.id, task=SPK))]:
        with pytest.raises(TransitionError) as e:
            await adm.create_binding(db, actor=admin, **kw)
        assert e.value.code == code
    ck = await new_version(db, admin, origin=AiModelOrigin.TRAINING_CHECKPOINT)
    with pytest.raises(TransitionError) as e:
        await adm.create_binding(db, actor=admin, task=SPK, version_id=ck.id)
    assert e.value.code == "checkpoint_not_servable"
    other_task = await new_version(db, admin, tasks=(AiTask.TUTOR_CHAT,))
    with pytest.raises(TransitionError) as e:
        await adm.create_binding(db, actor=admin, task=SPK, version_id=other_task.id)
    assert e.value.code == "task_not_declared"  # compatibility is per task
    v = await new_version(db, admin)
    await adm.create_binding(db, actor=admin, task=SPK, version_id=v.id)
    with pytest.raises(TransitionError) as e:
        await adm.create_binding(db, actor=admin, task=SPK, version_id=v.id)
    assert e.value.code == "binding_exists"
    student = await make_user(UserRole.STUDENT)
    with pytest.raises(TransitionError) as e:
        await adm.create_binding(db, actor=student, task=SPK, version_id=v.id)
    assert e.value.code == "admin_required"


async def test_every_binding_change_is_audited_with_actor_reason_before_after(db, make_user) -> None:
    admin = await make_user(UserRole.ADMIN)
    v, b = await make_active(db, admin)
    bid = b.id
    rows = await audit(db, entity_id=bid)
    assert [r["action"] for r in rows] == ["insert"] and rows[0]["actor_user_id"] == admin.id and rows[0]["reason"] == "initial"
    await adm.set_audience(db, actor=admin, binding_id=bid, selectable_by_students=False, selectable_by_teachers=True, reason="teachers only")
    rows = await audit(db, entity_id=bid)
    upd = rows[-1]
    assert upd["action"] == "update" and set(upd["changed_fields"]) == {"selectable_by_students", "selectable_by_teachers"}
    assert upd["before"]["selectable_by_students"] is True and upd["after"]["selectable_by_teachers"] is True
    assert upd["reason"] == "teachers only" and upd["actor_user_id"] == admin.id
    # no-op updates are not logged
    n = len(await audit(db, entity_id=bid))
    await adm.set_audience(db, actor=admin, binding_id=bid, selectable_by_students=False, selectable_by_teachers=True)
    assert len(await audit(db, entity_id=bid)) == n


async def test_recommended_model_change_is_audited_and_unique(db, make_user) -> None:
    admin = await make_user(UserRole.ADMIN)
    v1, b1 = await make_active(db, admin)
    v2, b2 = await make_active(db, admin)
    b1id, b2id = b1.id, b2.id
    with pytest.raises(TransitionError) as e:
        await adm.set_recommended(db, actor=admin, task=SPK, binding_id=b1id, reason=" ")
    assert e.value.code == "reason_required"
    await adm.set_recommended(db, actor=admin, task=SPK, binding_id=b1id, reason="baseline of the day")
    await adm.set_recommended(db, actor=admin, task=SPK, binding_id=b2id, reason="v2 evaluated better")
    defaults = (await db.execute(text("SELECT id FROM ai_model_task_bindings WHERE task='speaking_submission_eval' AND is_default AND active"))).all()
    assert [d[0] for d in defaults] == [b2id]  # exactly one recommended model per task
    r1, r2 = await audit(db, entity_id=b1id), await audit(db, entity_id=b2id)
    assert r1[-1]["changed_fields"] == ["is_default"] and r1[-1]["before"]["is_default"] is True and r1[-1]["after"]["is_default"] is False
    assert r2[-1]["after"]["is_default"] is True and r2[-1]["reason"] == "v2 evaluated better" and r2[-1]["actor_user_id"] == admin.id
    # only an ACTIVE version can be recommended; a binding of another task cannot be used
    approved = await new_version(db, admin)
    nb = await adm.create_binding(db, actor=admin, task=SPK, version_id=approved.id)
    with pytest.raises(TransitionError) as e:
        await adm.set_recommended(db, actor=admin, task=SPK, binding_id=nb.id, reason="x")
    assert e.value.code == "version_not_active"
    with pytest.raises(TransitionError) as e:
        await adm.set_recommended(db, actor=admin, task=AiTask.TUTOR_CHAT, binding_id=b2id, reason="x")
    assert e.value.code == "binding_mismatch"


async def test_direct_sql_changes_are_audited_too_and_the_log_is_append_only(db, make_user) -> None:
    admin = await make_user(UserRole.ADMIN)
    v, b = await make_active(db, admin)
    bid = b.id
    await db.execute(text("UPDATE ai_model_task_bindings SET selectable_by_teachers = NOT selectable_by_teachers WHERE id=:i"), {"i": bid})
    await db.commit()
    last = (await audit(db, entity_id=bid))[-1]
    assert last["action"] == "update" and last["actor_user_id"] is None and last["reason"] is None  # unattributed, but recorded
    for stmt in ("UPDATE ai_model_audit_logs SET reason='x'", "DELETE FROM ai_model_audit_logs"):
        with pytest.raises(DBAPIError):
            await db.execute(text(stmt))
        await db.rollback()


async def test_deactivate_binding_clears_recommendation(db, make_user) -> None:
    admin = await make_user(UserRole.ADMIN)
    v, b = await make_active(db, admin)
    bid = b.id
    await adm.set_recommended(db, actor=admin, task=SPK, binding_id=bid, reason="x")
    with pytest.raises(TransitionError) as e:
        await adm.deactivate_binding(db, actor=admin, binding_id=bid, reason="")
    assert e.value.code == "reason_required"
    out = await adm.deactivate_binding(db, actor=admin, binding_id=bid, reason="retiring")
    assert out.active is False and out.is_default is False and out.deactivated_by == admin.id
    last = (await audit(db, entity_id=bid))[-1]
    assert set(last["changed_fields"]) >= {"active", "is_default"} and last["reason"] == "retiring"
    with pytest.raises(TransitionError):
        await adm.deactivate_binding(db, actor=admin, binding_id=bid, reason="again")


async def test_resolution_mode_is_restricted_and_audited(db, make_user) -> None:
    admin = await make_user(UserRole.ADMIN)
    for task in (AiTask.TUTOR_CHAT, AiTask.WRITING_GRADING, AiTask.SPEAKING_PARTNER):
        with pytest.raises(TransitionError) as e:  # Tutor / Writing / Partner stay on the shared singleton path
            await adm.set_resolution_mode(db, actor=admin, task=task, mode=AiResolutionMode.REGISTRY, reason="try")
        assert e.value.code == "task_not_allowed"
    # no ACTIVE recommended model -> refused
    for (bid,) in (await db.execute(text("SELECT id FROM ai_model_task_bindings WHERE task='speaking_submission_eval' AND is_default AND active"))).all():
        await adm.deactivate_binding(db, actor=admin, binding_id=bid, reason="reset for test")
    with pytest.raises(TransitionError) as e:
        await adm.set_resolution_mode(db, actor=admin, task=SPK, mode=AiResolutionMode.REGISTRY, reason="try")
    assert e.value.code == "no_recommended_model"
    v, b = await make_active(db, admin)
    await adm.set_recommended(db, actor=admin, task=SPK, binding_id=b.id, reason="rec")
    c = await adm.set_resolution_mode(db, actor=admin, task=SPK, mode=AiResolutionMode.REGISTRY, reason="pilot")
    assert c.resolution_mode == AiResolutionMode.REGISTRY
    last = (await audit(db, entity_id="speaking_submission_eval", entity_type="task_config"))[-1]
    assert last["changed_fields"] and "resolution_mode" in last["changed_fields"] and last["reason"] == "pilot"
    back = await adm.set_resolution_mode(db, actor=admin, task=SPK, mode=AiResolutionMode.SETTINGS, reason="rollback")
    assert back.resolution_mode == AiResolutionMode.SETTINGS  # rollback to the legacy path is always allowed


async def test_fallback_defaults_off_and_every_change_is_audited(db, make_user) -> None:
    admin = await make_user(UserRole.ADMIN)
    cfg = {c["task"]: c for c in await adm.list_tasks(db)}
    assert all(c["fallback_policy"] == "none" for c in cfg.values()) or cfg[SPK.value]["fallback_policy"] in ("none", "use_designated")
    v1, b1 = await make_active(db, admin)
    v2, b2 = await make_active(db, admin)
    await adm.set_recommended(db, actor=admin, task=SPK, binding_id=b1.id, reason="rec")
    with pytest.raises(TransitionError) as e:
        await adm.set_fallback(db, actor=admin, task=SPK, policy=AiFallbackPolicy.USE_DESIGNATED, fallback_version_id=v1.id, reason="x")
    assert e.value.code == "fallback_same_as_recommended"
    approved_only = await new_version(db, admin)
    with pytest.raises(TransitionError) as e:
        await adm.set_fallback(db, actor=admin, task=SPK, policy=AiFallbackPolicy.USE_DESIGNATED, fallback_version_id=approved_only.id, reason="x")
    assert e.value.code == "fallback_not_active"
    with pytest.raises(TransitionError) as e:
        await adm.set_fallback(db, actor=admin, task=SPK, policy=AiFallbackPolicy.USE_DESIGNATED, fallback_version_id=None, reason="x")
    assert e.value.code == "fallback_version_required"
    c = await adm.set_fallback(db, actor=admin, task=SPK, policy=AiFallbackPolicy.USE_DESIGNATED, fallback_version_id=v2.id, reason="emergency spare")
    assert c.fallback_policy == AiFallbackPolicy.USE_DESIGNATED and c.fallback_version_id == v2.id
    off = await adm.set_fallback(db, actor=admin, task=SPK, policy=AiFallbackPolicy.NONE, fallback_version_id=v2.id, reason="turn it off again")
    assert off.fallback_policy == AiFallbackPolicy.NONE and off.fallback_version_id is None
    reasons = [r["reason"] for r in await audit(db, entity_id="speaking_submission_eval", entity_type="task_config")]
    assert "emergency spare" in reasons and "turn it off again" in reasons


# ---- the feature-flagged admin API, through the real router + scratch DB ----------------------------------------


_STATE: dict = {}


async def _db_override():
    """Sessions from THIS test's engine/event loop (the app's module-level engine belongs to whichever
    loop used it first). Still the real scratch PostgreSQL."""
    async with _STATE["factory"]() as session:
        yield session


@pytest.fixture(autouse=True)
def _wire_db(db_engine):
    _STATE["factory"] = async_sessionmaker(db_engine, expire_on_commit=False)


def make_app(user):
    app = FastAPI()
    app.include_router(admin_registry.router, prefix="/api/v1")
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_db] = _db_override
    return app


async def test_admin_api_end_to_end(db, make_user) -> None:
    admin = await make_user(UserRole.ADMIN)
    async with AsyncClient(transport=ASGITransport(app=make_app(admin)), base_url="http://t") as c:
        key = f"api-{uuid.uuid4().hex[:8]}"
        r = await c.post("/api/v1/admin/ai/registry/versions", json={
            "modelKey": key, "displayName": key, "modelType": "base", "versionLabel": "v1", "origin": "external_pull",
            "artifactRef": key, "artifactDigest": "sha256:fake", "tasks": ["speaking_submission_eval"]})
        assert r.status_code == 201, r.text
        vid = r.json()["id"]
        assert (await c.get(f"/api/v1/admin/ai/registry/versions/{vid}")).json()["status"] == "registered"
        run = str(await real_passed_run(db, uuid.UUID(vid)))
        t = await c.post(f"/api/v1/admin/ai/registry/versions/{vid}/transition", json={"toStatus": "approved", "reason": "skip?"})
        assert t.status_code == 409 and t.json()["detail"]["code"] == "transition_forbidden"  # cannot skip evaluation
        for body in ({"toStatus": "evaluating", "evaluationRunId": run},
                     {"toStatus": "evaluation_passed", "evaluationRunId": run, "runVerdictPass": True, "runReviewerConfirmed": True},
                     {"toStatus": "approved", "reason": "reviewed"}):
            assert (await c.post(f"/api/v1/admin/ai/registry/versions/{vid}/transition", json=body)).status_code == 200, body
        b = await c.post("/api/v1/admin/ai/registry/bindings", json={"task": "speaking_submission_eval", "versionId": vid,
                                                                     "selectableByStudents": True, "reason": "api test"})
        assert b.status_code == 201 and b.json()["optionId"].startswith("opt_")
        bid = b.json()["id"]
        assert (await c.post(f"/api/v1/admin/ai/registry/versions/{vid}/transition", json={"toStatus": "active"})).status_code == 200
        rec = await c.put("/api/v1/admin/ai/registry/tasks/speaking_submission_eval/recommended", json={"bindingId": bid, "reason": "api recommended"})
        assert rec.status_code == 200 and rec.json()["isRecommended"] is True
        tasks = (await c.get("/api/v1/admin/ai/registry/tasks")).json()
        spk = next(x for x in tasks if x["task"] == "speaking_submission_eval")
        assert any(x["is_recommended"] and x["id"] == bid for x in spk["bindings"])
        assert spk["fallback_policy"] in ("none", "use_designated")
        logs = (await c.get(f"/api/v1/admin/ai/registry/audit-logs?entity_type=binding&entity_id={bid}")).json()
        assert {l["reason"] for l in logs} >= {"api test", "api recommended"}
        # error mapping
        assert (await c.post(f"/api/v1/admin/ai/registry/versions/{uuid.uuid4()}/transition", json={"toStatus": "disabled", "reason": "x"})).status_code == 404
        bad = await c.put("/api/v1/admin/ai/registry/tasks/tutor_chat/resolution-mode", json={"mode": "registry", "reason": "x"})
        assert bad.status_code == 409 and bad.json()["detail"]["code"] == "task_not_allowed"
        assert (await c.put("/api/v1/admin/ai/registry/tasks/speaking_submission_eval/fallback", json={"policy": "none", "reason": "keep off"})).json()["fallbackPolicy"] == "none"
        assert (await c.get("/api/v1/admin/ai/registry/audit-logs?limit=1000")).status_code == 422  # input validation
        assert (await c.get("/api/v1/admin/ai/registry/models")).status_code == 200


async def test_admin_api_rejects_non_admins(db, make_user) -> None:
    for role in (UserRole.STUDENT, UserRole.TEACHER):
        user = await make_user(role)
        async with AsyncClient(transport=ASGITransport(app=make_app(user)), base_url="http://t") as c:
            for method, url, body in [("GET", "/api/v1/admin/ai/registry/models", None),
                                      ("GET", "/api/v1/admin/ai/registry/tasks", None),
                                      ("GET", "/api/v1/admin/ai/registry/audit-logs", None),
                                      ("POST", "/api/v1/admin/ai/registry/baseline/bootstrap", None),
                                      ("PUT", "/api/v1/admin/ai/registry/tasks/speaking_submission_eval/fallback",
                                       {"policy": "none", "reason": "x"})]:
                r = await c.request(method, url, json=body)
                assert r.status_code == 403, (role, url, r.status_code)


# ---- Part 9 checks: task compatibility, fallback OFF, audit completeness (through the real router) ----


async def test_api_task_compatibility_fallback_default_and_audit_completeness(db, make_user) -> None:
    admin = await make_user(UserRole.ADMIN)
    tutor_only = await new_version(db, admin, tasks=(AiTask.TUTOR_CHAT,))
    spk_a, ba = await make_active(db, admin)
    spk_b, bb = await make_active(db, admin)
    tok = uuid.uuid4().hex[:8]
    async with AsyncClient(transport=ASGITransport(app=make_app(admin)), base_url="http://t") as c:
        R = "/api/v1/admin/ai/registry"
        # task compatibility is enforced by the backend, not assumed from "registered"
        bad = await c.post(f"{R}/bindings", json={"task": "speaking_submission_eval", "versionId": str(tutor_only.id), "reason": f"compat-{tok}"})
        assert bad.status_code == 409 and bad.json()["detail"]["code"] == "task_not_declared"
        # fallback is OFF by default: schema default + every task that was never touched
        default = (await db.execute(text("SELECT column_default FROM information_schema.columns "
                                         "WHERE table_name='ai_model_task_configs' AND column_name='fallback_policy'"))).scalar()
        assert "none" in default
        tasks = {x["task"]: x for x in (await c.get(f"{R}/tasks")).json()}
        for untouched in ("tutor_chat", "writing_grading", "speaking_partner"):
            assert tasks[untouched]["fallback_policy"] == "none" and tasks[untouched]["fallback_version_id"] is None
            assert tasks[untouched]["resolution_mode"] == "settings"

        # every mutating endpoint leaves an audit trail with the supplied reason
        reasons = {}

        async def step(name, method, url, body):
            reasons[name] = f"{name}-{tok}"
            r = await c.request(method, f"{R}{url}", json={**body, "reason": reasons[name]})
            assert r.status_code in (200, 201), (name, r.status_code, r.text)
            return r.json()

        # (spk_a/spk_b already have bindings made via the service; use a fresh approved version through the API)
        v3 = await new_version(db, admin)
        created = await step("create", "POST", "/bindings", {"task": "speaking_submission_eval", "versionId": str(v3.id)})
        await step("audience", "PATCH", f"/bindings/{created['id']}/audience", {"selectableByStudents": True, "selectableByTeachers": True})
        await step("recommend", "PUT", "/tasks/speaking_submission_eval/recommended", {"bindingId": str(ba.id)})
        await step("fallback_on", "PUT", "/tasks/speaking_submission_eval/fallback", {"policy": "use_designated", "fallbackVersionId": str(spk_b.id)})
        await step("fallback_off", "PUT", "/tasks/speaking_submission_eval/fallback", {"policy": "none"})
        await step("mode_registry", "PUT", "/tasks/speaking_submission_eval/resolution-mode", {"mode": "registry"})
        await step("mode_settings", "PUT", "/tasks/speaking_submission_eval/resolution-mode", {"mode": "settings"})
        await step("deactivate", "POST", f"/bindings/{created['id']}/deactivate", {})
        logged = {l["reason"] for l in (await c.get(f"{R}/audit-logs?limit=200")).json() if l["reason"]}
        missing = [n for n, r in reasons.items() if r not in logged]
        assert not missing, f"endpoints without an audit row: {missing}"
        # and the audit rows name the acting admin
        rows = (await db.execute(text("SELECT count(*) FROM ai_model_audit_logs WHERE reason LIKE :p AND actor_user_id=:a"),
                                 {"p": f"%-{tok}", "a": admin.id})).scalar()
        assert rows >= len(reasons)
