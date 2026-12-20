"""Round 7: synthetic gold-label workflow on a scratch PostgreSQL (rules in the service AND in the database triggers). Synthetic accounts and TTS-like sine fixtures only."""
import uuid
from types import SimpleNamespace

import pytest
from conftest import SCRATCH, sine_wav
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.api.v1 import synthetic_gold
from app.core import config
from app.core.deps import get_current_user
from app.db.session import get_db
from app.models.enums import UserRole
from app.services import synthetic_gold_service as svc
from app.services.training_data.domain import DomainError

pytestmark = pytest.mark.skipif(not SCRATCH, reason="scratch-DB test")
G = lambda **k: {"content": 30.0, "grammar": 20.0, "vocabulary": 15.0, "fluency": 10.0, **k}  # noqa: E731
_STATE: dict = {}


@pytest.fixture(autouse=True)
def _wire(db_engine, tmp_path, monkeypatch):
    _STATE["factory"] = async_sessionmaker(db_engine, expire_on_commit=False)
    monkeypatch.setattr(config.get_settings(), "upload_dir", str(tmp_path / "uploads"))


async def _db():
    async with _STATE["factory"]() as s:
        yield s


def api(user=None) -> AsyncClient:
    app = FastAPI()
    app.dependency_overrides[get_db] = _db
    app.include_router(synthetic_gold.teacher_router, prefix="/api/v1")
    app.include_router(synthetic_gold.admin_router, prefix="/api/v1")
    if user is not None:
        app.dependency_overrides[get_current_user] = lambda: user
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://t")


@pytest.fixture
async def u(make_user, db):
    ns = SimpleNamespace(admin=await make_user(UserRole.ADMIN), t1=await make_user(UserRole.TEACHER), t2=await make_user(UserRole.TEACHER),
                         t3=await make_user(UserRole.TEACHER), t4=await make_user(UserRole.TEACHER), student=await make_user(UserRole.STUDENT))
    # t1..t3 are Admin-attested humans who read the guide (t4 stays unregistered). Test fixtures only: on Dev nobody is attested by this program.
    for t in (ns.t1, ns.t2, ns.t3):
        await svc.attest_annotator(db, ns.admin, t.id, "human_teacher", "test fixture: attested as a real human teacher")
        await svc.acknowledge_guide(db, t)
    return ns


_n = 0


async def mk(db, admin, tmp_path, *, level="B1", group=None, transcript=None):
    global _n
    _n += 1
    wav = sine_wav(tmp_path / f"a{_n}-{uuid.uuid4().hex[:6]}.wav", 0.5, 200 + uuid.uuid4().int % 900, amp=3000 + uuid.uuid4().int % 5000, jitter=uuid.uuid4().int % 4000)
    return await svc.create_item(db, admin=admin, batch="r7-test", cefr_level=level, topic=f"topic-{_n}", script_group=group or f"script-{_n}-{uuid.uuid4().hex[:4]}",
                                 reference_transcript=transcript or f"reference text number {_n} {uuid.uuid4().hex[:6]}", voice="test-voice",
                                 design_intent={"case": "controlled grammar errors", "note": "hidden from labelers"}, audio=wav.read_bytes())


async def test_agreement_then_admin_approval_uses_the_mean(db, u, tmp_path):
    it = await mk(db, u.admin, tmp_path)
    assert await svc.item_status(db, it) == "awaiting_first"
    await svc.annotate(db, u.t1, it.id, G())
    assert await svc.item_status(db, it) == "awaiting_second"
    await svc.annotate(db, u.t2, it.id, G(content=31.0, fluency=11.0), "second look")
    assert await svc.item_status(db, it) == "agreed"
    assert (await svc.decide(db, u.admin, it.id, "approve", None))["status"] == "approved"
    await db.refresh(it)
    assert it.finalised_scores == {"content": 30.5, "grammar": 20.0, "vocabulary": 15.0, "fluency": 10.5}
    with pytest.raises(DomainError):
        await svc.annotate(db, u.t3, it.id, G())  # no annotation after approval (service)


