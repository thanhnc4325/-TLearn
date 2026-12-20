"""Final security remediation (2026-12-13) on a scratch PostgreSQL at revision k9h4f6a8c0d2 (synthetic accounts, real services, real triggers, real routers).

G-04  separation of duties: nobody who took part in a sample (owner, Teacher reviewer, reviser, annotator, adjudicator) can make the Admin decision on it,
      whatever role the account holds today - checked by the service AND by the database trigger `training_reviews_sod_guard`.
G-18  the database itself requires a CURRENT, ACTIVE Admin for an Admin review row (until now only the service checked it).
G-06  every role / activation / status / credential change on `users` leaves an append-only audit row with actor, request id and before/after state;
      refused administrative actions are recorded too.
G-10  turning the automatic-submission flag on is not enough: an approved policy must explicitly permit standing participation (frozen once approved).
See docs/governance/SECURITY_REMEDIATION_REPORT.md."""
import asyncio
import uuid

import pytest
from conftest import SCRATCH
from fastapi import Depends, FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker

import consent_helpers as ch
import gold_helpers as gh
import test_training_api_pg as tapi
from app.api.v1 import admin as admin_api
from app.core.deps import get_current_user
from app.db.session import get_db
from app.models.enums import AccountStatus, UserRole
from app.models.enums import TrainingReviewDecision as Dec
from app.models.enums import TrainingSampleStatus as S
from app.models.enums import TrainingSourceType as Src
from app.models.training_data import TrainingSample
from app.schemas.admin import AdminUserUpdate
from app.services import account_audit, admin_service, auth_service
from app.services.training_data import claims
from app.services.training_data import service as svc
from app.services.training_data.domain import DomainError
from test_training_data_pg import mk_sample, mk_user

pytestmark = pytest.mark.skipif(not SCRATCH, reason="scratch-DB test")
SCORES = {"content": 30.0, "grammar": 20.0, "vocabulary": 15.0, "fluency": 10.0}
TEXT = "hello there my friend"


@pytest.fixture(autouse=True)
def _wire(db_engine):
    tapi._STATE["factory"] = async_sessionmaker(db_engine, expire_on_commit=False)


async def _review(db, sample_id, teacher):
    await claims.claim_sample(db, teacher=teacher, sample_id=sample_id)
    await svc.save_revision(db, sample_id=sample_id, author=teacher, corrected_transcript=TEXT, scores=SCORES, independent=True)
    return await svc.teacher_submit(db, sample_id=sample_id, teacher=teacher)


async def _pending_admin(db):
    admin, t1, t2 = await mk_user(db, UserRole.ADMIN), await mk_user(db, UserRole.TEACHER), await mk_user(db, UserRole.TEACHER)
    await gh.ensure_gold_criteria(db, admin)
    student = await mk_user(db, UserRole.STUDENT)
    s = await mk_sample(db, source=Src.STUDENT, owner=student, consent_owner=student)
    await _review(db, s.id, t1)
    await _review(db, s.id, t2)
    assert (await db.get(TrainingSample, s.id, populate_existing=True)).status == S.PENDING_ADMIN
    return admin, t1, t2, student, s.id


async def _promote(db, user, *, actor=None):
    await admin_service.update_user(db, user_id=user.id, payload=AdminUserUpdate(role=UserRole.ADMIN), actor=actor, request_id="test-promote")
    await db.refresh(user)
    assert user.role == UserRole.ADMIN


async def _status(db, sid):
    return (await db.get(TrainingSample, sid, populate_existing=True)).status


async def _raw_admin_review(db, sid, reviewer_id, decision="approved"):
    """What a writer with tl_app's privileges could try directly, bypassing every Python check."""
    await db.execute(text("insert into training_sample_reviews (id, sample_id, stage, decision, reviewer_user_id, reason) "
                          "values (:i, :s, 'admin', CAST(:d AS training_review_decision), :r, 'direct sql')"),
                     {"i": uuid.uuid4(), "s": sid, "d": decision, "r": reviewer_id})


# ============================================================================================ G-04 / G-18
async def test_g04_a_teacher_cannot_make_the_admin_decision(db) -> None:
    _admin, t1, _t2, _st, sid = await _pending_admin(db)
    with pytest.raises(DomainError) as e:
        await svc.admin_decide(db, sample_id=sid, admin=t1, decision=Dec.APPROVED, reason="teacher tries")
    assert e.value.code == "forbidden"
    assert await _status(db, sid) == S.PENDING_ADMIN


