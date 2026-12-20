"""Model Registry service against a REAL scratch PostgreSQL (ORM + migration + triggers).

SKIPPED unless TLEARN_SCRATCH_DB_TEST=1. It COMMITS rows (the service commits) and the
registry triggers forbid deleting them, so it must only ever be pointed at a disposable
database that has been migrated to head -- never at the live database:

    docker run -d --rm --name tlearn-scratch-pg --network tlearn-network \
        -e POSTGRES_PASSWORD=... -e POSTGRES_DB=scratch -e POSTGRES_USER=scratch pgvector/pgvector:pg16
    docker exec -e DATABASE_URL=postgresql+asyncpg://scratch:...@tlearn-scratch-pg:5432/scratch \
        tlearn-api alembic upgrade head
    docker exec -e TLEARN_SCRATCH_DB_TEST=1 -e DATABASE_URL=... tlearn-api \
        python -m pytest tests/integration/test_registry_pg.py -q -p no:cacheprovider
"""

import os
import uuid

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import get_settings
from app.core.security import hash_password
from app.models.ai_registry import AiModelStatusEvent, AiModelTaskBinding, AiModelVersion
from app.models.enums import (
    AiModelOrigin,
    AiModelStatus,
    AiModelType,
    AiTask,
    UserRole,
)
from app.models.user import User
from app.services.ai.model_registry import service as reg
from app.services.ai.model_registry.lifecycle import TransitionError
from conftest import real_passed_run

pytestmark = pytest.mark.skipif(
    os.environ.get("TLEARN_SCRATCH_DB_TEST") != "1", reason="scratch-DB test (see module docstring)"
)

S = AiModelStatus


@pytest.fixture
async def db():
    settings = get_settings()
    assert settings.database_url, "set DATABASE_URL to the SCRATCH database"
    assert "scratch" in settings.database_url, "refusing to run against a non-scratch database"
    engine = create_async_engine(settings.sqlalchemy_database_url)
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        yield session
    await engine.dispose()


async def _user(db: AsyncSession, role: UserRole) -> User:
    u = User(
        email=f"{role.value}-{uuid.uuid4().hex[:8]}@example.com",
        hashed_password=hash_password("pw-for-scratch-db"),
        full_name=role.value,
        role=role,
    )
    db.add(u)
    await db.commit()
    return u


@pytest.fixture
def digest(monkeypatch):
    async def fake(tag, **kw):
        return "sha256:fake-digest"

    monkeypatch.setattr(reg, "fetch_ollama_digest", fake)


async def _events(db, vid):
    rows = await db.scalars(
        select(AiModelStatusEvent)
        .where(AiModelStatusEvent.version_id == vid)
        .order_by(AiModelStatusEvent.created_at)
    )
    return list(rows)


async def test_full_lifecycle_with_audit_and_db_guards(db, digest) -> None:
    admin = await _user(db, UserRole.ADMIN)
    tag = f"scratch-{uuid.uuid4().hex[:8]}"
    v = await reg.register_version(
        db, actor=admin, model_key=tag, display_name=tag, model_type=AiModelType.BASE,
        version_label="v1", origin=AiModelOrigin.EXTERNAL_PULL, artifact_ref=tag,
        artifact_digest="sha256:fake-digest", tasks=[AiTask.SPEAKING_SUBMISSION_EVAL],
    )
    assert v.status == S.REGISTERED

    with pytest.raises(TransitionError) as exc:
        await reg.transition_version(db, version_id=v.id, to_status=S.APPROVED, actor=admin, reason="x")
    assert exc.value.code == "transition_forbidden"

    run = await real_passed_run(db, v.id)  # genuine evidence: the DB rejects invented run ids (Day-5 M-1)
    await reg.transition_version(db, version_id=v.id, to_status=S.EVALUATING, actor=admin, evaluation_run_id=run)
    await reg.transition_version(
        db, version_id=v.id, to_status=S.EVALUATION_PASSED, actor=None,
        evaluation_run_id=run, run_verdict_pass=True, run_reviewer_confirmed=True,
    )
    await reg.transition_version(db, version_id=v.id, to_status=S.APPROVED, actor=admin, reason="reviewed")

    with pytest.raises(TransitionError) as exc:  # APPROVED -> ACTIVE needs a binding
        await reg.transition_version(db, version_id=v.id, to_status=S.ACTIVE, actor=admin)
    assert exc.value.code == "binding_required"

    db.add(AiModelTaskBinding(
        public_option_id=reg.new_public_option_id(), task=AiTask.SPEAKING_SUBMISSION_EVAL,
        version_id=v.id, is_default=False, selectable_by_students=True, active=True, created_by=admin.id,
    ))
    await db.commit()
    await reg.transition_version(db, version_id=v.id, to_status=S.ACTIVE, actor=admin)

    vid = v.id  # rollback() below expires ORM objects
    events = await _events(db, vid)
    assert [e.to_status for e in events] == [
        S.REGISTERED, S.EVALUATING, S.EVALUATION_PASSED, S.APPROVED, S.ACTIVE,
    ]  # exactly one audit row per transition

    # DB-level guards (independent of the application checks)
    for stmt in (
        "UPDATE ai_model_versions SET artifact_ref='tampered' WHERE id=:id",
        """UPDATE ai_model_versions SET config='{"tampered": 1}'::jsonb WHERE id=:id""",
        "DELETE FROM ai_model_versions WHERE id=:id",
    ):
        with pytest.raises(DBAPIError):
            await db.execute(text(stmt), {"id": vid})
        await db.rollback()
    with pytest.raises(DBAPIError):
        await db.execute(text("UPDATE ai_model_status_events SET reason='x' WHERE version_id=:id"), {"id": vid})
    await db.rollback()