async def test_disagreement_needs_a_third_person_and_a_reason(db, u, tmp_path):
    it = await mk(db, u.admin, tmp_path)
    await svc.annotate(db, u.t1, it.id, G())
    await svc.annotate(db, u.t2, it.id, G(content=20.0, grammar=12.0))
    assert await svc.item_status(db, it) == "needs_adjudication"
    with pytest.raises(DomainError) as e:
        await svc.decide(db, u.admin, it.id, "approve", None)
    assert e.value.code == "not_final"
    with pytest.raises(DomainError):
        await svc.annotate(db, u.t3, it.id, G(), adjudicate=True, reason=" ")  # reason required
    with pytest.raises(DomainError):
        await svc.annotate(db, u.t1, it.id, G(), adjudicate=True, reason="x")  # not a third person
    await svc.annotate(db, u.t3, it.id, G(content=26.0, grammar=17.0), adjudicate=True, reason="listened again; second reading was too harsh")
    assert await svc.item_status(db, it) == "adjudicated"
    await svc.decide(db, u.admin, it.id, "approve", None)
    await db.refresh(it)
    assert it.finalised_scores["content"] == 26.0  # the adjudicator's scores


async def test_database_triggers_refuse_what_the_service_would(db, u, tmp_path):
    it = await mk(db, u.admin, tmp_path)
    iid = it.id
    st_id, t1_id, t2_id, ad_id = u.student.id, u.t1.id, u.t2.id, u.admin.id   # ids survive the rollbacks below
    await svc.annotate(db, u.t1, iid, G())
    ins = "insert into synthetic_gold_annotations(item_id,annotator_user_id,round,version,content,grammar,vocabulary,fluency) values(:i,:u,:r,:v,30,20,15,10)"
    for who, rnd, ver, why in [(st_id, "second", 1, "student"), (t1_id, "second", 1, "same person"), (t2_id, "second", 2, "skipped version"), (t2_id, "adjudication", 1, "no disagreement")]:
        with pytest.raises(DBAPIError):
            await db.execute(text(ins), {"i": iid, "u": who, "r": rnd, "v": ver})
        await db.rollback()
    with pytest.raises(DBAPIError):  # score step / range
        await db.execute(text("insert into synthetic_gold_annotations(item_id,annotator_user_id,round,version,content,grammar,vocabulary,fluency) values(:i,:u,'second',1,30.3,20,15,10)"), {"i": iid, "u": t2_id})
    await db.rollback()
    for sql in ("update synthetic_gold_annotations set content=1 where item_id=:i", "delete from synthetic_gold_annotations where item_id=:i", "delete from synthetic_gold_items where id=:i",
                "update synthetic_gold_items set reference_transcript='changed' where id=:i", "update synthetic_gold_items set approved_by=:a, approved_at=now(), finalised_scores='{}'::jsonb where id=:i"):
        with pytest.raises(DBAPIError):
            await db.execute(text(sql), {"i": iid, "a": ad_id})
        await db.rollback()


async def test_http_blindness_roles_and_queues(db, u, tmp_path):
    it = await mk(db, u.admin, tmp_path)
    iid = str(it.id)
    P = "/api/v1/teacher/synthetic-gold"
    async with api(u.t1) as t1, api(u.t2) as t2, api(u.student) as st, api() as anon, api(u.admin) as ad:
        assert (await st.get(f"{P}/queue")).status_code == 403 and (await ad.get(f"{P}/queue")).status_code == 403
        q = (await t1.get(f"{P}/queue")).json()
        assert [x["id"] for x in q if x["id"] == iid] and next(x for x in q if x["id"] == iid)["round"] == "first"
        view = await t1.get(f"{P}/items/{iid}")
        assert view.status_code == 200 and "design_intent" not in view.text and "hidden from labelers" not in view.text and "qwen" not in view.text.lower() and "ai_" not in view.text
        assert (await t1.get(f"{P}/items/{iid}/audio")).status_code == 200
        assert (await t1.post(f"{P}/items/{iid}/annotations", json={"scores": {"content": 99, "grammar": 1, "vocabulary": 1, "fluency": 1}})).status_code in (409, 422)
        assert (await t1.post(f"{P}/items/{iid}/annotations", json={"scores": G(), "comment": "ok"})).status_code == 201
        assert iid not in [x["id"] for x in (await t1.get(f"{P}/queue")).json()]  # my own annotated item leaves my queue
        assert next(x for x in (await t2.get(f"{P}/queue")).json() if x["id"] == iid)["round"] == "second"
        assert "peer_annotations" not in (await t2.get(f"{P}/items/{iid}")).json()  # blind before my own submission
        assert (await t2.post(f"{P}/items/{iid}/annotations", json={"scores": G(content=29.0)})).status_code == 201
        assert [a["round"] for a in (await t2.get(f"{P}/items/{iid}")).json()["peer_annotations"]] == ["first"]
        assert (await t1.post(f"{P}/items/{iid}/annotations", json={"scores": G(content=1.0)})).status_code == 409  # the first round is closed by the second
        assert (await t2.post(f"{P}/items/{uuid.uuid4()}/annotations", json={"scores": G()})).status_code == 404
        a = "/api/v1/admin/synthetic-gold"
        assert (await t1.get(f"{a}/items")).status_code == 403
        listed = (await ad.get(f"{a}/items")).json()
        assert listed[0]["design_intent"]["case"] == "controlled grammar errors"  # only the Admin sees the intent
        assert (await ad.post(f"{a}/items/{iid}/decision", json={"decision": "approve"})).json()["status"] == "approved"
        assert (await anon.get(f"{P}/queue")).status_code in (401, 403)


