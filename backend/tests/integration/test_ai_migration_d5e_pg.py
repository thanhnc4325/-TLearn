"""Day 5 remediation of migrations i0e5f7a9c1d3 / j1f6a8b0d2e4, tested against an ISOLATED throwaway PostgreSQL server.

SAFETY: runs only when D5_ADMIN_DSN points at the host named by D5_EXPECT_HOST (the dedicated container tlearn-day5e-scratch-pg on its own docker
network). Every database it touches is created here and named scratch_shared_d5e_*; it never connects to dev / staging / UAT / production. The tests
drive the real `alembic` CLI (subprocess) and plain SQL through asyncpg -- no ORM, so a constraint can only pass if the DATABASE enforces it."""
import asyncio
import hashlib
import json
import os
import re
import subprocess
import uuid
from pathlib import Path
from urllib.parse import urlparse

import asyncpg
import pytest

ADMIN = os.environ.get("D5_ADMIN_DSN")
EXPECT = os.environ.get("D5_EXPECT_HOST")
pytestmark = pytest.mark.skipif(
    not (ADMIN and EXPECT in ("tlearn-day5e-scratch-pg", "tlearn-day5m-scratch-pg") and urlparse(ADMIN).hostname == EXPECT),
    reason="needs the isolated Day-5 scratch server (D5_ADMIN_DSN / D5_EXPECT_HOST)",
)
H9D4, CORE, HEAD = "h9d4f6b8c3e5a", "i0e5f7a9c1d3", "j1f6a8b0d2e4"
APP = Path("/app")
TABLES = ("ai_datasets", "ai_dataset_versions", "ai_dataset_items", "ai_training_jobs", "ai_training_events", "ai_evaluation_runs", "speaking_evaluation_runs")
FKS = ("fk_ai_model_versions_passed_run", "fk_ai_model_versions_training_run", "fk_ai_model_versions_dataset_version", "fk_ai_model_status_events_evaluation_run")
H64 = "a" * 64


# ----------------------------------------------------------------------------------------------------------------------------------- plumbing
def dsn(db: str) -> str:
    assert db.startswith("scratch_shared_d5e_"), "refusing: not a Day-5 scratch database"
    p = urlparse(ADMIN)
    return p._replace(path=f"/{db}").geturl()


_LOOP = asyncio.new_event_loop()  # ONE loop for the whole module: an asyncpg connection is bound to the loop that created it


def run(coro):
    return _LOOP.run_until_complete(coro)


async def _admin(sql: str):
    c = await asyncpg.connect(ADMIN)
    try:
        return await c.execute(sql)
    finally:
        await c.close()


def alembic(db: str, *args: str) -> subprocess.CompletedProcess:
    assert db.startswith("scratch_shared_d5e_")
    env = {**os.environ, "DATABASE_URL": dsn(db).replace("postgresql://", "postgresql+asyncpg://")}
    return subprocess.run(["alembic", *args], cwd=APP, env=env, capture_output=True, text=True, timeout=600)


def new_db(prefix: str, template: str | None = None) -> str:
    name = f"scratch_shared_d5e_{prefix}_{uuid.uuid4().hex[:8]}"
    run(_admin(f'CREATE DATABASE "{name}"' + (f' TEMPLATE "{template}"' if template else "")))
    return name


@pytest.fixture(scope="session")
def tpl_head() -> str:
    db = new_db("tplhead")
    r = alembic(db, "upgrade", HEAD)
    assert r.returncode == 0, r.stderr[-2000:]
    return db


@pytest.fixture(scope="session")
def tpl_h9d4() -> str:
    db = new_db("tplh9d4")
    r = alembic(db, "upgrade", H9D4)
    assert r.returncode == 0, r.stderr[-2000:]
    return db


@pytest.fixture
def head_db(tpl_head) -> str:
    return new_db("t", tpl_head)


class Conn:
    """sync facade over one asyncpg connection to a scratch database"""
    def __init__(self, db, user=None, password=None):
        self.db = db
        u = urlparse(dsn(db))
        target = u._replace(netloc=f"{user}:{password}@{u.hostname}:{u.port or 5432}").geturl() if user else dsn(db)
        self.c = run(asyncpg.connect(target))

    def ex(self, sql, *a):
        return run(self.c.execute(sql, *a))

    def one(self, sql, *a):
        return run(self.c.fetchval(sql, *a))

    def rows(self, sql, *a):
        return run(self.c.fetch(sql, *a))

    def bad(self, sql, *a, match: str | None = None, kind=asyncpg.PostgresError):
        """the statement MUST be rejected by the database (and the connection stays usable)"""
        with pytest.raises(kind) as e:
            run(self.c.execute(sql, *a))
        if match:
            assert re.search(match, str(e.value), re.I), f"{e.value!r} !~ {match!r}"
        return e.value

    def close(self):
        run(self.c.close())


@pytest.fixture
def conn(head_db):
    c = Conn(head_db)
    yield c
    c.close()


def uid():
    return uuid.uuid4()


# ----------------------------------------------------------------------------------------------------------------------------------- builders
def mk_user(c, role="student") -> uuid.UUID:
    i = uid()
    label = c.one("select enumlabel from pg_enum e join pg_type t on t.oid=e.enumtypid where t.typname='account_status' order by enumsortorder limit 1")
    c.ex("insert into users (id,email,hashed_password,full_name,role,is_active,account_status) values ($1,$2,'x','t',$3,true,$4)", i, f"{i.hex}@example.com", role, label)
    return i


def mk_dataset(c, *, lock=True) -> uuid.UUID:
    d = uid(); v = uid()
    c.ex("insert into ai_datasets (id,name,task,kind) values ($1,$2,'speaking_rubric_scoring','synthetic_silver')", d, f"d-{d.hex}")
    c.ex("insert into ai_dataset_versions (id,dataset_id,version_no,status) values ($1,$2,1,'draft')", v, d)
    if lock:
        c.ex("update ai_dataset_versions set status='locked', seed=42, item_count=1, content_sha256=$2, locked_at=now() where id=$1", v, H64)
    return v


def mk_job(c, dsv, *, finish="completed") -> uuid.UUID:
    j = uid()
    c.ex("insert into ai_training_jobs (id,dataset_version_id,dataset_sha256,base_model_ref,base_model_revision,config,config_sha256,seed) "
         "values ($1,$2,$3,'Qwen/Qwen3-1.7B','rev','{}'::jsonb,$3,42)", j, dsv, H64)
    if finish:
        c.ex("update ai_training_jobs set status='running' where id=$1", j)
        if finish == "completed":
            c.ex("update ai_training_jobs set status='completed', artifact_sha256=$2, artifact_dir='/runs/x' where id=$1", j, H64)
    return j


def mk_version(c, *, job=None, dsv=None, origin="training_output", digest=H64, fp=None) -> tuple[uuid.UUID, str]:
    base, v = uid(), uid()
    fp = fp or uuid.uuid4().hex * 2
    c.ex("insert into ai_models (id,key,display_name,provider,model_type) values ($1,$2,'b','ollama','base')", base, f"b-{base.hex}")
    mid = uid()
    c.ex("insert into ai_models (id,key,display_name,provider,model_type,base_model_id) values ($1,$2,'m','ollama','fine_tuned',$3)", mid, f"m-{mid.hex}", base)
    c.ex("insert into ai_model_versions (id,model_id,version_label,provider,origin,artifact_ref,artifact_digest,config_sha256,status,evaluation_status,fingerprint,"
         "training_run_ref,dataset_version_ref) values ($1,$2,'v1','ollama',$3,$4,$5,$6,'registered','not_evaluated',$7,$8,$9)",
         v, mid, origin, f"tag-{v.hex[:8]}", digest, H64, fp, job, dsv)
    return v, fp