async def test_g04_a_reviewer_promoted_to_admin_cannot_decide_on_the_sample_they_reviewed(db) -> None:
    admin, t1, _t2, _st, sid = await _pending_admin(db)
    await _promote(db, t1, actor=admin)
    for decision in (Dec.APPROVED, Dec.REJECTED, Dec.NEEDS_CORRECTION):
        with pytest.raises(DomainError) as e:
            await svc.admin_decide(db, sample_id=sid, admin=t1, decision=decision, reason="self decision attempt")
        assert e.value.code == "self_approval_forbidden"
        await db.rollback()
        await db.refresh(t1)
    assert await _status(db, sid) == S.PENDING_ADMIN


async def test_g04_the_recording_owner_promoted_to_admin_cannot_decide_either(db) -> None:
    admin, _t1, _t2, student, sid = await _pending_admin(db)
    await _promote(db, student, actor=admin)
    with pytest.raises(DomainError) as e:
        await svc.admin_decide(db, sample_id=sid, admin=student, decision=Dec.APPROVED, reason="own recording")
    assert e.value.code == "self_approval_forbidden"


async def test_g04_direct_sql_by_the_application_role_is_refused_by_the_database(db) -> None:
    admin, t1, _t2, _st, sid = await _pending_admin(db)
    await _promote(db, t1, actor=admin)
    with pytest.raises(DBAPIError) as e:
        await _raw_admin_review(db, sid, t1.id)
    assert "SOD_SELF_APPROVAL" in str(e.value)
    await db.rollback()
    with pytest.raises(DBAPIError) as e:               # and without the admin row the status cannot move to approved (existing samples guard)
        await db.execute(text("update training_samples set status = 'approved' where id = :s"), {"s": sid})
    assert "approval requires an admin approval review row" in str(e.value)
    await db.rollback()
    assert await _status(db, sid) == S.PENDING_ADMIN


async def test_g04_the_http_route_refuses_the_promoted_reviewer_with_403(db) -> None:
    admin, t1, _t2, _st, sid = await _pending_admin(db)
    await _promote(db, t1, actor=admin)
    async with tapi.api(t1) as c:
        r = await c.post(f"{tapi.A}/samples/{sid}/decision", json={"decision": "approved", "reason": "replayed approval"})
        assert r.status_code == 403
        r2 = await c.post(f"{tapi.A}/samples/{sid}/decision", json={"decision": "approved", "reason": "replayed approval"})   # replay: same answer
        assert r2.status_code == 403
    assert await _status(db, sid) == S.PENDING_ADMIN


async def test_g04_an_independent_admin_can_still_approve_and_role_changes_keep_the_history(db) -> None:
    admin, t1, t2, _st, sid = await _pending_admin(db)
    before = (await db.execute(text("select reviewer_user_id, stage::text, decision::text from training_sample_reviews where sample_id = :s order by created_at"), {"s": sid})).all()
    await _promote(db, t1, actor=admin)
    await admin_service.update_user(db, user_id=t1.id, payload=AdminUserUpdate(role=UserRole.TEACHER), actor=admin, request_id="test-demote")
    after = (await db.execute(text("select reviewer_user_id, stage::text, decision::text from training_sample_reviews where sample_id = :s order by created_at"), {"s": sid})).all()
    assert before == after and {r[0] for r in after} == {t1.id, t2.id}           # role changes never rewrite or drop review history
    with pytest.raises(DBAPIError):
        await db.execute(text("delete from training_sample_reviews where sample_id = :s"), {"s": sid})
    await db.rollback()
    await db.refresh(admin)
    out = await svc.admin_decide(db, sample_id=sid, admin=admin, decision=Dec.APPROVED, reason="independent admin")
    assert out.status == S.APPROVED


async def test_g18_the_database_requires_a_current_admin_for_an_admin_review(db) -> None:
    _admin, _t1, _t2, _st, sid = await _pending_admin(db)
    outsider = await mk_user(db, UserRole.TEACHER)                       # took no part, but is not an Admin
    with pytest.raises(DBAPIError) as e:
        await _raw_admin_review(db, sid, outsider.id)
    assert "SOD_ROLE" in str(e.value)
    await db.rollback()
    student = await mk_user(db, UserRole.STUDENT)
    with pytest.raises(DBAPIError) as e:
        await _raw_admin_review(db, sid, student.id, "rejected")
    assert "SOD_ROLE" in str(e.value)
    await db.rollback()


