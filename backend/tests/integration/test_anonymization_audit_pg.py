"""Round 5b anonymization audit (S-xxxx): a student's recording travels the whole review path; EVERY staff-facing GET response (teacher + admin, no-param
routes plus the sample/dataset routes with the real ids) and every log line must carry neither the student's account id, e-mail nor name, nor the
`student:<uuid>` source group. Synthetic accounts only."""
import logging
import re

import consent_helpers as ch
import gold_helpers as gh
import pytest
from conftest import SCRATCH

import test_training_api_pg as base
from test_training_api_pg import A, S, SCORES, T, api, submission
from app.api.v1 import training_admin, training_teacher

pytestmark = pytest.mark.skipif(not SCRATCH, reason="scratch-DB test")
pytest_plugins: list = []
users = base.users
_settings = base._settings
_wire_db = base._wire_db


def _no_param_gets(router, prefix):
    return [prefix + r.path for r in router.routes if "GET" in getattr(r, "methods", ()) and "{" not in r.path]


async def test_student_identity_never_reaches_staff_responses_or_logs(db, users, tmp_path, _settings, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    users.s1.full_name = "Tran Thi Anonymous Probe"   # distinctive: the factory's default (the role word) would match ordinary JSON
    sub = submission(db, users.s1)
    await db.commit()
    gid = sub.id
    secrets = {str(users.s1.id): "account id", users.s1.email: "email", users.s1.full_name: "full name", f"student:{users.s1.id}": "source group"}
    async with api(users.s1) as s1, api(users.t1) as t1, api(users.admin) as ad:
        cj = await ch.consent_json(db)
        assert (await s1.put(f"{S}/{gid}/training-consent", json=cj)).status_code == 200
        from sqlalchemy import text
        sid = (await db.execute(text("SELECT id::text FROM training_samples WHERE source_record_id=:i"), {"i": gid})).scalar()
        assert (await t1.post(f"{T}/student-queue/{sid}/claim")).status_code == 201
        await t1.post(f"{T}/samples/{sid}/revisions", json={"correctedTranscript": "hello this is my answer", "scores": SCORES, "independent": True})
        await t1.post(f"{T}/samples/{sid}/reveal-ai")
        assert (await t1.post(f"{T}/samples/{sid}/submit")).json()["status"] == "pending_teacher_review"
        await gh.ensure_gold_criteria(db, users.admin)                     # Round 14 (decision B): a second, different Teacher reviews independently
        async with api(users.t2) as t2:
            assert (await gh.second_review_http(t2, T, sid, transcript="hello this is my answer"))["status"] == "pending_admin"
        assert (await ad.post(f"{A}/samples/{sid}/decision", json={"decision": "approved", "reason": "audit"})).status_code == 200

        bodies: dict[str, str] = {}
        paths_t = _no_param_gets(training_teacher.router, base.P) + [f"{T}/samples/{sid}", f"{T}/samples/{sid}/revisions"]
        paths_a = _no_param_gets(training_admin.router, base.P) + [f"{A}/samples/{sid}", f"{A}/samples/{sid}/revisions"]
        for client, paths in ((t1, paths_t), (ad, paths_a)):
            for p in paths:
                r = await client.get(p)
                if r.status_code == 200:
                    bodies[p] = r.text
        assert any(f"/samples/{sid}" in p for p in bodies) and len(bodies) >= 8, list(bodies)
        # Admin identity registers (who is attested adult / staff consent) must name the account: that is identity management, not the training-data path.
        identity_registers = [p for p in bodies if p.endswith("/adult-attestations") or p.endswith("/staff-consents")]
        for p, body in bodies.items():
            if p in identity_registers:
                continue
            for secret, what in secrets.items():
                assert secret not in body, f"{what} leaked in {p}"
            assert not re.search(r"student:[0-9a-f-]{36}", body), p
        assert "S-" in bodies[f"{A}/samples/{sid}"]
    log_text = "\n".join(r.getMessage() for r in caplog.records)
    for secret, what in secrets.items():
        assert secret not in log_text, f"{what} leaked in logs"