async def attest_humans(db, u):
    return None  # the `u` fixture already attests t1..t3 (kept so older call sites stay valid)


async def test_dataset_versions_split_leakage_lock_and_freeze(db, u, tmp_path):
    await attest_humans(db, u)
    items = []
    for lvl in ("A1", "A2", "B1", "B2", "C1", "C2"):
        for k in range(2):
            it = await mk(db, u.admin, tmp_path, level=lvl)
            await svc.annotate(db, u.t1, it.id, G())
            await svc.annotate(db, u.t2, it.id, G(content=31.0))
            await svc.decide(db, u.admin, it.id, "approve", None)
            items.append(it)
    pending = await mk(db, u.admin, tmp_path)
    v = await svc.create_version(db, u.admin, f"sg-{uuid.uuid4().hex[:6]}")
    out = await svc.add_members(db, u.admin, v.id, [i.id for i in items] + [pending.id, uuid.uuid4()])
    assert out["added"] == 12 and {r["code"] for r in out["refused"]} == {"not_approved", "not_found"}
    assert (await svc.add_members(db, u.admin, v.id, [items[0].id]))["refused"][0]["code"] == "already_member"
    res = await svc.lock_version(db, u.admin, v.id, {"train": 0.6, "validation": 0.2, "test": 0.2})
    assert res["status"] == "locked" and res["label_kind"] == "synthetic_research" and set(res["split_counts"]) == {"train", "validation", "test"} and len(res["content_sha256"]) == 64
    vid, ad_id, item_ids = v.id, u.admin.id, [i.id for i in items]
    for sql in ("update synthetic_gold_dataset_versions set seed=1 where id=:v", "update synthetic_gold_dataset_members set split='test' where version_id=:v",
                "delete from synthetic_gold_dataset_members where version_id=:v"):
        with pytest.raises(DBAPIError):
            await db.execute(text(sql), {"v": vid})
        await db.rollback()
    for who in (u.admin, u.t1, u.t2, u.t3, u.t4):
        await db.refresh(who)
    with pytest.raises(DomainError):
        await svc.add_members(db, u.admin, vid, [item_ids[1]])  # locked: nothing can join
    # leakage is refused by the DATABASE even if the service were bypassed: one script group in two splits
    v2 = await svc.create_version(db, u.admin, f"sg-{uuid.uuid4().hex[:6]}")
    a = await mk(db, u.admin, tmp_path, group="shared-script")
    b = await mk(db, u.admin, tmp_path, group="shared-script")
    for it in (a, b):
        await svc.annotate(db, u.t1, it.id, G()); await svc.annotate(db, u.t2, it.id, G()); await svc.decide(db, u.admin, it.id, "approve", None)  # noqa: E702
    await svc.add_members(db, u.admin, v2.id, [a.id, b.id])
    v2id, aid, bid = v2.id, a.id, b.id
    await db.execute(text("update synthetic_gold_dataset_members set split='train' where version_id=:v and item_id=:i"), {"v": v2id, "i": aid})
    await db.execute(text("update synthetic_gold_dataset_members set split='test' where version_id=:v and item_id=:i"), {"v": v2id, "i": bid})
    await db.commit()
    with pytest.raises(DBAPIError) as e:
        await db.execute(text("update synthetic_gold_dataset_versions set status='locked', locked_at=now(), locked_by=:u, content_sha256=repeat('a',64) where id=:v"), {"u": ad_id, "v": v2id})
    assert "leakage" in str(e.value)
    await db.rollback()
    for who in (u.admin, u.t1, u.t2, u.t3, u.t4):
        await db.refresh(who)
    # the service-level split keeps one group together and refuses impossible requests honestly
    with pytest.raises(DomainError):
        await svc.lock_version(db, u.admin, v2id, {"train": 0.5, "validation": 0.25, "test": 0.25})