async def test_g18_an_inactive_admin_cannot_decide(db) -> None:
    admin, _t1, _t2, _st, sid = await _pending_admin(db)
    sleeper = await mk_user(db, UserRole.ADMIN)
    await admin_service.update_user(db, user_id=sleeper.id, payload=AdminUserUpdate(is_active=False), actor=admin, request_id="test-disable")
    with pytest.raises(DBAPIError) as e:
        await _raw_admin_review(db, sid, sleeper.id)
    assert "SOD_REVIEWER_INACTIVE" in str(e.value)
    await db.rollback()
    pending = await mk_user(db, UserRole.ADMIN)
    await db.execute(text("update users set account_status = 'pending_activation' where id = :u"), {"u": pending.id})
    await db.commit()
    with pytest.raises(DBAPIError) as e:
        await _raw_admin_review(db, sid, pending.id)
    assert "SOD_REVIEWER_INACTIVE" in str(e.value)
    await db.rollback()
    assert await _status(db, sid) == S.PENDING_ADMIN



async def _admin_rows(db, sid):
    return (await db.execute(text("select reviewer_user_id, decision::text from training_sample_reviews where sample_id = :s and stage = 'admin' order by created_at"),
                             {"s": sid})).all()


async def test_g04_a_duplicate_approval_is_refused_and_leaves_exactly_one_admin_row(db) -> None:
    """Independent Phase-1 review (2026-12-13), scenario 9: approving twice (same Admin, or a second independent Admin) never adds a second decision."""
    admin, _t1, _t2, _st, sid = await _pending_admin(db)
    other = await mk_user(db, UserRole.ADMIN)
    admin_id = admin.id                                   # plain id: the rollbacks below expire ORM objects
    assert (await svc.admin_decide(db, sample_id=sid, admin=admin, decision=Dec.APPROVED, reason="first approval")).status == S.APPROVED
    for who in (admin, other):
        await db.refresh(who)                             # reload after the previous rollback (no lazy IO outside the greenlet)
        with pytest.raises(DomainError):
            await svc.admin_decide(db, sample_id=sid, admin=who, decision=Dec.APPROVED, reason="duplicate approval")
        await db.rollback()
    assert await _status(db, sid) == S.APPROVED
    assert [(r[0], r[1]) for r in await _admin_rows(db, sid)] == [(admin_id, "approved")]


async def test_g04_two_concurrent_approvals_by_independent_admins_produce_exactly_one_decision(db) -> None:
    """Scenario 10: two independent Admins approve the same sample at the same time, each in its own session/transaction.
    The sample row lock (`_transition` SELECT ... FOR UPDATE) serialises them: exactly one decision is recorded, the other is refused."""
    _admin, _t1, _t2, _st, sid = await _pending_admin(db)
    a1, a2 = await mk_user(db, UserRole.ADMIN), await mk_user(db, UserRole.ADMIN)
    ids = (a1.id, a2.id)
    factory = tapi._STATE["factory"]

    async def approve(admin_id):
        async with factory() as s:
            me = await s.get(type(a1), admin_id)
            try:
                return (await svc.admin_decide(s, sample_id=sid, admin=me, decision=Dec.APPROVED, reason="concurrent approval")).status
            except DomainError as e:
                return f"refused:{e.code}"

    results = await asyncio.gather(*(approve(i) for i in ids))
    assert sorted(str(r) for r in results).count(str(S.APPROVED)) == 1, results
    rows = await _admin_rows(db, sid)
    assert len(rows) == 1 and rows[0][0] in ids and rows[0][1] == "approved", rows
    assert await _status(db, sid) == S.APPROVED


