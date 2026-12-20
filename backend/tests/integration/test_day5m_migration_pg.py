"""Day 5M: migration k2g7b9d1e4f6 (R-07 legacy-row precheck, R-02 table/triggers, baseline freeze) against an ISOLATED throw-away PostgreSQL server.

SAFETY: runs only when D5_ADMIN_DSN points at the host named by D5_EXPECT_HOST, which must be the dedicated container tlearn-day5m-scratch-pg on its own
internal docker network. Every database it touches is created here and named scratch_d5m_t_*; it never connects to dev / staging / UAT / production.
All data is synthetic. The real `alembic` CLI is driven through a subprocess (the migration runs exactly as an operator would run it) and plain SQL goes
through asyncpg, so a rule can only pass if the DATABASE enforces it.
"""
import asyncio
import os
import subprocess
import uuid
from pathlib import Path
from urllib.parse import urlparse

import asyncpg
import pytest

ADMIN = os.environ.get("D5_ADMIN_DSN")
EXPECT = os.environ.get("D5_EXPECT_HOST")
pytestmark = pytest.mark.skipif(
    not (ADMIN and EXPECT == "tlearn-day5m-scratch-pg" and urlparse(ADMIN).hostname == EXPECT),
    reason="needs the isolated Day-5M scratch server (D5_ADMIN_DSN / D5_EXPECT_HOST)",
)

H9D4, CORE, J1F6, K2 = "h9d4f6b8c3e5a", "i0e5f7a9c1d3", "j1f6a8b0d2e4", "k2g7b9d1e4f6"
HEAD = "m4i9e1g3b5d7"  # production program: l3h8d0f2a4c6 (run kinds) and m4i9e1g3b5d7 (student shares) follow k2; these tests target the Day-5M-era head explicitly (later revisions n5..r9 have their own tests); an unqualified `upgrade head` now ends at the current head
APP = Path("/app")
K2_OBJECTS = ("ai_bootstrap_authorizations",)
K2_FUNCTIONS = ("ai_bootstrap_auth_guard", "ai_bootstrap_consume", "ai_bootstrap_row_freeze")
_LOOP = asyncio.new_event_loop()


def run(coro):
    return _LOOP.run_until_complete(coro)


def dsn(db: str) -> str:
    assert db.startswith("scratch_d5m_t_"), "refusing: not a Day-5M scratch database"
    return urlparse(ADMIN)._replace(path=f"/{db}").geturl()


async def _admin(sql: str):
    c = await asyncpg.connect(ADMIN)
    try:
        return await c.execute(sql)
    finally:
        await c.close()


def alembic(db: str, *args: str) -> subprocess.CompletedProcess:
    env = {**os.environ, "DATABASE_URL": dsn(db).replace("postgresql://", "postgresql+asyncpg://")}
    return subprocess.run(["alembic", *args], cwd=APP, env=env, capture_output=True, text=True, timeout=600)


def new_db(prefix: str, template: str | None = None) -> str:
    name = f"scratch_d5m_t_{prefix}_{uuid.uuid4().hex[:8]}"
    run(_admin(f'CREATE DATABASE "{name}"' + (f' TEMPLATE "{template}"' if template else "")))
    return name


class Conn:
    def __init__(self, db: str):
        self.c = run(asyncpg.connect(dsn(db)))

    def x(self, sql, *a):
        return run(self.c.execute(sql, *a))

    def one(self, sql, *a):
        return run(self.c.fetchval(sql, *a))

    def rows(self, sql, *a):
        return run(self.c.fetch(sql, *a))

    def close(self):
        run(self.c.close())


def inventory(db: str) -> dict:
    c = Conn(db)
    try:
        return {
            "tables": sorted(r[0] for r in c.rows("select tablename from pg_tables where schemaname='public'")),
            "triggers": sorted(r[0] + "@" + r[1] for r in c.rows("select t.tgname, c.relname from pg_trigger t join pg_class c on c.oid=t.tgrelid where not t.tgisinternal")),
            "functions": sorted(r[0] for r in c.rows("select p.oid::regprocedure::text from pg_proc p where p.pronamespace='public'::regnamespace and not exists (select 1 from pg_depend d where d.objid=p.oid and d.deptype='e')")),
            "functions_md5": c.rows("select proname, md5(prosrc) from pg_proc where pronamespace='public'::regnamespace and proname like 'ai\\_%' order by 1"),
            "indexes": sorted(r[0] for r in c.rows("select indexname from pg_indexes where schemaname='public'")),
            "revision": c.one("select version_num from alembic_version"),
        }
    finally:
        c.close()