def mk_run(c, version, fp, dsv, *, digest=H64, verdict="pass", verified=True, finish="completed", subject=None) -> uuid.UUID:
    r = uid()
    c.ex("insert into ai_evaluation_runs (id,model_version_id,subject_ref,subject_digest,dataset_version_id,split,eval_config,eval_config_sha256,label_kind,model_fingerprint) "
         "values ($1,$2,'ollama:x',$3,$4,'val','{}'::jsonb,$5,'silver',$6)", r, version, subject or digest, dsv, H64, fp)
    if finish == "completed":
        c.ex("update ai_evaluation_runs set status='completed', verdict=$2, artifact_digest_verified=$3, metrics='{}'::jsonb, item_count=1, finished_at=now() where id=$1", r, verdict, verified)
    elif finish == "failed":
        c.ex("update ai_evaluation_runs set status='failed', notes='inference failed' where id=$1", r)
    return r


def to_evaluating(c, v):
    c.ex("update ai_model_versions set status='evaluating', evaluation_status='in_progress' where id=$1", v)


def pass_with(c, v, run_id):
    c.ex("update ai_model_versions set status='evaluation_passed', evaluation_status='passed', passed_run_id=$2 where id=$1", v, run_id)


def full_chain(c):
    """job -> locked dataset -> version -> evaluating -> a valid completed PASS run; returns the pieces (NOT yet passed)"""
    dsv = mk_dataset(c); job = mk_job(c, dsv)
    v, fp = mk_version(c, job=job, dsv=dsv)
    to_evaluating(c, v)
    return dsv, job, v, fp


def snapshot(c):
    """row counts + content hash of every table that could hold evidence (used to prove a refused downgrade changed nothing)"""
    out = {}
    for t in (*TABLES, "ai_model_versions", "ai_model_status_events", "users", "speaking_submissions"):
        out[t] = c.one(f"select count(*)::text || ':' || coalesce(md5(string_agg(x::text, '|' order by x::text)), '') from {t} x")
    return out


def objects(db):
    c = Conn(db)
    try:
        return {
            "tables": sorted(r[0] for r in c.rows("select tablename from pg_tables where schemaname='public'")),
            "constraints": sorted(r[0] for r in c.rows("select conname from pg_constraint where connamespace='public'::regnamespace")),
            "triggers": sorted(r[0] for r in c.rows("select tgname from pg_trigger where not tgisinternal")),
            "functions": sorted(r[0] for r in c.rows("select proname from pg_proc where pronamespace='public'::regnamespace")),
            "indexes": sorted(r[0] for r in c.rows("select indexname from pg_indexes where schemaname='public'")),
        }
    finally:
        c.close()


# ----------------------------------------------------------------------------------------------------------------------------------- upgrade
def test_single_alembic_head_and_fresh_database_is_at_head(head_db):
    r = alembic(head_db, "heads")
    assert r.returncode == 0 and r.stdout.count("(head)") == 1  # exactly ONE head (the Day-5/Master-3 era head m4i9e1g3b5d7 is HEAD below; later revisions n5..r9 follow it and have their own tests)
    c = Conn(head_db)
    try:
        assert c.one("select version_num from alembic_version") == HEAD
        assert set(TABLES) <= {r[0] for r in c.rows("select tablename from pg_tables where schemaname='public'")}
        assert set(FKS) <= {r[0] for r in c.rows("select conname from pg_constraint where contype='f'")}
        assert all(c.one("select convalidated from pg_constraint where conname=$1", n) for n in FKS), "foreign keys must be VALIDATED"
        assert {"ai_evaluation_runs_guard", "speaking_evaluation_runs_guard"} <= {r[0] for r in c.rows("select tgname from pg_trigger where not tgisinternal")}
    finally:
        c.close()


def test_upgrade_from_the_applied_revision_preserves_existing_registry_rows(tpl_h9d4):
    """h9d4f6b8c3e5a is the revision of the shared application databases; i0e5/j1f6 must apply on top of it without touching existing rows."""
    db = new_db("up", tpl_h9d4)
    c = Conn(db)
    base, mid, v = uid(), uid(), uid()
    c.ex("insert into ai_models (id,key,display_name,provider,model_type) values ($1,'baseline','b','ollama','base')", base)
    c.ex("insert into ai_model_versions (id,model_id,version_label,provider,origin,artifact_ref,artifact_digest,config_sha256,status,evaluation_status,fingerprint,bootstrap,is_baseline) "
         "values ($1,$2,'v1','ollama','external_pull','qwen3:8b',$3,$4,'active','not_evaluated',$5,true,true)", v, base, "d" * 64, H64, "f" * 64)
    before = c.one("select md5(x::text) from ai_model_versions x where id=$1", v)
    c.close()
    r = alembic(db, "upgrade", HEAD)
    assert r.returncode == 0, r.stderr[-1500:]
    c = Conn(db)
    try:
        assert c.one("select version_num from alembic_version") == HEAD
        assert c.one("select md5(x::text) from ai_model_versions x where id=$1", v) == before, "the existing registry row must be untouched"
        assert "ai_check_passed_run" in c.one("select prosrc from pg_proc where proname='ai_model_versions_guard'")
        # the bootstrap baseline (ACTIVE, no evidence) can still be disabled and re-enabled: the new guard must not break the existing flow
        c.ex("update ai_model_versions set status='disabled', disabled_at=now(), disabled_reason='t' where id=$1", v)
        c.ex("update ai_model_versions set status='approved' where id=$1", v)
    finally:
        c.close()


def test_empty_database_upgrade_downgrade_upgrade_roundtrip(tpl_head):
    db = new_db("rt", tpl_head)
    first = objects(db)
    r = alembic(db, "downgrade", H9D4)
    assert r.returncode == 0, r.stderr[-1500:]
    down = objects(db)
    assert not (set(TABLES) & set(down["tables"])) and not (set(FKS) & set(down["constraints"])), "downgrade must remove the new objects"
    assert "ai_training_jobs_guard" not in down["functions"] and "ai_check_passed_run" not in down["functions"]
    # the ORIGINAL registry guard is back, byte for byte
    from importlib.util import module_from_spec, spec_from_file_location
    sp = spec_from_file_location("a1c4", next((APP / "alembic" / "versions").glob("a1c4e9d27b30_*.py")))
    m = module_from_spec(sp); sp.loader.exec_module(m)
    original_body = re.search(r"\$\$(.*)\$\$", m.GUARD_FN, re.S).group(1)
    c = Conn(db)
    try:
        assert c.one("select prosrc from pg_proc where proname='ai_model_versions_guard'") == original_body
        assert c.one("select version_num from alembic_version") == H9D4
    finally:
        c.close()
    r = alembic(db, "upgrade", HEAD)
    assert r.returncode == 0, r.stderr[-1500:]
    assert objects(db) == first, "upgrade -> downgrade -> upgrade must reproduce exactly the same objects"