async def test_g04_an_admin_demoted_after_the_session_loaded_them_is_refused_by_the_database(db) -> None:
    """Scenario 7 (role change between loading and deciding) - defence in depth: the service sees a STALE in-memory role 'admin', the
    database trigger reads the CURRENT role and refuses (SOD_ROLE). Over HTTP the current user is reloaded on every request; this proves the
    rule does not depend on that."""
    admin, _t1, _t2, _st, sid = await _pending_admin(db)
    stale = await mk_user(db, UserRole.ADMIN)
    async with tapi._STATE["factory"]() as other:
        await admin_service.update_user(other, user_id=stale.id, payload=AdminUserUpdate(role=UserRole.TEACHER), actor=await other.get(type(admin), admin.id),
                                        request_id="demote-meanwhile")
    assert stale.role == UserRole.ADMIN                                   # the in-memory object is stale on purpose
    with pytest.raises(DBAPIError) as e:
        await svc.admin_decide(db, sample_id=sid, admin=stale, decision=Dec.APPROVED, reason="stale role")
    assert "SOD_ROLE" in str(e.value)
    await db.rollback()
    assert await _status(db, sid) == S.PENDING_ADMIN and await _admin_rows(db, sid) == []


async def test_g04_a_recorded_reviewer_identity_can_never_be_rewritten(db) -> None:
    """Immutable reviewer identity: no writer with the application's privileges can change who made a review (or remove it)."""
    admin, t1, _t2, _st, sid = await _pending_admin(db)
    admin_id, t1_id = admin.id, t1.id                     # plain ids: the rollbacks below expire ORM objects
    for sql in ("update training_sample_reviews set reviewer_user_id = :a where sample_id = :s and reviewer_user_id = :t",
                "update training_sample_reviews set stage = 'admin' where sample_id = :s and reviewer_user_id = :t",
                "delete from training_sample_reviews where sample_id = :s and reviewer_user_id = :t"):
        with pytest.raises(DBAPIError):
            await db.execute(text(sql), {"a": admin_id, "s": sid, "t": t1_id})
        await db.rollback()
    assert {r[0] for r in (await db.execute(text("select reviewer_user_id from training_sample_reviews where sample_id = :s"), {"s": sid})).all()} >= {t1_id}

# ============================================================================================ G-06 account audit
async def _audit(db, target_id):
    return (await db.execute(text("select outcome, actions, actor_user_id, actor_kind, actor_role_at_event, origin, request_id, reason_code, before_state, after_state, db_user "
                                  "from account_audit_events where target_user_id = :t order by id"), {"t": target_id})).mappings().all()


def _admin_app(user) -> AsyncClient:
    app = FastAPI()
    app.dependency_overrides[get_db] = tapi._db_override
    app.include_router(admin_api.router, prefix="/api/v1")
    app.dependency_overrides[get_current_user] = lambda: user
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://t")


async def test_g06_creation_role_change_activation_and_disable_are_audited_with_actor_and_request_id(db) -> None:
    admin = await mk_user(db, UserRole.ADMIN)
    async with _admin_app(admin) as c:
        r = await c.post("/api/v1/admin/users", json={"email": f"audit-{uuid.uuid4().hex[:8]}@example.com", "password": "Pw-scratch-12345",
                                                      "fullName": "Audit Target", "role": "teacher"}, headers={"X-Request-ID": "req-create-1"})
        assert r.status_code == 200, r.text
        tid = uuid.UUID(r.json()["id"])
        assert (await c.patch(f"/api/v1/admin/users/{tid}", json={"role": "admin"}, headers={"X-Request-ID": "req-role-2"})).status_code == 200
        assert (await c.patch(f"/api/v1/admin/users/{tid}", json={"isActive": False}, headers={"X-Request-ID": "req-off-3"})).status_code == 200
    rows = await _audit(db, tid)
    assert [r["actions"] for r in rows] == [["account_created"], ["role_changed"], ["account_disabled"]]
    assert all(r["outcome"] == "applied" and r["actor_user_id"] == admin.id and r["actor_kind"] == "user" and r["origin"] == "admin_api" for r in rows)
    assert all(r["actor_role_at_event"] == "admin" for r in rows)
    assert [r["request_id"] for r in rows] == ["req-create-1", "req-role-2", "req-off-3"]
    assert rows[1]["before_state"]["role"] == "teacher" and rows[1]["after_state"]["role"] == "admin"
    assert rows[2]["before_state"]["is_active"] is True and rows[2]["after_state"]["is_active"] is False
    assert rows[0]["db_user"] == "tl_app"
    flat = str([dict(r) for r in rows])
    assert "example.com" not in flat and "Audit Target" not in flat                 # no e-mail or name copied into the audit table