@pytest.fixture(scope="session")
def tpl_h9d4() -> str:
    db = new_db("tplh9d4")
    r = alembic(db, "upgrade", H9D4)
    assert r.returncode == 0, r.stderr[-2000:]
    return db


@pytest.fixture(scope="session")
def tpl_j1f6() -> str:
    db = new_db("tplj1f6")
    r = alembic(db, "upgrade", J1F6)
    assert r.returncode == 0, r.stderr[-2000:]
    return db


# ---------------------------------------------------------------------------------------------------------------------------- synthetic rows
H64 = "c" * 64


def add_model(c: Conn, key: str | None = None) -> tuple[uuid.UUID, str]:
    key = key or f"syn-{uuid.uuid4().hex[:8]}"
    mid = uuid.uuid4()
    c.x("insert into ai_models (id,key,display_name,provider,model_type) values ($1,$2,$2,'ollama','base')", mid, key)
    return mid, key


def add_version(c: Conn, status: str = "registered", *, digest: str | None = H64, passed_run: uuid.UUID | None = None, bootstrap: bool = False, origin: str = "external_pull",
                evaluation_status: str = "not_evaluated", training_run=None, dataset_ref=None, replica: bool = False, key: str | None = None) -> tuple[uuid.UUID, str]:
    """Rows are created through the guard's own transitions; `replica=True` bypasses triggers and foreign keys (superuser) to model damaged legacy data."""
    mid, key = add_model(c, key)
    vid = uuid.uuid4()
    cols = "(id,model_id,version_label,provider,origin,artifact_ref,artifact_digest,config,config_sha256,status,evaluation_status,passed_run_id,bootstrap,is_baseline,fingerprint,training_run_ref,dataset_version_ref)"
    vals = "($1,$2,'v1','ollama',$3::ai_model_origin,$13,$4,'{}'::jsonb,$5,$6::ai_model_status,$7::ai_evaluation_status,$8,$9,$9,$10,$11,$12)"
    args = (vid, mid, origin, digest, "d" * 64, status, evaluation_status, passed_run, bootstrap, uuid.uuid4().hex * 2, training_run, dataset_ref, f"syn:{vid.hex[:10]}")
    if replica:
        c.x("set session_replication_role = replica")
        c.x(f"insert into ai_model_versions {cols} values {vals}", *args)
        c.x("set session_replication_role = origin")
    elif status in ("registered", "active") and bootstrap or status == "registered":
        c.x(f"insert into ai_model_versions {cols} values {vals}", *args)
    else:  # walk the legacy (h9d4-era) state machine: registered -> evaluating -> evaluation_passed -> approved -> active
        c.x(f"insert into ai_model_versions {cols} values {vals}", *(args[:5] + ("registered", "not_evaluated", None) + args[8:]))
        for step in ("evaluating", "evaluation_passed", "approved", "active"):
            if step == "approved":  # the old guard demanded a (soft, unchecked) run reference here; it never froze it, so it can be nulled again afterwards
                c.x("update ai_model_versions set status='approved', passed_run_id=$2 where id=$1", vid, passed_run or uuid.uuid4())
            else:
                c.x("update ai_model_versions set status=$2::ai_model_status where id=$1", vid, step)
            if step == status:
                break
        if passed_run is None and status in ("approved", "active"):
            c.x("update ai_model_versions set passed_run_id=null where id=$1", vid)
    return vid, key