# ----------------------------------------------------------------------------------------------------------------------------------- M-1 foreign keys
def test_registry_evidence_foreign_keys_reject_invalid_references(conn):
    ghost = uid()
    dsv = mk_dataset(conn); job = mk_job(conn, dsv)
    v, fp = mk_version(conn, job=job, dsv=dsv)
    # a version cannot be REGISTERED pointing at a job / dataset version that does not exist
    base, mid, v2 = uid(), uid(), uid()
    conn.ex("insert into ai_models (id,key,display_name,provider,model_type) values ($1,$2,'b','ollama','base')", base, f"b-{base.hex}")
    ins = ("insert into ai_model_versions (id,model_id,version_label,provider,origin,artifact_ref,config_sha256,status,evaluation_status,fingerprint,{col}) "
           "values ($1,$2,'v1','ollama','external_pull',$3,$4,'registered','not_evaluated',$5,$6)")
    for col in ("training_run_ref", "dataset_version_ref"):
        conn.bad(ins.format(col=col), uid(), base, f"t-{uid().hex[:6]}", H64, H64, ghost, match="foreign key|violates")
    to_evaluating(conn, v)
    conn.bad("update ai_model_versions set status='evaluation_passed', passed_run_id=$2 where id=$1", v, ghost, match="foreign key|does not exist|violates")
    conn.bad("insert into ai_model_status_events (id,version_id,to_status,evaluation_run_id) values ($1,$2,'evaluating',$3)", uid(), v, ghost, match="foreign key|violates")
    # valid references are accepted
    conn.ex("insert into ai_model_status_events (id,version_id,to_status) values ($1,$2,'evaluating')", uid(), v)
    run_ok = mk_run(conn, v, fp, dsv)
    conn.ex("insert into ai_model_status_events (id,version_id,to_status,evaluation_run_id) values ($1,$2,'evaluation_passed',$3)", uid(), v, run_ok)


def test_referenced_evidence_cannot_be_deleted_or_truncated(conn):
    dsv, job, v, fp = full_chain(conn)
    run_id = mk_run(conn, v, fp, dsv)
    pass_with(conn, v, run_id)
    conn.bad("delete from ai_evaluation_runs where id=$1", run_id, match="cannot be deleted")
    conn.bad("delete from ai_training_jobs where id=$1", job, match="cannot be deleted")
    conn.bad("delete from ai_dataset_versions where id=$1", dsv, match="cannot be deleted")
    for t in TABLES:
        conn.bad(f"truncate {t} cascade", match="TRUNCATE is not allowed")


@pytest.mark.parametrize("case", ["wrong_version", "not_completed", "verdict_fail", "digest_not_verified", "fingerprint_mismatch", "subject_digest_mismatch", "dataset_not_locked"])
def test_evaluation_passed_is_refused_unless_the_evidence_is_this_exact_versions_passing_run(conn, case):
    dsv, job, v, fp = full_chain(conn)
    other, other_fp = mk_version(conn, job=job, dsv=dsv)
    if case == "wrong_version":
        run_id = mk_run(conn, other, other_fp, dsv)
    elif case == "not_completed":
        run_id = mk_run(conn, v, fp, dsv, finish=None)
    elif case == "verdict_fail":
        run_id = mk_run(conn, v, fp, dsv, verdict="fail")
    elif case == "digest_not_verified":
        run_id = mk_run(conn, v, fp, dsv, verified=False)
    elif case == "fingerprint_mismatch":
        run_id = mk_run(conn, v, "9" * 64, dsv)
    elif case == "subject_digest_mismatch":
        run_id = mk_run(conn, v, fp, dsv, subject="b" * 64)
    else:  # dataset_not_locked
        run_id = mk_run(conn, v, fp, mk_dataset(conn, lock=False))
    conn.bad("update ai_model_versions set status='evaluation_passed', passed_run_id=$2 where id=$1", v, run_id, kind=asyncpg.IntegrityConstraintViolationError)
    assert conn.one("select status::text from ai_model_versions where id=$1", v) == "evaluating", "a refused transition must leave the version unchanged"


def test_valid_approval_path_and_passed_run_is_write_once(conn):
    dsv, job, v, fp = full_chain(conn)
    run_id = mk_run(conn, v, fp, dsv)
    conn.bad("update ai_model_versions set status='evaluation_passed' where id=$1", v, match="requires the passed evaluation run")
    pass_with(conn, v, run_id)
    conn.ex("update ai_model_versions set status='approved', approved_at=now() where id=$1", v)
    other_run = mk_run(conn, v, fp, dsv)
    conn.bad("update ai_model_versions set passed_run_id=$2 where id=$1", v, other_run, match="write-once")
    # the original registry rules still hold (identity frozen, approved only from evaluation_passed ...)
    conn.bad("update ai_model_versions set artifact_digest='c'||substr(artifact_digest,2) where id=$1", v, match="immutable")
    conn.bad("delete from ai_model_versions where id=$1", v, match="cannot be deleted")
    v2, _ = mk_version(conn, job=job, dsv=dsv)
    conn.bad("update ai_model_versions set status='approved' where id=$1", v2, match="approved is reachable only from")


def test_training_output_must_come_from_a_completed_job_on_the_same_dataset_version(conn):
    dsv = mk_dataset(conn); other_dsv = mk_dataset(conn)
    running = mk_job(conn, dsv, finish="running")
    done = mk_job(conn, dsv)
    with pytest.raises(asyncpg.IntegrityConstraintViolationError, match="completed training job"):
        mk_version(conn, job=running, dsv=dsv)
    with pytest.raises(asyncpg.IntegrityConstraintViolationError, match="dataset version of the referenced training job"):
        mk_version(conn, job=done, dsv=other_dsv)
    mk_version(conn, job=done, dsv=dsv)  # the consistent combination is accepted
    mk_version(conn, job=running, dsv=dsv, origin="training_checkpoint")  # a checkpoint of a running job is legitimate


# ----------------------------------------------------------------------------------------------------------------------------------- M-2 immutability / audit
def test_evaluation_run_in_progress_freezes_identity_finished_runs_are_immutable_failures_keep_evidence(conn):
    dsv, job, v, fp = full_chain(conn)
    r = mk_run(conn, v, fp, dsv, finish=None)
    for col, val in (("subject_digest", "'b'||substr(subject_digest,2)"), ("model_fingerprint", "'1'||substr(model_fingerprint,2)"), ("split", "'test'"),
                     ("eval_config_sha256", "'c'||substr(eval_config_sha256,2)"), ("label_kind", "'gold'")):
        conn.bad(f"update ai_evaluation_runs set {col}={val} where id=$1", r, match="immutable from INSERT")
    conn.bad("update ai_evaluation_runs set model_version_id=$2 where id=$1", r, mk_version(conn, job=job, dsv=dsv)[0], match="immutable from INSERT")
    conn.ex("update ai_evaluation_runs set item_count=30, metrics='{\"x\":1}'::jsonb where id=$1", r)  # execution output is allowed while in progress
    conn.bad("update ai_evaluation_runs set verdict='pass' where id=$1", r, match="verdict_when_completed|violates")  # a verdict needs status completed
    conn.ex("update ai_evaluation_runs set status='completed', verdict='pass', artifact_digest_verified=true where id=$1", r)
    conn.bad("update ai_evaluation_runs set notes='changed' where id=$1", r, match="immutable")
    conn.bad("delete from ai_evaluation_runs where id=$1", r, match="cannot be deleted")
    # failed evidence: a failed run must say why, is retained, and is immutable
    f = mk_run(conn, v, fp, dsv, finish=None)
    conn.bad("update ai_evaluation_runs set status='failed' where id=$1", f, match="failed_has_notes|violates")
    conn.ex("update ai_evaluation_runs set status='failed', notes='GPU lost' where id=$1", f)
    assert conn.one("select notes from ai_evaluation_runs where id=$1", f) == "GPU lost"
    conn.bad("update ai_evaluation_runs set notes='rewritten' where id=$1", f, match="immutable")
    conn.bad("insert into ai_evaluation_runs (model_version_id,subject_ref,subject_digest,dataset_version_id,split,eval_config,eval_config_sha256,label_kind) "
             "values ($1,'x','d',$2,'val','{}'::jsonb,'h','silver')", v, dsv, match="fingerprint|violates")  # a run for a version must carry its fingerprint