async def test_g06_self_registration_and_activation_are_audited(db) -> None:
    admin = await mk_user(db, UserRole.ADMIN)
    u = await auth_service.register_user(db, email=f"selfreg-{uuid.uuid4().hex[:8]}@example.com", password="Pw-scratch-12345", full_name="Self Reg",
                                         role=UserRole.TEACHER, account_status=AccountStatus.PENDING_ACTIVATION, audit_origin="self_registration",
                                         request_id="req-reg")
    await admin_service.update_user(db, user_id=u.id, payload=AdminUserUpdate(account_status=AccountStatus.ACTIVE), actor=admin, request_id="req-activate")
    rows = await _audit(db, u.id)
    assert rows[0]["actions"] == ["account_created"] and rows[0]["actor_kind"] == "self" and rows[0]["actor_user_id"] == u.id
    assert rows[0]["after_state"]["account_status"] == "pending_activation"
    assert rows[1]["actions"] == ["account_activated"] and rows[1]["actor_user_id"] == admin.id and rows[1]["request_id"] == "req-activate"


async def test_g06_a_change_without_an_actor_is_still_recorded_as_unattributed(db) -> None:
    t = await mk_user(db, UserRole.TEACHER)
    await db.execute(text("update users set role = 'admin', hashed_password = 'x' where id = :u"), {"u": t.id})
    await db.commit()
    last = (await _audit(db, t.id))[-1]
    assert sorted(last["actions"]) == ["password_changed", "role_changed"] and last["actor_kind"] == "unattributed" and last["actor_user_id"] is None
    assert "'x'" not in str(dict(last))


async def test_g06_a_refused_admin_action_is_recorded(db, monkeypatch) -> None:
    admin, target = await mk_user(db, UserRole.ADMIN), await mk_user(db, UserRole.ADMIN)
    monkeypatch.setattr(admin_service, "is_primary_admin", lambda email: email == target.email)
    with pytest.raises(Exception) as e:
        await admin_service.update_user(db, user_id=target.id, payload=AdminUserUpdate(role=UserRole.TEACHER), actor=admin, request_id="req-refused")
    assert getattr(e.value, "status_code", None) == 400
    rows = await _audit(db, target.id)
    assert rows[-1]["outcome"] == "refused" and rows[-1]["reason_code"] == "PRIMARY_ADMIN_LOCKED" and rows[-1]["actor_user_id"] == admin.id
    assert rows[-1]["request_id"] == "req-refused"
    await db.refresh(target)
    assert target.role == UserRole.ADMIN


async def test_g06_a_refused_http_change_answers_400_when_the_current_user_lives_in_the_request_session(db, monkeypatch) -> None:
    """Regression (found by the account-deletion suite, run r2): in the real app the current user is loaded by the SAME session as the
    request; the refusal path rolls that session back, which expires the current user. Reading `actor.id` afterwards lazy-loaded outside the
    greenlet and turned the 400 refusal into a 500. The actor id must be captured before the rollback."""
    from app.models.user import User

    admin, target = await mk_user(db, UserRole.ADMIN), await mk_user(db, UserRole.ADMIN)
    admin_id, target_id, target_email = admin.id, target.id, target.email
    monkeypatch.setattr(admin_service, "is_primary_admin", lambda email: email == target_email)
    app = FastAPI()
    app.dependency_overrides[get_db] = tapi._db_override
    app.include_router(admin_api.router, prefix="/api/v1")

    async def current_user_from_the_request_session(rdb=Depends(get_db)):
        return await rdb.get(User, admin_id)

    app.dependency_overrides[get_current_user] = current_user_from_the_request_session
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.patch(f"/api/v1/admin/users/{target_id}", json={"role": "teacher"}, headers={"X-Request-ID": "req-same-session"})
    assert r.status_code == 400, r.text
    last = (await _audit(db, target_id))[-1]
    assert last["outcome"] == "refused" and last["reason_code"] == "PRIMARY_ADMIN_LOCKED" and last["actor_user_id"] == admin_id
    assert last["request_id"] == "req-same-session"