def real_run(c: Conn, vid: uuid.UUID, *, metrics: bool = True, verdict: str = "pass", locked: bool = True) -> uuid.UUID:
    fp, dg = c.rows("select fingerprint, coalesce(artifact_digest, artifact_sha256) from ai_model_versions where id=$1", vid)[0]
    ds, dv, run_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    c.x("insert into ai_datasets (id,name,task,kind) values ($1,$2,'speaking_rubric_scoring','synthetic_silver')", ds, f"ev-{ds.hex}")
    c.x("insert into ai_dataset_versions (id,dataset_id,version_no,status) values ($1,$2,1,'draft')", dv, ds)
    if locked:
        c.x("update ai_dataset_versions set status='locked', seed=1, item_count=1, content_sha256=$2, locked_at=now() where id=$1", dv, "a" * 64)
    c.x("insert into ai_evaluation_runs (id,model_version_id,subject_ref,subject_digest,dataset_version_id,split,eval_config,eval_config_sha256,label_kind,model_fingerprint) "
        "values ($1,$2,'ollama:test',$3,$4,'val','{}'::jsonb,$5,'silver',$6)", run_id, vid, dg, dv, "b" * 64, fp)
    c.x(f"update ai_evaluation_runs set status='completed', verdict=$2, artifact_digest_verified=true, metrics={'$3::jsonb' if metrics else 'null'}, item_count=1, finished_at=now() where id=$1",
        *((run_id, verdict) + (("{}",) if metrics else ())))
    return run_id


def row_fingerprint(db: str) -> list:
    c = Conn(db)
    try:
        return [tuple(r) for r in c.rows("select id, status::text, evaluation_status::text, passed_run_id, bootstrap, md5(v::text) from ai_model_versions v order by id")]
    finally:
        c.close()


def assert_no_k2_objects(db: str):
    c = Conn(db)
    try:
        assert c.one("select to_regclass('public.ai_bootstrap_authorizations')") is None
        assert c.one("select count(*) from pg_proc where proname = any($1::text[])", list(K2_FUNCTIONS)) == 0
    finally:
        c.close()


def k2_objects_exist(db: str) -> bool:
    c = Conn(db)
    try:
        return c.one("select to_regclass('public.ai_bootstrap_authorizations')") is not None
    finally:
        c.close()


# ===================================================================================================================== R-07 at the real path (h9d4 -> head in ONE run)
def test_c1_empty_registry_upgrades_through_all_three_revisions_in_one_run(tpl_h9d4):
    db = new_db("c1", tpl_h9d4)
    r = alembic(db, "upgrade", HEAD)
    assert r.returncode == 0, r.stderr[-1500:]
    assert inventory(db)["revision"] == HEAD and k2_objects_exist(db)


def test_c2_valid_legacy_rows_registered_evaluating_and_a_legitimate_bootstrap_pass(tpl_h9d4):
    db = new_db("c2", tpl_h9d4)
    c = Conn(db)
    v_reg, _ = add_version(c, "registered")
    v_eval, _ = add_version(c, "evaluating")
    v_boot, _ = add_version(c, "active", bootstrap=True, evaluation_status="not_evaluated")
    c.close()
    before = row_fingerprint(db)
    r = alembic(db, "upgrade", HEAD)
    assert r.returncode == 0, r.stderr[-1500:]
    assert row_fingerprint(db) == before, "the migration must not modify a single registry row"
    assert inventory(db)["revision"] == HEAD


@pytest.mark.parametrize("label,status", [("evaluation_passed_without_evidence", "evaluation_passed"), ("approved_without_evidence", "approved"), ("active_without_evidence", "active")])
def test_c3_legacy_rows_without_evidence_stop_the_whole_run_and_change_nothing(tpl_h9d4, label, status):
    db = new_db("c3", tpl_h9d4)
    c = Conn(db)
    vid, key = add_version(c, status)
    valid, _ = add_version(c, "registered")  # a valid neighbour: must NOT be listed
    c.close()
    inv_before, rows_before = inventory(db), row_fingerprint(db)
    r = alembic(db, "upgrade", HEAD)
    out = r.stdout + r.stderr
    assert r.returncode != 0 and "R-07 precheck failed" in out and str(vid) in out and key in out, out[-1500:]
    assert str(valid) not in out, "only offending rows are reported"
    assert "never retires, re-labels, fills in or deletes" in out
    assert inventory(db) == inv_before, "i0e5, j1f6 and k2 all rolled back: revision, tables, triggers, functions, indexes identical"
    assert row_fingerprint(db) == rows_before and "ai_datasets" not in inventory(db)["tables"]


def test_c4_a_soft_reference_to_a_missing_evaluation_run_is_stopped_by_the_existing_orphan_check(tpl_h9d4):
    db = new_db("c4", tpl_h9d4)
    c = Conn(db)
    add_version(c, "approved", passed_run=uuid.uuid4())
    c.close()
    inv_before = inventory(db)
    r = alembic(db, "upgrade", HEAD)
    assert r.returncode != 0 and "hold soft references to evidence that does not exist" in r.stdout + r.stderr
    assert inventory(db) == inv_before