def _speaking_row(c):
    u = mk_user(c); s = uid()
    c.ex("insert into speaking_submissions (id,user_id,topic,audio_file_path,status,submitted_at) values ($1,$2,'t','/a.wav','processing',now())", s, u)
    return s, u


def _binding(c, v):
    """an ACTIVE-bound option for model_option_id (needs a registry binding row)"""
    opt = f"opt-{uid().hex[:10]}"
    c.ex("insert into ai_model_task_bindings (id,public_option_id,task,version_id) values ($1,$2,'speaking_submission_eval',$3)", uid(), opt, v)
    return opt


def test_speaking_evaluation_run_audit_rules(conn):
    dsv, job, v, fp = full_chain(conn)
    opt = _binding(conn, v)
    s, u = _speaking_row(conn)
    sha = "e" * 64
    run_id = uid()
    conn.ex("insert into speaking_evaluation_runs (id,submission_id,user_id,requested_model_version_id,model_option_id,prompt_profile,prompt_hash,serialization_version,schema_hash,generation_options) "
            "values ($1,$2,$3,$4,$5,'compact_v2',$6,'serving_sorted_v1',$6,'{\"temperature\":0,\"seed\":1}'::jsonb)", run_id, s, u, v, opt, sha)
    # the decision recorded at request creation cannot be rewritten while the run is in progress
    for col, val in (("prompt_profile", "'production_long'"), ("prompt_hash", "'f'||substr(prompt_hash,2)"), ("serialization_version", "'x'"),
                     ("schema_hash", "'f'||substr(schema_hash,2)"), ("generation_options", "'{}'::jsonb"), ("model_option_id", "null"), ("requested_model_version_id", "null")):
        conn.bad(f"update speaking_evaluation_runs set {col}={val} where id=$1", run_id, match="immutable")
    # one live run per submission
    conn.bad("insert into speaking_evaluation_runs (submission_id) values ($1)", s, match="uq_speaking_evaluation_runs_live_submission|duplicate")
    # fallback facts: reason required iff fallback_used; set once
    conn.bad("update speaking_evaluation_runs set fallback_used=true where id=$1", run_id, match="fallback_reason")
    conn.bad("update speaking_evaluation_runs set fallback_reason='x' where id=$1", run_id, match="fallback_reason")
    conn.ex("update speaking_evaluation_runs set actual_model_ref='tlearn-student-v3', actual_model_digest=$2, actual_model_version_id=$3 where id=$1", run_id, H64, v)
    conn.bad("update speaking_evaluation_runs set actual_model_ref='qwen3:8b' where id=$1", run_id, match="set once")
    # a completed run must carry the audit facts; completing without them is refused
    conn.ex("update speaking_evaluation_runs set status='completed', completed_at=now(), latency_ms=1200 where id=$1", run_id)
    conn.bad("update speaking_evaluation_runs set latency_ms=1 where id=$1", run_id, match="immutable")
    conn.bad("delete from speaking_evaluation_runs where id=$1", run_id, match="cannot be deleted")
    s2, u2 = _speaking_row(conn)
    r2 = uid()
    conn.ex("insert into speaking_evaluation_runs (id,submission_id,user_id) values ($1,$2,$3)", r2, s2, u2)
    conn.bad("update speaking_evaluation_runs set status='completed', completed_at=now() where id=$1", r2, match="completed_audit|violates")
    conn.bad("update speaking_evaluation_runs set status='failed' where id=$1", r2, match="failed_has_error|violates")
    conn.ex("update speaking_evaluation_runs set status='failed', error='provider timeout' where id=$1", r2)
    conn.bad("update speaking_evaluation_runs set error='rewritten' where id=$1", r2, match="immutable")
    # a failed run frees the submission for a retry (still audited, never rewritten)
    conn.ex("insert into speaking_evaluation_runs (id,submission_id,user_id) values ($1,$2,$3)", uid(), s2, u2)
    # hash columns must be real sha256 hex
    s3, u3 = _speaking_row(conn)
    conn.bad("insert into speaking_evaluation_runs (submission_id,user_id,prompt_hash) values ($1,$2,'not-a-hash')", s3, u3, match="prompt_hash|violates")
    # an unknown model option is refused by the foreign key
    conn.bad("insert into speaking_evaluation_runs (submission_id,user_id,model_option_id) values ($1,$2,'no-such-option')", s3, u3, match="foreign key|violates")
    # fallback recorded correctly
    conn.ex("insert into speaking_evaluation_runs (submission_id,user_id,fallback_used,fallback_reason) values ($1,$2,true,'student model disabled')", s3, u3)


# ----------------------------------------------------------------------------------------------------------------------------------- M-3 safe downgrade
def _evidence(c, kind: str):
    if kind == "dataset":
        mk_dataset(c, lock=False)
    elif kind == "training_job":
        mk_job(c, mk_dataset(c), finish="running")
    elif kind == "evaluation_run":
        dsv, job, v, fp = full_chain(c)
        mk_run(c, v, fp, dsv)
    elif kind == "approval":
        dsv, job, v, fp = full_chain(c)
        run_id = mk_run(c, v, fp, dsv)
        pass_with(c, v, run_id)
        c.ex("update ai_model_versions set status='approved' where id=$1", v)
    elif kind == "resume_lineage":
        dsv = mk_dataset(c)
        parent = mk_job(c, dsv, finish="running")
        c.ex("update ai_training_jobs set status='cancelled' where id=$1", parent)
        child = uid()
        c.ex("insert into ai_training_jobs (id,dataset_version_id,dataset_sha256,base_model_ref,base_model_revision,config,config_sha256,seed,parent_job_id,resume_from_step,resume_checkpoint_sha256) "
             "values ($1,$2,$3,'Qwen/Qwen3-1.7B','rev','{}'::jsonb,$3,42,$4,10,$3)", child, dsv, H64, parent)
    elif kind == "speaking_run":
        s, u = _speaking_row(c)
        c.ex("insert into speaking_evaluation_runs (submission_id,user_id) values ($1,$2)", s, u)


@pytest.mark.parametrize("kind", ["dataset", "training_job", "evaluation_run", "approval", "resume_lineage", "speaking_run"])
def test_downgrade_refuses_when_protected_evidence_exists_and_changes_nothing(tpl_head, kind):
    db = new_db("dg", tpl_head)
    c = Conn(db)
    _evidence(c, kind)
    before = snapshot(c); objs_before = objects(db)
    c.close()
    r = alembic(db, "downgrade", H9D4)
    assert r.returncode != 0, "downgrade must be refused"
    msg = r.stdout + r.stderr
    assert "REFUSING DOWNGRADE" in msg and "Nothing was changed" in msg, msg[-1200:]
    c = Conn(db)
    try:
        assert c.one("select version_num from alembic_version") == HEAD, "the revision must not have moved (whole run rolled back)"
        assert snapshot(c) == before, "no row may be changed or removed"
    finally:
        c.close()
    assert objects(db) == objs_before, "not even j1f6's own DDL may have been applied: the refusal rolls back the entire run"