# ----------------------------------------------------------------------------- Round 8: governance
async def test_an_attestation_changed_to_scripted_blocks_the_lock_in_service_and_database(db, u, tmp_path):
    it = await mk(db, u.admin, tmp_path)
    await svc.annotate(db, u.t1, it.id, G())
    await svc.annotate(db, u.t2, it.id, G(content=31.0))
    await svc.decide(db, u.admin, it.id, "approve", None)
    v = await svc.create_version(db, u.admin, f"sg-{uuid.uuid4().hex[:6]}")
    await svc.add_members(db, u.admin, v.id, [it.id])
    await svc.attest_annotator(db, u.admin, u.t1.id, "scripted_demo", "found to be a scripted identity after all")
    with pytest.raises(DomainError) as e:
        await svc.lock_version(db, u.admin, v.id, {"train": 1.0, "validation": 0.0, "test": 0.0}, seed=1)
    assert e.value.code == "not_human_labelled"
    vid, adm = v.id, u.admin.id
    with pytest.raises(DBAPIError) as ex:  # and the DATABASE refuses it as well, even if the service were bypassed
        await db.execute(text("update synthetic_gold_dataset_members set split='train' where version_id=:v"), {"v": vid})
        await db.execute(text("update synthetic_gold_dataset_versions set status='locked', locked_at=now(), locked_by=:u, content_sha256=repeat('a',64) where id=:v"), {"u": adm, "v": vid})
    assert "attested human" in str(ex.value)
    await db.rollback()
    for who in (u.admin, u.t1, u.t2, u.t3, u.t4):
        await db.refresh(who)
    await svc.attest_annotator(db, u.admin, u.t1.id, "human_teacher", "re-verified as a real person")  # a new attestation supersedes
    assert (await svc.lock_version(db, u.admin, vid, {"train": 1.0, "validation": 0.0, "test": 0.0}, seed=1))["status"] == "locked"


async def test_attestation_rules_and_append_only_registry_and_audit(db, u, tmp_path):
    with pytest.raises(DomainError) as e:
        await svc.attest_annotator(db, u.admin, u.admin.id, "human_admin", "me")
    assert e.value.code == "self_attestation"
    with pytest.raises(DomainError):
        await svc.attest_annotator(db, u.admin, u.t1.id, "human_teacher", "  ")
    with pytest.raises(DomainError):
        await svc.attest_annotator(db, u.t1, u.t2.id, "human_teacher", "a teacher cannot attest")
    with pytest.raises(DomainError):
        await svc.attest_annotator(db, u.admin, u.t1.id, "robot", "x")
    t1, adm = u.t1.id, u.admin.id
    with pytest.raises(DBAPIError):  # human_teacher needs a teacher account (database)
        await db.execute(text("insert into synthetic_gold_annotator_registry(user_id,kind,declared_by,note) values (:u,'human_teacher',:a,'x')"), {"u": u.student.id, "a": adm})
    await db.rollback()
    for who in (u.admin, u.t1, u.t2, u.t3, u.t4, u.student):
        await db.refresh(who)
    await svc.attest_annotator(db, u.admin, t1, "human_teacher", "ok")
    it = await mk(db, u.admin, tmp_path)
    await svc.annotate(db, u.t1, it.id, G())
    for sql in ("update synthetic_gold_annotator_registry set kind='scripted_demo'", "delete from synthetic_gold_annotator_registry",
                "update synthetic_gold_audit set action='x'", "delete from synthetic_gold_audit"):
        with pytest.raises(DBAPIError):
            await db.execute(text(sql))
        await db.rollback()
    for who in (u.admin, u.t1, u.t2, u.t3, u.t4, u.student):
        await db.refresh(who)
    log = await svc.audit_log(db, u.admin, 500)
    actions = {r["action"] for r in log}
    assert {"annotator_attested", "item_created", "annotation_added"} <= actions
    assert all("scores" not in str(r["detail"]) for r in log)  # the audit never carries scores