async def test_g06_the_audit_trail_is_append_only_for_the_application(db) -> None:
    tid = (await mk_user(db, UserRole.TEACHER)).id          # plain id: the rollbacks below expire ORM objects
    for sql in ("update account_audit_events set actor_kind = 'self' where target_user_id = :t",
                "delete from account_audit_events where target_user_id = :t",
                "insert into account_audit_events (outcome, actions, target_user_id, actor_kind) values ('applied', ARRAY['forged'], :t, 'user')",
                "truncate account_audit_events"):
        with pytest.raises(DBAPIError):
            await db.execute(text(sql), {"t": tid})
        await db.rollback()
    assert len(await _audit(db, tid)) == 1


async def test_g06_refusal_entry_validates_its_input(db) -> None:
    aid, tid = (await mk_user(db, UserRole.ADMIN)).id, (await mk_user(db, UserRole.TEACHER)).id
    assert await account_audit.record_refusal(db, actor_id=aid, target_id=tid, action="x; drop", reason_code="BAD", request_id=None) is False
    # independent review 2026-12-13: only an existing Admin can be "refused an admin action"; a Teacher / unknown id records nothing
    assert await account_audit.record_refusal(db, actor_id=tid, target_id=tid, action="account_update", reason_code="LAST_ACTIVE_ADMIN", request_id="r") is False
    assert await account_audit.record_refusal(db, actor_id=uuid.uuid4(), target_id=tid, action="account_update", reason_code="LAST_ACTIVE_ADMIN", request_id="r") is False
    assert await account_audit.record_refusal(db, actor_id=aid, target_id=tid, action="account_update", reason_code="LAST_ACTIVE_ADMIN", request_id="r") is True
    rows = await _audit(db, tid)
    assert [r["outcome"] for r in rows] == ["applied", "refused"] and rows[-1]["reason_code"] == "LAST_ACTIVE_ADMIN"
    assert rows[-1]["actor_user_id"] == aid and rows[-1]["actor_role_at_event"] == "admin"


async def test_g06_a_forged_actor_is_recorded_as_what_it_really_is(db) -> None:
    """The database cannot authenticate the actor id the application declares (any writer with tl_app's privileges can set the
    transaction-local setting). What it CAN do is record what that id is at the time: a forgery stands out instead of blending in."""
    tid = (await mk_user(db, UserRole.TEACHER)).id
    student_id = (await mk_user(db, UserRole.STUDENT)).id
    ghost = uuid.uuid4()
    for actor, expected_role in ((student_id, "student"), (ghost, None), ("not-a-uuid", None)):
        await db.execute(text("select set_config('tlearn.actor_user_id', :a, true), set_config('tlearn.audit_origin', 'admin_api', true)"), {"a": str(actor)})
        await db.execute(text("update users set is_active = not is_active where id = :t"), {"t": tid})
        await db.commit()
        last = (await _audit(db, tid))[-1]
        assert last["actor_role_at_event"] == expected_role, (actor, dict(last))
        if actor == "not-a-uuid":                                       # not an id at all: dropped, the event is unattributed
            assert last["actor_user_id"] is None and last["actor_kind"] == "unattributed"
        else:                                                           # an id the application claims: kept, with what it really is
            assert last["actor_user_id"] == actor and last["actor_kind"] == "user"


# ============================================================================================ G-10 policy lock
async def test_g10_permits_standing_participation_defaults_false_and_is_frozen_once_approved(db) -> None:
    admin = await mk_user(db, UserRole.ADMIN)
    await ch.revoke_all_approved(db, admin)
    assert (await db.scalar(text("select training_standing_participation_permitted()"))) is False      # nothing approved -> false
    p = await ch.approve_policy(db, admin, "student")
    assert (await db.scalar(text("select permits_standing_participation from training_consent_policy_versions where audience='student' and version=:v"), {"v": p.version})) is False
    assert (await db.scalar(text("select training_standing_participation_permitted()"))) is False
    with pytest.raises(DBAPIError) as e:
        await db.execute(text("update training_consent_policy_versions set permits_standing_participation = true where audience='student' and version=:v"), {"v": p.version})
    assert "immutable" in str(e.value)
    await db.rollback()
    await db.refresh(admin)                       # rollback expired the ORM object
    await ch.approve_policy(db, admin, "student", standing=True)
    assert (await db.scalar(text("select training_standing_participation_permitted()"))) is True
    await ch.revoke_all_approved(db, admin)