def test_downgrade_of_only_the_lineage_revision_is_refused_by_its_own_check(tpl_head):
    db = new_db("dg2", tpl_head)
    c = Conn(db); _evidence(c, "resume_lineage"); c.close()
    r = alembic(db, "downgrade", CORE)
    assert r.returncode != 0 and "REFUSING DOWNGRADE of j1f6a8b0d2e4" in r.stdout + r.stderr
    c = Conn(db)
    try:
        assert c.one("select count(*) from information_schema.columns where table_name='ai_training_jobs' and column_name='parent_job_id'") == 1
    finally:
        c.close()


def test_downgrade_succeeds_only_when_empty_and_never_touches_unrelated_data(tpl_head):
    db = new_db("dg3", tpl_head)
    c = Conn(db)
    u = mk_user(c, "admin")                              # unrelated data
    base = uid()
    c.ex("insert into ai_models (id,key,display_name,provider,model_type) values ($1,'keep','b','ollama','base')", base)
    snap = {t: c.one(f"select count(*) from {t}") for t in ("users", "ai_models")}
    c.close()
    r = alembic(db, "downgrade", H9D4)
    assert r.returncode == 0, r.stderr[-1500:]
    c = Conn(db)
    try:
        assert {t: c.one(f"select count(*) from {t}") for t in ("users", "ai_models")} == snap
    finally:
        c.close()


def test_sql_mode_contains_the_refusal_as_the_first_statement_of_each_downgrade(head_db):
    r = alembic(head_db, "downgrade", f"{HEAD}:{H9D4}", "--sql")
    out = r.stdout
    assert r.returncode == 0, r.stderr[-800:]
    i_lineage, i_core = out.index("REFUSING DOWNGRADE of j1f6a8b0d2e4"), out.index("REFUSING DOWNGRADE of i0e5f7a9c1d3")
    assert i_lineage < out.index("DROP INDEX ix_ai_training_jobs_parent") and i_core < out.index("DROP TABLE speaking_evaluation_runs")
    assert i_core < out.index("ALTER TABLE ai_model_versions DROP CONSTRAINT")
    # Day-5C F-04: each downgrade takes its ACCESS EXCLUSIVE locks before it counts anything
    assert out.index("LOCK TABLE ai_training_jobs IN ACCESS EXCLUSIVE MODE") < i_lineage
    lock_core = out.index("LOCK TABLE ai_model_versions, ai_model_status_events, ai_datasets, ai_dataset_versions, ai_dataset_items, ai_training_jobs, "
                          "ai_training_events, ai_evaluation_runs, speaking_evaluation_runs IN ACCESS EXCLUSIVE MODE")
    assert lock_core < i_core
    # no statement deletes or truncates rows (function names such as ai_no_truncate_guard are not statements)
    assert not re.search(r"^\s*(DELETE\s+FROM|TRUNCATE)", out, re.I | re.M), "a downgrade must never delete or truncate data"


# =================================================================================================================================== Day 5C
# Written for the Day-5B findings F-01 / F-02 / F-03 / F-04. They are exercised ONLY on the isolated scratch server (module skip above).
D = asyncpg.IntegrityConstraintViolationError


def _valid_chain(c):
    dsv, job, v, fp = full_chain(c)
    run_id = mk_run(c, v, fp, dsv)
    return dsv, job, v, fp, run_id


def _approved(c):
    dsv, job, v, fp, run_id = _valid_chain(c)
    pass_with(c, v, run_id)
    c.ex("update ai_model_versions set status='approved', approved_at=now() where id=$1", v)
    return dsv, job, v, fp, run_id


def _bootstrap(c, *, status="active", origin="external_pull", is_baseline=True, evaluation_status="not_evaluated", digest="d" * 64, ref="qwen3:8b"):
    base, v = uid(), uid()
    c.ex("insert into ai_models (id,key,display_name,provider,model_type) values ($1,$2,'b','ollama','base')", base, f"b-{base.hex}")
    c.ex("insert into ai_model_versions (id,model_id,version_label,provider,origin,artifact_ref,artifact_digest,config_sha256,status,evaluation_status,fingerprint,bootstrap,is_baseline) "
         "values ($1,$2,'baseline','ollama',$3,$10,$4,$5,$6,$7,$8,true,$9)", v, base, origin, digest, H64, status, evaluation_status, "f" * 64, is_baseline, ref)
    return v


@pytest.mark.parametrize("path", ["registered", "evaluating", "evaluation_passed"])
def test_f01_disabled_is_not_a_side_door_to_approval(conn, path):
    """REGISTERED -> DISABLED -> APPROVED (the Day-5B bypass) and its variants: the first hop is refused by the database itself."""
    dsv, job, v, fp, run_id = _valid_chain(conn)
    if path == "registered":
        v, _ = mk_version(conn, job=job, dsv=dsv)
    if path == "evaluation_passed":
        pass_with(conn, v, run_id)
    conn.bad("update ai_model_versions set status='disabled', disabled_at=now(), disabled_reason='x' where id=$1", v, match="disabled is reachable only from approved or active", kind=D)
    if path != "evaluation_passed":   # from evaluation_passed with valid evidence, approval is the legitimate next step
        conn.bad("update ai_model_versions set status='approved' where id=$1", v, kind=D)
    assert conn.one("select status::text from ai_model_versions where id=$1", v) == path


def test_f01_registered_to_approved_or_active_without_evidence_is_rejected(conn):
    dsv, job, v, fp = full_chain(conn)
    r, _ = mk_version(conn, job=job, dsv=dsv)
    conn.bad("update ai_model_versions set status='approved' where id=$1", r, match="approved is reachable only from", kind=D)
    conn.bad("update ai_model_versions set status='active' where id=$1", r, match="active is reachable only from approved", kind=D)
    conn.bad("update ai_model_versions set status='approved' where id=$1", v, match="approved is reachable only from", kind=D)  # evaluating -> approved


def test_f01_direct_sql_cannot_leave_a_non_bootstrap_row_approved_or_active_without_evidence(conn):
    """valid path accepted; every status route afterwards re-validates the SAME write-once evidence; NULL never bypasses"""
    dsv, job, v, fp, run_id = _valid_chain(conn)
    pass_with(conn, v, run_id)
    conn.bad("update ai_model_versions set passed_run_id=null where id=$1", v, match="write-once", kind=D)
    conn.ex("update ai_model_versions set status='approved', approved_at=now() where id=$1", v)
    conn.ex("update ai_model_versions set status='active' where id=$1", v)
    conn.ex("update ai_model_versions set status='disabled', disabled_at=now(), disabled_reason='t' where id=$1", v)
    conn.ex("update ai_model_versions set status='approved' where id=$1", v)
    conn.bad("update ai_model_versions set status='registered' where id=$1", v, match="registered is reachable only from evaluating", kind=D)   # approved -> registered
    conn.ex("update ai_model_versions set status='disabled', disabled_at=now(), disabled_reason='t' where id=$1", v)
    conn.bad("update ai_model_versions set status='registered' where id=$1", v, match="can only be re-approved or archived", kind=D)             # disabled -> registered
    conn.ex("update ai_model_versions set status='approved' where id=$1", v)