async def test_workflow_demo_items_are_restricted_by_service_and_database(db, u, tmp_path):
    await attest_humans(db, u)
    global _n
    _n += 1
    wav = sine_wav(tmp_path / f"demo{_n}.wav", 0.5, 333, amp=4000, jitter=uuid.uuid4().int % 3000)
    demo = await svc.create_item(db, admin=u.admin, batch="rX-WORKFLOW-DEMO", cefr_level="B1", topic="demo", script_group=f"demo-{uuid.uuid4().hex[:4]}", reference_transcript=f"demo {uuid.uuid4().hex}",
                                 voice="v", design_intent={}, audio=wav.read_bytes())
    assert demo.usage_restriction == "workflow_demo_only"
    await svc.annotate(db, u.t1, demo.id, G())
    await svc.annotate(db, u.t2, demo.id, G())
    await svc.decide(db, u.admin, demo.id, "approve", None)
    real = await svc.create_version(db, u.admin, f"sg-{uuid.uuid4().hex[:6]}")
    out = await svc.add_members(db, u.admin, real.id, [demo.id])
    assert out["added"] == 0 and out["refused"][0]["code"] == "workflow_demo_only"
    rid, did = real.id, demo.id
    with pytest.raises(DBAPIError) as e:  # and the database says no as well
        await db.execute(text("insert into synthetic_gold_dataset_members(version_id,item_id,final_scores) values (:v,:i,'{}'::jsonb)"), {"v": rid, "i": did})
    assert "workflow-demo" in str(e.value)
    await db.rollback()
    for who in (u.admin, u.t1, u.t2, u.t3, u.t4):
        await db.refresh(who)
    with pytest.raises(DBAPIError):  # the restriction can never be lifted
        await db.execute(text("update synthetic_gold_items set usage_restriction='research' where id=:i"), {"i": did})
    await db.rollback()
    for who in (u.admin, u.t1, u.t2, u.t3, u.t4):
        await db.refresh(who)
    demo_v = await svc.create_version(db, u.admin, "WORKFLOW-DEMO-test-do-not-train")
    assert (await svc.add_members(db, u.admin, demo_v.id, [did]))["added"] == 1  # only a WORKFLOW-DEMO dataset may hold it


async def test_progress_and_readiness_never_invent_numbers(db, u, tmp_path):
    pr = await svc.progress(db, u.admin)
    base_h, base_all = pr["human_agreement"]["pairs"], pr["all_accounts_agreement_includes_scripted"]["pairs"]
    it = await mk(db, u.admin, tmp_path)
    await svc.annotate(db, u.t1, it.id, G())
    await svc.annotate(db, u.t2, it.id, G(content=20.0))
    pr2 = await svc.progress(db, u.admin)
    assert pr2["human_agreement"]["pairs"] == base_h + 1 and pr2["human_agreement"]["needs_adjudication"] >= 1
    await svc.attest_annotator(db, u.admin, u.t1.id, "scripted_demo", "attestation withdrawn")      # latest attestation wins: the pair stops counting as human evidence
    pr3 = await svc.progress(db, u.admin)
    assert pr3["human_agreement"]["pairs"] == base_h and pr3["all_accounts_agreement_includes_scripted"]["pairs"] == base_all + 1
    rd = await svc.readiness(db, u.admin)
    assert rd["ready_for_experiment"] is False and rd["blocking_reasons"]
    async with api(u.admin) as c:
        for path in ("/progress", "/readiness", "/annotators", "/audit", "/funnel"):
            assert (await c.get(f"/api/v1/admin/synthetic-gold{path}")).status_code == 200, path
    async with api(u.t1) as c:
        for path in ("/progress", "/readiness", "/annotators", "/audit", "/funnel"):
            assert (await c.get(f"/api/v1/admin/synthetic-gold{path}")).status_code == 403


# ----------------------------------------------------------------------------- Round 9: teacher readiness
async def test_only_attested_human_teachers_who_read_the_guide_can_label_research_items(db, u, tmp_path):
    it = await mk(db, u.admin, tmp_path)
    t4 = u.t4
    assert (await svc.me(db, t4))["state"] == "pending_admin_verification" and await svc.queue(db, t4) == []
    with pytest.raises(DomainError) as e:
        await svc.annotate(db, t4, it.id, G())
    assert e.value.code == "not_attested_human"
    await svc.attest_annotator(db, u.admin, t4.id, "human_teacher", "verified")
    assert (await svc.me(db, t4))["state"] == "guide_not_acknowledged"
    with pytest.raises(DomainError) as e2:
        await svc.annotate(db, t4, it.id, G())
    assert e2.value.code == "guide_not_acknowledged"
    await svc.acknowledge_guide(db, t4)
    assert (await svc.me(db, t4))["state"] == "ready" and any(q["id"] == str(it.id) for q in await svc.queue(db, t4))
    # the DATABASE refuses an unregistered / scripted annotator even if the service were bypassed
    t4id, itid, t1id = t4.id, it.id, u.t1.id
    await svc.attest_annotator(db, u.admin, u.t1.id, "scripted_demo", "scripted")
    for who in (u.admin, u.t1, u.t2, u.t3, u.t4):
        await db.refresh(who)
    with pytest.raises(DBAPIError) as ex:
        await db.execute(text("insert into synthetic_gold_annotations(item_id,annotator_user_id,round,version,content,grammar,vocabulary,fluency) values (:i,:u,'first',1,30,20,15,10)"), {"i": itid, "u": t1id})
    assert "Admin-attested human" in str(ex.value)
    await db.rollback()