def test_c5_mixed_valid_and_invalid_rows_list_only_the_invalid_and_remediation_allows_a_retry(tpl_h9d4):
    db = new_db("c5", tpl_h9d4)
    c = Conn(db)
    bad1, _ = add_version(c, "evaluation_passed")
    bad2, _ = add_version(c, "active")
    good, _ = add_version(c, "registered")
    boot, _ = add_version(c, "active", bootstrap=True)
    c.close()
    r = alembic(db, "upgrade", HEAD)
    out = r.stdout + r.stderr
    assert r.returncode != 0 and "2 ai_model_versions row(s)" in out and str(bad1) in out and str(bad2) in out and str(good) not in out and str(boot) not in out
    assert inventory(db)["revision"] == H9D4
    # separately approved remediation (done here as the scratch superuser, never by the migration): retire the two rows, then retry the SAME command
    c = Conn(db)
    c.x("update ai_model_versions set status='disabled' where id=$1", bad2)  # active -> disabled
    c.x("update ai_model_versions set status='rejected' where id=$1", bad1)  # evaluation_passed -> rejected
    c.close()
    r2 = alembic(db, "upgrade", HEAD)
    assert r2.returncode == 0, (r2.stdout + r2.stderr)[-1500:]
    assert inventory(db)["revision"] == HEAD


# ===================================================================================================================== R-07 on a database already at j1f6 (every damage class)
def _expect_k2_refusal(tpl: str, build, needle: str):
    db = new_db("c9", tpl)
    c = Conn(db)
    build(c)
    c.close()
    inv_before, rows_before = inventory(db), row_fingerprint(db)
    r = alembic(db, "upgrade", HEAD)
    out = r.stdout + r.stderr
    assert r.returncode != 0 and "R-07 precheck failed" in out and needle in out, out[-1800:]
    assert inventory(db) == inv_before and row_fingerprint(db) == rows_before and inv_before["revision"] == J1F6
    assert_no_k2_objects(db)


def test_c6_approved_row_with_a_reference_to_a_run_that_does_not_exist_broken_foreign_key(tpl_j1f6):
    _expect_k2_refusal(tpl_j1f6, lambda c: add_version(c, "approved", passed_run=uuid.uuid4(), replica=True), "does not exist")


def test_c7_evaluation_passed_without_metrics(tpl_j1f6):
    def build(c):
        vid, _ = add_version(c, "evaluation_passed", replica=True)
        run_id = real_run(c, vid, metrics=False)
        c.x("set session_replication_role = replica"); c.x("update ai_model_versions set passed_run_id=$2 where id=$1", vid, run_id); c.x("set session_replication_role = origin")
    _expect_k2_refusal(tpl_j1f6, build, "lacks essential context")


def test_c8_active_without_an_artifact_digest(tpl_j1f6):
    def build(c):
        vid, _ = add_version(c, "active", digest=None, replica=True)
        c.x("set session_replication_role = replica"); c.x("update ai_model_versions set artifact_sha256=null where id=$1", vid); c.x("set session_replication_role = origin")
    _expect_k2_refusal(tpl_j1f6, build, "without an artifact digest")


def test_c9_training_output_without_training_job_and_dataset_reference(tpl_j1f6):
    def build(c):
        vid, _ = add_version(c, "evaluation_passed", origin="training_output", replica=True)
        run_id = real_run(c, vid)
        c.x("set session_replication_role = replica"); c.x("update ai_model_versions set passed_run_id=$2 where id=$1", vid, run_id); c.x("set session_replication_role = origin")
    _expect_k2_refusal(tpl_j1f6, build, "training_output without its training job")


def test_c10_evaluation_run_with_a_failing_verdict(tpl_j1f6):
    def build(c):
        vid, _ = add_version(c, "approved", replica=True)
        run_id = real_run(c, vid, verdict="fail")
        c.x("set session_replication_role = replica"); c.x("update ai_model_versions set passed_run_id=$2 where id=$1", vid, run_id); c.x("set session_replication_role = origin")
    _expect_k2_refusal(tpl_j1f6, build, "has no PASS verdict")