def test_f01_evidence_cannot_be_attached_at_insert(conn):
    dsv, job, v, fp, run_id = _valid_chain(conn)
    conn.bad("insert into ai_model_versions (id,model_id,version_label,provider,origin,artifact_ref,config_sha256,status,evaluation_status,fingerprint,passed_run_id) "
             "select gen_random_uuid(), model_id,'v8','ollama','external_pull','y-'||gen_random_uuid(),$2,'registered','not_evaluated',$3,$4 from ai_model_versions where id=$1",
             v, H64, uuid.uuid4().hex * 2, run_id, kind=D, match="cannot be attached at INSERT")


def test_f01_training_output_needs_its_lineage_before_it_can_pass(conn):
    dsv = mk_dataset(conn)
    v, fp = mk_version(conn, origin="training_output")          # may be REGISTERED without refs (legacy shape) ...
    to_evaluating(conn, v)
    run_id = mk_run(conn, v, fp, dsv)
    conn.bad("update ai_model_versions set status='evaluation_passed', evaluation_status='passed', passed_run_id=$2 where id=$1", v, run_id,
             match="needs its training job and dataset version", kind=D)  # ... but can never pass without them


@pytest.mark.parametrize("case", ["ok", "no_item_count", "no_metrics", "no_finished_at"])
def test_f03_pass_run_must_carry_its_essential_context(conn, case):
    dsv, job, v, fp = full_chain(conn)
    r = mk_run(conn, v, fp, dsv, finish=None)
    sets = {"ok": "item_count=5, metrics='{\"n\":5}'::jsonb, finished_at=now()", "no_item_count": "metrics='{}'::jsonb, finished_at=now()",
            "no_metrics": "item_count=5, finished_at=now()", "no_finished_at": "item_count=5, metrics='{}'::jsonb"}[case]
    conn.ex(f"update ai_evaluation_runs set status='completed', verdict='pass', artifact_digest_verified=true, {sets} where id=$1", r)
    if case == "ok":
        pass_with(conn, v, r)
    else:
        conn.bad("update ai_model_versions set status='evaluation_passed', passed_run_id=$2 where id=$1", v, r, match="lacks essential context", kind=D)


def test_f01_bootstrap_exception_is_narrow(conn):
    ok = _bootstrap(conn)                                                         # the legitimate shape the Admin service writes
    conn.ex("update ai_model_versions set status='disabled', disabled_at=now(), disabled_reason='t' where id=$1", ok)
    conn.ex("update ai_model_versions set status='approved' where id=$1", ok)     # the baseline may be re-enabled without a run
    for kw in ({"status": "registered"}, {"is_baseline": False}, {"evaluation_status": "passed"}, {"digest": None}):
        with pytest.raises(asyncpg.PostgresError):
            _bootstrap(conn, ref="x-" + uuid.uuid4().hex[:6], **kw)
    with pytest.raises(asyncpg.PostgresError):                                    # a student / training output can never claim the exception
        _bootstrap(conn, origin="training_output", ref="student-tag")
    with pytest.raises(asyncpg.PostgresError, match="uq_ai_model_versions_one_bootstrap"):   # and the single slot is already used
        _bootstrap(conn, ref="other-tag:1b")
    dsv, job, v, fp = full_chain(conn)
    conn.bad("update ai_model_versions set bootstrap=true where id=$1", v, match="immutable", kind=D)                       # evaluating: identity frozen
    reg, _ = mk_version(conn, job=job, dsv=dsv)
    conn.bad("update ai_model_versions set bootstrap=true where id=$1", reg, match="bootstrap flag", kind=D)                # registered: flag rule
    conn.bad("update ai_model_versions set bootstrap=false where id=$1", ok, match="immutable|bootstrap flag", kind=D)


def test_f01_evidence_cannot_change_after_approval(conn):
    dsv, job, v, fp, run_id = _approved(conn)
    conn.bad("update ai_evaluation_runs set verdict='fail' where id=$1", run_id, match="immutable", kind=D)
    conn.bad("update ai_evaluation_runs set model_fingerprint=$2 where id=$1", run_id, "8" * 64, match="immutable", kind=D)
    conn.bad("delete from ai_evaluation_runs where id=$1", run_id, match="cannot be deleted", kind=D)
    conn.bad("update ai_dataset_versions set content_sha256=$2 where id=$1", dsv, "9" * 64, match="locked dataset version is immutable", kind=D)
    conn.bad("update ai_model_versions set fingerprint=$2 where id=$1", v, "7" * 64, match="immutable", kind=D)


def test_f01_concurrent_approval_and_evidence_mutation_has_a_safe_outcome(head_db):
    """transaction A passes the version (takes FOR SHARE on the run); B tries to flip the run's verdict meanwhile. Whatever the interleaving,
    the run stays PASS and the version keeps valid evidence."""
    c = Conn(head_db)
    dsv, job, v, fp, run_id = _valid_chain(c)

    async def scenario():
        a = await asyncpg.connect(dsn(head_db))
        b = await asyncpg.connect(dsn(head_db))
        try:
            tr = a.transaction()
            await tr.start()
            await a.execute("update ai_model_versions set status='evaluation_passed', evaluation_status='passed', passed_run_id=$2 where id=$1", v, run_id)
            tb = asyncio.ensure_future(b.execute("update ai_evaluation_runs set verdict='fail' where id=$1", run_id))
            await asyncio.sleep(1.0)
            await tr.commit()
            return await asyncio.gather(tb, return_exceptions=True)
        finally:
            await a.close()
            await b.close()

    (outcome,) = run(scenario())
    assert isinstance(outcome, asyncpg.PostgresError), "the verdict change must be refused"
    assert c.one("select verdict from ai_evaluation_runs where id=$1", run_id) == "pass"
    assert c.one("select status::text from ai_model_versions where id=$1", v) == "evaluation_passed"
    c.close()


# ---- F-02 ---------------------------------------------------------------------------------------------------------------------------------------
def test_f02_update_keeps_the_job_dataset_relationship_coherent(conn):
    dsv = mk_dataset(conn)
    other_dsv = mk_dataset(conn)
    done, done2 = mk_job(conn, dsv), mk_job(conn, dsv)
    running = mk_job(conn, dsv, finish="running")
    failed = mk_job(conn, dsv, finish="running")
    conn.ex("update ai_training_jobs set status='failed', failure_reason='boom' where id=$1", failed)
    other_job = mk_job(conn, other_dsv)
    v, _ = mk_version(conn, job=done, dsv=dsv)
    conn.ex("update ai_model_versions set notes='unrelated metadata' where id=$1", v)                     # unrelated update: accepted
    conn.ex("update ai_model_versions set training_run_ref=$2 where id=$1", v, done2)                     # another completed job, same dataset: accepted
    conn.bad("update ai_model_versions set dataset_version_ref=$2 where id=$1", v, other_dsv, match="dataset version of the referenced", kind=D)
    conn.bad("update ai_model_versions set training_run_ref=$2 where id=$1", v, running, match="completed training job", kind=D)
    conn.bad("update ai_model_versions set training_run_ref=$2 where id=$1", v, failed, match="completed training job", kind=D)
    conn.bad("update ai_model_versions set training_run_ref=$2 where id=$1", v, other_job, match="dataset version of the referenced", kind=D)
    conn.bad("update ai_model_versions set training_run_ref=$2, dataset_version_ref=$3 where id=$1", v, running, other_dsv, kind=D)
    assert conn.one("select training_run_ref from ai_model_versions where id=$1", v) == done2


