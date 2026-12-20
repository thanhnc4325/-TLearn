"""Consent & labeling workflow (2026-12-14): the NEW code on a database at TODAY's DEV head (k9h4f6a8c0d2, migration m3d6f8h0j2l4 NOT applied).

Proves the deployment order is safe: if the application code is deployed before the migration, the Speaking-entry dialog still records the decision
(source falls back to `first_login`, the real entry point is in the append-only audit event) and every new read-only endpoint answers.
Skipped on a database that already has m3d6f8h0j2l4."""

import pytest
from conftest import SCRATCH
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker

import consent_helpers as ch
import test_training_api_pg as base
from app.core import config
from app.models.enums import UserRole
from app.models.training_governance import SubmissionEvent, TrainingParticipation
from app.services.training_data import participation_service as part
from test_final_integration_pg import approve_student_policy, recording
from test_training_api_pg import A, T, api

pytestmark = pytest.mark.skipif(not SCRATCH, reason="scratch-DB test")


@pytest.fixture(autouse=True)
def _wire(db_engine, tmp_path, monkeypatch):
    base._STATE["factory"] = async_sessionmaker(db_engine, expire_on_commit=False)
    monkeypatch.setattr(config.get_settings(), "upload_dir", str(tmp_path / "uploads"))
    monkeypatch.setattr(config.get_settings(), "training_auto_submission_enabled", False)


async def test_new_code_on_the_dev_head_schema(db, make_user) -> None:
    # tl_app may not read alembic_version (least privilege): the DEV head is recognised by its schema instead -- k9h4's function exists, m3d6's CHECK value does not
    if await part.entry_source_supported(db):
        pytest.skip("this database already has m3d6f8h0j2l4 (needs one at the DEV head k9h4f6a8c0d2)")
    assert await db.scalar(text("select to_regprocedure('public.training_standing_participation_permitted()') is not null")) is True
    admin, s1, t1 = await make_user(UserRole.ADMIN), await make_user(UserRole.STUDENT), await make_user(UserRole.TEACHER)
    await ch.revoke_all_approved(db, admin)
    p = await approve_student_policy(db, admin)
    await ch.ensure_adult(db, admin, s1)
    out = await part.grant(db, user=s1, acknowledged=True, policy_version=p.version, policy_sha256=p.text_sha256, source="STUDENT_SPEAKING_ENTRY")
    assert out["state"] == "GRANTED" and out["effective"] is True
    row = await db.scalar(select(TrainingParticipation).where(TrainingParticipation.user_id == s1.id))
    assert row.source == "first_login"
    ev = await db.scalar(select(SubmissionEvent).where(SubmissionEvent.actor_user_id == s1.id, SubmissionEvent.event_type == "participation_granted"))
    assert ev.detail["source"] == "first_login" and ev.detail["entry_point"] == "student_speaking_entry"
    sub = await recording(db, s1)
    async with api(admin) as c:
        for path in (f"/diagnostics/submissions/{sub.id}/eligibility", "/diagnostics/labeling-pipeline", "/consent-status/summary", f"/consent-status/users/{s1.id}"):
            assert (await c.get(f"{A}{path}")).status_code == 200, path
    async with api(t1) as c:
        assert (await c.get(f"{T}/queue-overview")).status_code == 200