async def test_scripted_accounts_see_only_demo_items_and_humans_never_see_them(db, u, tmp_path):
    global _n
    research = await mk(db, u.admin, tmp_path)
    _n += 1
    wav = sine_wav(tmp_path / f"d9r9-{_n}.wav", 0.5, 411, amp=4100, jitter=uuid.uuid4().int % 3000)
    demo = await svc.create_item(db, admin=u.admin, batch="r9-WORKFLOW-DEMO", cefr_level="A1", topic="demo", script_group=f"d-{uuid.uuid4().hex[:4]}", reference_transcript=f"demo {uuid.uuid4().hex}", voice="v", design_intent={}, audio=wav.read_bytes())
    await svc.attest_annotator(db, u.admin, u.t4.id, "scripted_demo", "scripted demo identity")
    qs = {q["id"] for q in await svc.queue(db, u.t4)}
    qh = {q["id"] for q in await svc.queue(db, u.t1)}
    assert str(demo.id) in qs and str(research.id) not in qs
    assert str(research.id) in qh and str(demo.id) not in qh


async def test_assignments_limit_visibility_and_never_create_labels(db, u, tmp_path):
    a, b = await mk(db, u.admin, tmp_path), await mk(db, u.admin, tmp_path)
    out = await svc.assign(db, u.admin, [a.id], u.t1.id, "assign", "pilot")
    assert out["changed"] == 1
    assert any(q["id"] == str(a.id) for q in await svc.queue(db, u.t1))
    assert not any(q["id"] == str(a.id) for q in await svc.queue(db, u.t2))     # assigned to someone else only
    assert any(q["id"] == str(b.id) for q in await svc.queue(db, u.t2))         # unassigned items stay open to attested humans
    with pytest.raises(DomainError):
        await svc.get_for_teacher(db, u.t2, a.id)
    assert await svc.item_status(db, a) == "awaiting_first"
    with pytest.raises(DomainError) as e:
        await svc.assign(db, u.admin, [a.id], u.t4.id, "assign")                   # t4 is not attested
    assert e.value.code == "not_attested_human"
    with pytest.raises(DomainError):
        await svc.assign(db, u.t1, [a.id], u.t2.id, "assign")                       # only an Admin assigns
    await svc.assign(db, u.admin, [a.id], u.t1.id, "unassign")
    assert any(q["id"] == str(a.id) for q in await svc.queue(db, u.t2))
    t1, aid = u.t1.id, a.id
    with pytest.raises(DBAPIError):
        await db.execute(text("update synthetic_gold_assignments set action='assign'"))
    await db.rollback()
    for who in (u.admin, u.t1, u.t2, u.t3, u.t4):
        await db.refresh(who)


async def test_plan_gives_every_pending_item_two_different_humans_and_a_dry_run_changes_nothing(db, u, tmp_path):
    items = [await mk(db, u.admin, tmp_path) for _ in range(3)]
    with pytest.raises(DomainError) as e:
        await svc.plan_assignments(db, u.admin, [u.t1.id, u.t4.id], apply=False)    # t4 unattested -> only one human
    assert e.value.code == "need_two_humans"
    dry = await svc.plan_assignments(db, u.admin, [u.t1.id, u.t2.id, u.t3.id], apply=False)
    mine = [p for p in dry["plan"] if p["item_id"] in {str(i.id) for i in items}]
    assert len(mine) == 3 and all(len(set(p["teachers"])) == 2 for p in mine)
    active = await svc._active_assignments(db)
    assert not any(str(i.id) in active for i in items)   # a dry run assigned nothing (other tests may have committed unrelated assignments)
    applied = await svc.plan_assignments(db, u.admin, [u.t1.id, u.t2.id, u.t3.id], apply=True)
    act = await svc._active_assignments(db)
    assert all(len(act[str(i.id)]) == 2 for i in items) and applied["applied"] is True