def test_f02_lineage_and_artifact_are_frozen_once_evaluation_starts_and_after_approval(conn):
    dsv, job, v, fp = full_chain(conn)                                                                 # EVALUATING
    other = mk_job(conn, dsv)
    conn.bad("update ai_model_versions set training_run_ref=$2 where id=$1", v, other, match="immutable", kind=D)
    conn.bad("update ai_model_versions set artifact_ref='other' where id=$1", v, match="immutable", kind=D)
    dsv2, job2, v2, fp2, run2 = _approved(conn)                                                        # APPROVED
    conn.bad("update ai_model_versions set training_run_ref=$2 where id=$1", v2, other, match="immutable", kind=D)
    conn.bad("update ai_model_versions set dataset_version_ref=$2 where id=$1", v2, dsv, match="immutable", kind=D)


# ---- F-04 ---------------------------------------------------------------------------------------------------------------------------------------
def test_f04_downgrade_cannot_race_a_concurrent_evidence_insert(tpl_head, monkeypatch):
    """A holds an UNCOMMITTED evidence INSERT. The downgrade must not slip past its check and DROP the table: it waits on the ACCESS EXCLUSIVE lock
    and, with MIGRATION_LOCK_TIMEOUT, fails cleanly. After A commits the row exists and the schema is unchanged."""
    monkeypatch.setenv("MIGRATION_LOCK_TIMEOUT", "3s")
    db = new_db("race", tpl_head)
    before = objects(db)
    a = Conn(db)
    try:
        a.ex("begin")
        a.ex("insert into ai_datasets (id,name,task,kind) values ($1,'race','speaking_rubric_scoring','synthetic_silver')", uid())
        r = alembic(db, "downgrade", H9D4)
        assert r.returncode != 0, "the downgrade must NOT succeed while evidence is being written"
        assert re.search(r"lock timeout|canceling statement due to lock", r.stdout + r.stderr, re.I), (r.stdout + r.stderr)[-800:]
        a.ex("commit")
        assert a.one("select count(*) from ai_datasets") == 1, "no silent data loss"
        assert a.one("select version_num from alembic_version") == HEAD
    finally:
        a.close()
    assert objects(db) == before, "the timed-out downgrade must leave the schema untouched"
    r = alembic(db, "downgrade", H9D4)                                   # evidence now exists: refused by the check, still nothing changed
    assert r.returncode != 0 and "REFUSING DOWNGRADE" in r.stdout + r.stderr
    assert objects(db) == before


# ---- F-06: restricted roles (the earlier rehearsal used a superuser only) ------------------------------------------------------------------------
APP_ROLE, APP_PW, OWNER_ROLE, OWNER_PW = "d5c_app", "d5c-app-pw-only", "d5c_owner", "d5c-owner-pw-only"


def _make_roles():
    run(_admin(f"""DO $$ BEGIN
      IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='{APP_ROLE}') THEN CREATE ROLE {APP_ROLE} LOGIN PASSWORD '{APP_PW}' NOSUPERUSER NOCREATEDB NOCREATEROLE; END IF;
      IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='{OWNER_ROLE}') THEN CREATE ROLE {OWNER_ROLE} LOGIN PASSWORD '{OWNER_PW}' NOSUPERUSER NOCREATEDB NOCREATEROLE; END IF;
    END $$"""))