def test_c11_retired_row_whose_history_shows_approval_but_has_no_evidence(tpl_j1f6):
    def build(c):
        vid, _ = add_version(c, "disabled", replica=True)
        c.x("set session_replication_role = replica")
        c.x("insert into ai_model_status_events (id,version_id,from_status,to_status,reason) values (gen_random_uuid(),$1,'approved','active','legacy')", vid)
        c.x("set session_replication_role = origin")
    _expect_k2_refusal(tpl_j1f6, build, "status history shows")


def test_c12_bootstrap_row_that_claims_evaluation(tpl_j1f6):
    _expect_k2_refusal(tpl_j1f6, lambda c: add_version(c, "active", bootstrap=True, evaluation_status="passed", replica=True), "bootstrap row must be not_evaluated")


def test_c13_a_genuinely_evaluated_approved_row_is_accepted_and_untouched(tpl_j1f6):
    db = new_db("c13", tpl_j1f6)
    c = Conn(db)
    vid, _ = add_version(c, "evaluation_passed", replica=True)
    run_id = real_run(c, vid)
    c.x("set session_replication_role = replica"); c.x("update ai_model_versions set passed_run_id=$2, status='approved' where id=$1", vid, run_id); c.x("set session_replication_role = origin")
    c.close()
    before = row_fingerprint(db)
    r = alembic(db, "upgrade", HEAD)
    assert r.returncode == 0, (r.stdout + r.stderr)[-1500:]
    assert row_fingerprint(db) == before and inventory(db)["revision"] == HEAD


# ===================================================================================================================== rollback v2 and fresh-database paths
def test_r1_fresh_empty_database_upgrades_base_to_head_and_matches_the_stepwise_result():
    a = new_db("fresh_a")
    assert alembic(a, "upgrade", HEAD).returncode == 0
    b = new_db("fresh_b")
    for rev in (H9D4, J1F6, HEAD):
        assert alembic(b, "upgrade", rev).returncode == 0
    ia, ib = inventory(a), inventory(b)
    assert ia == ib and ia["revision"] == HEAD and len(ia["tables"]) == 66


def test_r2_rollback_v2_full_downgrade_head_to_h9d4_restores_the_original_inventory_and_is_repeatable(tpl_h9d4):
    db = new_db("rb2")
    assert alembic(db, "upgrade", H9D4).returncode == 0
    base = inventory(db)
    assert alembic(db, "upgrade", HEAD).returncode == 0 and inventory(db)["revision"] == HEAD
    for round_no in (1, 2):  # up and down twice: downgrade/upgrade are repeatable
        r = alembic(db, "downgrade", H9D4)
        assert r.returncode == 0, (r.stdout + r.stderr)[-1500:]
        assert inventory(db) == base, f"round {round_no}: downgrade to h9d4 must restore the exact inventory (tables, triggers, functions, bodies, indexes)"
        assert alembic(db, "upgrade", HEAD).returncode == 0 and k2_objects_exist(db)


def test_r3_downgrade_of_k2_alone_restores_the_j1f6_state_including_the_registry_guard_text(tpl_j1f6):
    db = new_db("rb3")
    assert alembic(db, "upgrade", J1F6).returncode == 0
    base = inventory(db)
    assert alembic(db, "upgrade", HEAD).returncode == 0
    r = alembic(db, "downgrade", J1F6)
    assert r.returncode == 0 and inventory(db) == base


def test_r4_downgrade_refuses_when_an_authorization_exists_before_any_ddl_and_never_deletes_it(tpl_j1f6):
    db = new_db("rb4")
    assert alembic(db, "upgrade", HEAD).returncode == 0
    c = Conn(db)
    c.x("insert into ai_bootstrap_authorizations (model_key,artifact_ref,artifact_digest,approval_reference,operator_note) values ('k','a:b',$1,'CR-1','n')", H64)
    c.close()
    before = inventory(db)
    for target in (J1F6, H9D4):
        r = alembic(db, "downgrade", target)
        out = r.stdout + r.stderr
        assert r.returncode != 0 and "REFUSING DOWNGRADE of k2g7b9d1e4f6" in out
        assert inventory(db) == before, "the refusal rolls back the whole run"
    c = Conn(db)
    assert c.one("select count(*) from ai_bootstrap_authorizations") == 1
    c.close()