async def test_non_admin_cannot_register_or_approve(db, digest) -> None:
    student = await _user(db, UserRole.STUDENT)
    with pytest.raises(TransitionError) as exc:
        await reg.register_version(
            db, actor=student, model_key=f"s-{uuid.uuid4().hex[:6]}", display_name="x",
            model_type=AiModelType.BASE, version_label="v1", origin=AiModelOrigin.EXTERNAL_PULL,
            artifact_ref=f"t-{uuid.uuid4().hex[:6]}", tasks=[AiTask.SPEAKING_SUBMISSION_EVAL],
        )
    assert exc.value.code == "admin_required"


async def test_checkpoint_cannot_become_active_even_with_binding(db, digest) -> None:
    admin = await _user(db, UserRole.ADMIN)
    base_key = f"base-{uuid.uuid4().hex[:6]}"
    await reg.register_version(
        db, actor=admin, model_key=base_key, display_name="b", model_type=AiModelType.BASE,
        version_label="v1", origin=AiModelOrigin.EXTERNAL_PULL, artifact_ref=base_key,
        tasks=[AiTask.SPEAKING_SUBMISSION_EVAL],
    )
    ck = await reg.register_version(
        db, actor=admin, model_key=f"ck-{uuid.uuid4().hex[:6]}", display_name="ck",
        model_type=AiModelType.FINE_TUNED, base_model_key=base_key, version_label="ck1",
        origin=AiModelOrigin.TRAINING_CHECKPOINT, artifact_ref=f"ck-{uuid.uuid4().hex[:6]}",
        artifact_digest="sha256:fake-digest",  # approval evidence is bound to a digest; a digest-less version cannot carry it (Day-5 M-1)
        tasks=[AiTask.SPEAKING_SUBMISSION_EVAL],
    )
    run = await real_passed_run(db, ck.id)
    await reg.transition_version(db, version_id=ck.id, to_status=S.EVALUATING, actor=admin, evaluation_run_id=run)
    await reg.transition_version(db, version_id=ck.id, to_status=S.EVALUATION_PASSED, actor=None,
                                 evaluation_run_id=run, run_verdict_pass=True, run_reviewer_confirmed=True)
    await reg.transition_version(db, version_id=ck.id, to_status=S.APPROVED, actor=admin, reason="r")
    db.add(AiModelTaskBinding(public_option_id=reg.new_public_option_id(),
                              task=AiTask.SPEAKING_SUBMISSION_EVAL, version_id=ck.id, active=True))
    await db.commit()
    with pytest.raises(TransitionError) as exc:
        await reg.transition_version(db, version_id=ck.id, to_status=S.ACTIVE, actor=admin)
    assert exc.value.code == "checkpoint_not_servable"


async def test_digest_mismatch_blocks_evaluation(db, monkeypatch) -> None:
    async def other(tag, **kw):
        return "sha256:different"

    monkeypatch.setattr(reg, "fetch_ollama_digest", other)
    admin = await _user(db, UserRole.ADMIN)
    key = f"dg-{uuid.uuid4().hex[:6]}"
    v = await reg.register_version(
        db, actor=admin, model_key=key, display_name=key, model_type=AiModelType.BASE,
        version_label="v1", origin=AiModelOrigin.EXTERNAL_PULL, artifact_ref=key,
        artifact_digest="sha256:original", tasks=[AiTask.SPEAKING_SUBMISSION_EVAL],
    )
    with pytest.raises(TransitionError) as exc:
        await reg.transition_version(db, version_id=v.id, to_status=S.EVALUATING, actor=admin,
                                     evaluation_run_id=uuid.uuid4())
    assert exc.value.code == "digest_not_verified"


async def test_bootstrap_baseline_is_active_unevaluated_and_only_once(db) -> None:
    admin = await _user(db, UserRole.ADMIN)
    existing = await db.scalar(select(AiModelVersion).where(AiModelVersion.bootstrap.is_(True)))
    digest = "ab" * 32
    if existing is None:
        # Day 5M (R-02): the database refuses a bootstrap without an open authorization written by the operator role (never by the application role).
        auth_dsn = os.environ.get("TLEARN_SCRATCH_AUTH_DSN")
        if not auth_dsn:
            pytest.skip("since Day 5M a bootstrap needs an authorization created by tl_bootstrap_authorizer (TLEARN_SCRATCH_AUTH_DSN, plain postgresql:// DSN)")
        import asyncpg

        from app.services.ai.model_registry.service import slugify

        tag = get_settings().ollama_chat_model
        conn = await asyncpg.connect(auth_dsn)
        try:
            await conn.execute("insert into ai_bootstrap_authorizations (model_key, artifact_ref, artifact_digest, approval_reference, operator_note) values ($1,$2,$3,'D5M-TEST','synthetic')",
                               slugify(tag), tag, digest)
        finally:
            await conn.close()
        v = await reg.bootstrap_baseline(db, actor=admin, installed_digest=digest)
        assert v.status == S.ACTIVE and v.bootstrap and v.is_baseline
        assert v.evaluation_status.value == "not_evaluated" and v.passed_run_id is None
        assert v.artifact_ref == get_settings().ollama_chat_model
    with pytest.raises(TransitionError) as exc:
        await reg.bootstrap_baseline(db, actor=admin, installed_digest=digest)
    assert exc.value.code == "already_bootstrapped"