async def test_cannot_assess_is_never_a_label_and_hides_the_item_from_that_teacher(db, u, tmp_path):
    it = await mk(db, u.admin, tmp_path)
    with pytest.raises(DomainError):
        await svc.skip_item(db, u.t1, it.id, " ")
    await svc.skip_item(db, u.t1, it.id, "audio is not intelligible to me")
    assert not any(q["id"] == str(it.id) for q in await svc.queue(db, u.t1)) and any(q["id"] == str(it.id) for q in await svc.queue(db, u.t2))
    assert await svc.item_status(db, it) == "awaiting_first"
    await svc.skip_item(db, u.t2, it.id, "also unclear")
    fn = await svc.funnel(db, u.admin)
    assert fn["items_flagged_by_two_or_more_teachers"] >= 1
    with pytest.raises(DBAPIError):
        await db.execute(text("delete from synthetic_gold_skips"))
    await db.rollback()
    for who in (u.admin, u.t1, u.t2, u.t3, u.t4):
        await db.refresh(who)


async def test_funnel_counts_only_attested_human_labels_and_reports_insufficient_data(db, u, tmp_path):
    f0 = await svc.funnel(db, u.admin)
    it = await mk(db, u.admin, tmp_path)
    f1 = await svc.funnel(db, u.admin)
    assert f1["research_items"] == f0["research_items"] + 1 and f1["missing_first"] == f0["missing_first"] + 1
    await svc.annotate(db, u.t1, it.id, G())
    f2 = await svc.funnel(db, u.admin)
    assert f2["first_review"] == f1["first_review"] + 1 and f2["missing_second"] == f1["missing_second"] + 1
    if f2["second_review"] == 0:
        assert f2["inter_rater_agreement"] == "insufficient_data"


async def test_teacher_http_me_acknowledge_and_cannot_assess(db, u, tmp_path):
    it = await mk(db, u.admin, tmp_path)
    async with api(u.t4) as c:
        r = await c.get("/api/v1/teacher/synthetic-gold/me")
        assert r.status_code == 200 and r.json()["state"] == "pending_admin_verification"
        assert (await c.get("/api/v1/teacher/synthetic-gold/queue")).json() == []
        assert (await c.post(f"/api/v1/teacher/synthetic-gold/items/{it.id}/annotations", json={"scores": G()})).status_code == 404   # not even visible
    async with api(u.t1) as c:
        assert (await c.post(f"/api/v1/teacher/synthetic-gold/items/{it.id}/cannot-assess", json={"reason": "too noisy for me"})).status_code == 201
    async with api(u.student) as c:
        assert (await c.get("/api/v1/teacher/synthetic-gold/me")).status_code == 403


# ---------------------------------------------------------------- Round 10: teacher verification (list, verify, reject, history)
async def test_admin_sees_every_teacher_including_those_who_never_labelled(db, u):
    rows = {r["user_id"]: r for r in await svc.teachers(db, u.admin)}
    assert str(u.t4.id) in rows and rows[str(u.t4.id)]["state"] == "unregistered" and rows[str(u.t4.id)]["last_decision"] is None   # nobody is verified by default
    assert rows[str(u.t1.id)]["state"] == "human_teacher" and rows[str(u.t1.id)]["guide_acknowledged"] is True
    assert str(u.student.id) not in rows and str(u.admin.id) not in rows                                                              # teachers only
    with pytest.raises(DomainError):
        await svc.teachers(db, u.t1)                                                                                                   # Admin only


async def test_rejection_is_recorded_blocks_labelling_and_assignment_and_is_superseded_only_by_a_new_noted_decision(db, u, tmp_path):
    it = await mk(db, u.admin, tmp_path)
    await svc.attest_annotator(db, u.admin, u.t2.id, "rejected", "identity could not be verified by the school office")
    row = next(r for r in await svc.teachers(db, u.admin) if r["user_id"] == str(u.t2.id))
    assert row["state"] == "rejected" and row["last_decision"]["note"].startswith("identity")
    with pytest.raises(DomainError):
        await svc.annotate(db, u.t2, it.id, G())                       # a rejected account labels nothing
    with pytest.raises(Exception):
        await svc.assign(db, u.admin, [it.id], u.t2.id, "assign")      # and cannot be assigned
    await db.rollback()
    for x in (u.admin, u.t1, u.t2, u.t3, u.t4):                          # rollback expires loaded rows
        await db.refresh(x)
    with pytest.raises(DomainError):
        await svc.attest_annotator(db, u.admin, u.t2.id, "rejected", "  ")        # a decision needs a note
    await svc.attest_annotator(db, u.admin, u.t2.id, "human_teacher", "verified later against the staff register")
    assert next(r for r in await svc.teachers(db, u.admin) if r["user_id"] == str(u.t2.id))["state"] == "human_teacher"
    hist = await svc.annotator_history(db, u.admin, u.t2.id)
    assert [h["kind"] for h in hist][:2] == ["human_teacher", "rejected"] and all(h["note"] for h in hist)                           # newest first, nothing erased