def test_r5_digest_shape_negative_the_authorization_table_refuses_malformed_digests(tpl_j1f6):
    db = new_db("dig")
    assert alembic(db, "upgrade", HEAD).returncode == 0
    ins = "insert into ai_bootstrap_authorizations (model_key,artifact_ref,artifact_digest,approval_reference,operator_note) values ('k','a:b',$1,'CR-1','n')"
    bad = ["", "abc", "sha256:abc", "g" * 64, "A" * 64, "sha256:" + "A" * 64, "a" * 63, "a" * 65, "sha256:" + "a" * 63, "sha512:" + "a" * 64, " " + "a" * 64, "a" * 64 + "\n", "fake-digest"]
    c = Conn(db)
    for d in bad:
        with pytest.raises(asyncpg.exceptions.CheckViolationError):
            c.x(ins, d)
    assert c.one("select count(*) from ai_bootstrap_authorizations") == 0
    c.x(ins, "a" * 64)
    c.x("update ai_model_versions set status=status where false")
    c.close()
    db2 = new_db("dig2")
    assert alembic(db2, "upgrade", HEAD).returncode == 0
    c = Conn(db2)
    c.x(ins, "sha256:" + "a" * 64)  # the prefixed form is accepted, and equal to the bare form for matching
    assert c.one("select count(*) from ai_bootstrap_authorizations") == 1
    c.close()


# ===================================================================================================================== external preflight (read-only report before the upgrade)
PREFLIGHT = APP / "alembic" / "preflight" / "r07_legacy_rows_report.sql"


def preflight(db: str) -> list:
    sql = PREFLIGHT.read_text(encoding="utf-8")
    c = Conn(db)
    try:
        return c.rows(sql.rstrip().rstrip(";"))
    finally:
        c.close()


def test_p1_preflight_report_on_a_clean_registry_is_empty_and_read_only(tpl_h9d4):
    db = new_db("p1", tpl_h9d4)
    c = Conn(db)
    add_version(c, "registered")
    add_version(c, "active", bootstrap=True)
    c.close()
    before = row_fingerprint(db)
    assert preflight(db) == []
    assert row_fingerprint(db) == before
    assert not re_search_write(PREFLIGHT.read_text(encoding="utf-8")), "the preflight must be a single read-only SELECT"


def re_search_write(sql: str) -> bool:
    import re

    body = re.sub(r"--[^\n]*", "", sql)
    body = re.sub(r"'[^']*'", "''", body)  # keywords inside quoted messages are text, not statements
    return bool(re.search(r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|TRUNCATE|CREATE|GRANT|REVOKE)\b", body, re.I))


def test_p2_preflight_lists_exactly_the_rows_the_upgrade_would_refuse(tpl_h9d4):
    db = new_db("p2", tpl_h9d4)
    c = Conn(db)
    bad = {add_version(c, s)[0]: s for s in ("evaluation_passed", "approved", "active")}
    soft, _ = add_version(c, "approved", passed_run=uuid.uuid4())
    good_a, _ = add_version(c, "registered")
    good_b, _ = add_version(c, "evaluating")
    good_c, _ = add_version(c, "active", bootstrap=True)
    c.close()
    rows = preflight(db)
    listed = {r["id"]: r["finding"] for r in rows}
    assert set(listed) == set(bad) | {soft}, listed
    assert all(f.startswith(("A:", "A/C:")) for f in listed.values())
    assert good_a not in listed and good_b not in listed and good_c not in listed
    r = alembic(db, "upgrade", HEAD)
    assert r.returncode != 0, "and the upgrade really refuses this database"
    # after the owner's separately approved remediation the report is empty and the upgrade passes
    c = Conn(db)
    for vid in listed:
        c.x("update ai_model_versions set status='disabled' where id=$1 and status in ('approved','active')", vid)
        c.x("update ai_model_versions set status='rejected' where id=$1 and status = 'evaluation_passed'", vid)
        c.x("update ai_model_versions set passed_run_id = null where id=$1", vid)
    c.close()
    assert [r["id"] for r in preflight(db)] == [], preflight(db)
    r2 = alembic(db, "upgrade", HEAD)
    assert r2.returncode == 0, (r2.stdout + r2.stderr)[-1200:]