def test_f06_non_superuser_application_role_is_bound_by_the_guards_and_cannot_remove_them(head_db):
    _make_roles()
    adm = Conn(head_db)
    adm.ex(f'GRANT CONNECT ON DATABASE "{head_db}" TO {APP_ROLE}')
    adm.ex(f"GRANT USAGE ON SCHEMA public TO {APP_ROLE}")
    adm.ex(f"GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA public TO {APP_ROLE}")
    adm.ex(f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {APP_ROLE}")
    dsv, job, v, fp, run_id = _approved(adm)           # evidence prepared by the (owner) setup connection
    assert adm.one(f"select rolsuper from pg_roles where rolname='{APP_ROLE}'") is False
    app = Conn(head_db, APP_ROLE, APP_PW)
    try:
        assert app.one("select current_user") == APP_ROLE and app.one("select rolsuper from pg_roles where rolname=current_user") is False
        # the guards fire for this role (normal application misuse is stopped)
        app.bad("update ai_evaluation_runs set verdict='fail' where id=$1", run_id, match="immutable", kind=D)
        app.bad("update ai_model_versions set passed_run_id=null where id=$1", v, match="write-once", kind=D)
        # it cannot remove the protection: no DELETE/TRUNCATE privilege, not the owner, not a superuser
        app.bad("delete from ai_evaluation_runs where id=$1", run_id, kind=asyncpg.InsufficientPrivilegeError)
        app.bad("truncate ai_evaluation_runs", kind=asyncpg.InsufficientPrivilegeError)
        app.bad("alter table ai_model_versions disable trigger all", kind=asyncpg.InsufficientPrivilegeError, match="must be owner")
        app.bad("alter table ai_model_versions disable trigger ai_model_versions_guard", kind=asyncpg.InsufficientPrivilegeError)
        app.bad("drop table ai_evaluation_runs cascade", kind=asyncpg.InsufficientPrivilegeError, match="must be owner")
        app.bad("drop function ai_check_passed_run(uuid,text,text,text,uuid)", kind=asyncpg.InsufficientPrivilegeError)
        app.bad("set session_replication_role = replica", kind=asyncpg.InsufficientPrivilegeError)
    finally:
        app.close()
    assert adm.one("select count(*) from ai_evaluation_runs where id=$1 and verdict='pass'", run_id) == 1
    adm.close()


def test_f06_a_non_superuser_OWNER_can_disable_the_guards_documented_limitation(head_db):
    """NOT a defect of the migration but the stated limit of trigger-based protection: the table owner (or any superuser) can switch the guards off.
    This test documents that fact so nobody mistakes the triggers for protection against the owner role."""
    _make_roles()
    adm = Conn(head_db)
    adm.ex(f"ALTER TABLE ai_model_versions OWNER TO {OWNER_ROLE}")
    adm.ex(f'GRANT CONNECT ON DATABASE "{head_db}" TO {OWNER_ROLE}')
    owner = Conn(head_db, OWNER_ROLE, OWNER_PW)
    try:
        owner.bad("set session_replication_role = replica", kind=asyncpg.InsufficientPrivilegeError)   # superuser-only even for an owner
        name = owner.one("select tgname from pg_trigger where tgrelid='ai_model_versions'::regclass and tgfoid='ai_model_versions_guard'::regproc")
        owner.ex(f'alter table ai_model_versions disable trigger "{name}"')                              # the owner CAN do this
        assert owner.one("select tgenabled from pg_trigger where tgname=$1", name) in ("D", b"D")
    finally:
        owner.close()
        adm.close()


# =================================================================================================================================== Day 5E
# R-04: concurrent UPDATE of EXISTING evidence while a downgrade runs, plus lock-hold semantics. Disposable databases only.
import importlib.util
import time


def _core():
    spec = importlib.util.spec_from_file_location("mig_core_d5e", next(Path("/app/alembic/versions").glob("i0e5f7a9c1d3_*.py")))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_d5e_u_concurrent_update_of_existing_evidence_blocks_the_downgrade_then_it_is_refused(tpl_head, monkeypatch):
    """Session B holds an UNCOMMITTED UPDATE of an evidence-bearing registry row. The downgrade must wait on its ACCESS EXCLUSIVE lock and time out
    (nothing changed). After B commits, the downgrade is REFUSED by the evidence check, B's committed change is intact and no table was dropped."""
    monkeypatch.setenv("MIGRATION_LOCK_TIMEOUT", "3s")
    db = new_db("upd", tpl_head)
    setup = Conn(db)
    dsv, job, v, fp, run_id = _approved(setup)                      # existing evidence: completed PASS run + approved version
    before = objects(db)
    setup.close()
    b = Conn(db)
    try:
        b.ex("begin")
        b.ex("update ai_model_versions set notes='concurrent-update' where id=$1", v)       # allowed field; row lock + ROW EXCLUSIVE held, uncommitted
        t0 = time.time()
        r = alembic(db, "downgrade", H9D4)
        waited = time.time() - t0
        assert r.returncode != 0 and re.search(r"lock timeout|canceling statement due to lock", r.stdout + r.stderr, re.I), (r.stdout + r.stderr)[-800:]
        assert waited >= 2.5, f"the downgrade must have WAITED for the lock (waited {waited:.1f}s)"
        b.ex("commit")
        assert b.one("select notes from ai_model_versions where id=$1", v) == "concurrent-update", "B's committed update must survive"
        assert b.one("select version_num from alembic_version") == HEAD
    finally:
        b.close()
    assert objects(db) == before, "a timed-out downgrade must leave the schema untouched"
    monkeypatch.delenv("MIGRATION_LOCK_TIMEOUT")
    r = alembic(db, "downgrade", H9D4)
    assert r.returncode != 0 and "REFUSING DOWNGRADE" in r.stdout + r.stderr, "with the lock free the evidence check must refuse"
    c = Conn(db)
    try:
        assert c.one("select count(*) from ai_evaluation_runs where id=$1", run_id) == 1 and c.one("select notes from ai_model_versions where id=$1", v) == "concurrent-update"
        assert c.one("select version_num from alembic_version") == HEAD
    finally:
        c.close()
    assert objects(db) == before


def test_d5e_u2_locks_taken_by_the_downgrade_block_a_concurrent_writer_until_the_transaction_ends(tpl_head):
    """Runs the downgrade's own lock statement and evidence check (taken from the migration module) in session A, keeps the transaction open, and
    shows that session B's INSERT of new evidence cannot proceed until A ends; A then rolls back (as a refusal would) and B's row is the only change."""
    core = _core()
    db = new_db("upd2", tpl_head)
    objs = objects(db)

    async def scenario():
        a = await asyncpg.connect(dsn(db))
        b = await asyncpg.connect(dsn(db))
        try:
            await a.execute("begin")
            await a.execute(core._downgrade_lock_sql())
            await a.execute(core.DOWNGRADE_EVIDENCE_CHECK.strip())          # empty schema: passes, locks stay held
            ins = asyncio.ensure_future(b.execute("insert into ai_datasets (id,name,task,kind) values (gen_random_uuid(),'u2','speaking_rubric_scoring','synthetic_silver')"))
            await asyncio.sleep(1.5)
            blocked = not ins.done()
            waiting = await a.fetchval("select count(*) from pg_stat_activity where datname=current_database() and wait_event_type='Lock'")
            await a.execute("rollback")                                     # transaction ends: B may proceed
            await asyncio.wait_for(ins, 10)
            return blocked, waiting
        finally:
            await a.close()
            await b.close()

    blocked, waiting = run(scenario())
    assert blocked is True and waiting >= 1, "B's INSERT must be blocked by A's ACCESS EXCLUSIVE lock (pg_stat_activity shows a lock wait)"
    c = Conn(db)
    try:
        assert c.one("select count(*) from ai_datasets") == 1 and c.one("select version_num from alembic_version") == HEAD
    finally:
        c.close()
    assert objects(db) == objs


def test_d5e_lock_order_is_the_documented_fixed_order_in_sql_mode(head_db):
    r = alembic(head_db, "downgrade", f"{HEAD}:{H9D4}", "--sql")
    assert r.returncode == 0
    m = re.search(r"LOCK TABLE ([^;]+) IN ACCESS EXCLUSIVE MODE", r.stdout.split("REFUSING DOWNGRADE of j1f6a8b0d2e4")[0] + r.stdout)
    core = _core()
    assert "LOCK TABLE " + ", ".join(core.DOWNGRADE_LOCK_ORDER) + " IN ACCESS EXCLUSIVE MODE" in r.stdout


def test_d5e_app_role_on_a_migrated_database_with_separate_owner(tpl_head):
    """Builds the production-like role layout on a disposable copy: tables owned by a NOLOGIN owner, an application role with SELECT/INSERT/UPDATE only.
    The guards bind the app role, and it cannot weaken them."""
    db = new_db("roles", tpl_head)
    adm = Conn(db)
    adm.ex("do $$ begin if not exists (select 1 from pg_roles where rolname='d5e_t_owner') then create role d5e_t_owner nologin; end if; "
           "if not exists (select 1 from pg_roles where rolname='d5e_t_app') then create role d5e_t_app login password 'x-" + uuid.uuid4().hex[:8] + "'; end if; end $$")
    pw = os.environ["D5E_APP_PW"]
    adm.ex(f"alter role d5e_t_app password '{pw}'")
    adm.ex("do $$ declare t text; begin for t in select tablename from pg_tables where schemaname='public' loop execute format('alter table %I owner to d5e_t_owner', t); end loop; end $$")
    adm.ex(f'grant connect on database "{db}" to d5e_t_app')
    adm.ex("grant usage on schema public to d5e_t_app")
    adm.ex("grant select, insert, update on all tables in schema public to d5e_t_app")
    adm.ex("grant usage, select on all sequences in schema public to d5e_t_app")
    # evidence set up by the superuser harness connection
    dsv, job, v, fp, run_id = _valid_chain(adm)
    app = Conn(db, "d5e_t_app", pw)
    try:
        assert app.one("select rolsuper from pg_roles where rolname=current_user") is False
        pass_with(app, v, run_id)                                                           # the app role can do the legitimate transition ...
        app.ex("update ai_model_versions set status='approved', approved_at=now() where id=$1", v)
        app.bad("update ai_evaluation_runs set verdict='fail' where id=$1", run_id, match="immutable", kind=D)          # ... but guards bind it
        app.bad("update ai_model_versions set status='registered' where id=$1", v, match="registered is reachable only from evaluating", kind=D)
        app.bad("delete from ai_evaluation_runs where id=$1", run_id, kind=asyncpg.InsufficientPrivilegeError)
        app.bad("truncate ai_evaluation_runs", kind=asyncpg.InsufficientPrivilegeError)
        app.bad("alter table ai_model_versions disable trigger all", kind=asyncpg.InsufficientPrivilegeError)
        app.bad("set session_replication_role = replica", kind=asyncpg.InsufficientPrivilegeError)
        app.bad("create table d5e_probe(x int)", kind=asyncpg.InsufficientPrivilegeError)
    finally:
        app.close()
    adm.close()