async def test_nobody_rejects_or_verifies_themselves_and_only_admins_decide(db, u):
    with pytest.raises(DomainError):
        await svc.attest_annotator(db, u.admin, u.admin.id, "rejected", "x")
    with pytest.raises(DomainError):
        await svc.attest_annotator(db, u.t1, u.t4.id, "human_teacher", "x")
    with pytest.raises(DomainError):
        await svc.annotator_history(db, u.t1, u.t4.id)


async def test_registry_rows_stay_append_only_after_the_new_kind(db, u):
    await svc.attest_annotator(db, u.admin, u.t4.id, "rejected", "declined")
    with pytest.raises((DBAPIError, Exception)):
        await db.execute(text("update synthetic_gold_annotator_registry set kind='human_teacher' where user_id=:u"), {"u": u.t4.id})
    await db.rollback()


async def test_http_teachers_and_history_are_admin_only(db, u):
    async with api(u.admin) as c:
        r = await c.get("/api/v1/admin/synthetic-gold/teachers")
        assert r.status_code == 200 and any(x["user_id"] == str(u.t4.id) for x in r.json())
        assert (await c.get(f"/api/v1/admin/synthetic-gold/annotators/{u.t4.id}/history")).status_code == 200
        assert (await c.post("/api/v1/admin/synthetic-gold/annotators/attest", json={"user_id": str(u.t4.id), "kind": "rejected", "note": "declined"})).status_code == 201
    async with api(u.t1) as c:
        assert (await c.get("/api/v1/admin/synthetic-gold/teachers")).status_code == 403
        assert (await c.get(f"/api/v1/admin/synthetic-gold/annotators/{u.t4.id}/history")).status_code == 403


async def test_export_of_a_locked_version_verifies_the_hash_and_never_includes_audio(db, u, tmp_path):
    its = []
    for lvl in ("A1", "A2", "B1", "B2", "C1", "C2"):
        for _ in range(2):
            it = await mk(db, u.admin, tmp_path, level=lvl)
            await svc.annotate(db, u.t1, it.id, G())
            await svc.annotate(db, u.t2, it.id, G(content=31.0))
            await svc.decide(db, u.admin, it.id, "approve", None)
            its.append(it)
    v = await svc.create_version(db, u.admin, f"sg-{uuid.uuid4().hex[:6]}")
    vid = v.id
    with pytest.raises(DomainError) as e:
        await svc.export_version(db, u.admin, vid)
    assert e.value.code == "not_locked"                                                                  # a draft is never exported
    await svc.add_members(db, u.admin, vid, [i.id for i in its])
    locked = await svc.lock_version(db, u.admin, vid, {"train": 0.6, "validation": 0.2, "test": 0.2})
    out = await svc.export_version(db, u.admin, vid)
    assert out["hash_verified"] is True and out["content_sha256"] == out["recomputed_sha256"] == locked["content_sha256"]
    assert out["members"] == 12 and out["split_leakage_groups"] == [] and out["eligible_for_evaluation"] is True and out["workflow_demo_only"] is False
    assert all(set(r) == {"item_id", "audio_sha256", "split", "cefr_level", "topic", "script_group", "voice", "reference_transcript", "scores", "usage_restriction"} for r in out["rows"])
    assert "synthetic" in out["caveat"].lower() and "not real student speech" in out["caveat"].lower()
    with pytest.raises(DomainError):
        await svc.export_version(db, u.t1, vid)                                                          # Admin only


async def test_http_export_is_admin_only_and_unlocked_versions_are_refused(db, u):
    v = await svc.create_version(db, u.admin, f"sg-{uuid.uuid4().hex[:6]}")
    async with api(u.admin) as c:
        assert (await c.get(f"/api/v1/admin/synthetic-gold/dataset-versions/{v.id}/export")).status_code in (409, 422, 400)
    async with api(u.t1) as c:
        assert (await c.get(f"/api/v1/admin/synthetic-gold/dataset-versions/{v.id}/export")).status_code == 403
