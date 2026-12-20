"""Day 5 migration review + remediation, pinned as tests. STATIC ONLY: loads the migration modules (they define constants and the functions
upgrade()/downgrade(); nothing runs), reads files, opens NO database connection and runs NO migration. Database behaviour is tested separately
in tests/integration/test_ai_migration_remediation_pg.py (isolated scratch databases only)."""
import ast
import hashlib
import importlib.util
import re
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory

ALEMBIC = Path(__file__).resolve().parents[2] / "alembic"
VERSIONS = ALEMBIC / "versions"
REGISTRY, CORE, LINEAGE = "a1c4e9d27b30", "i0e5f7a9c1d3", "j1f6a8b0d2e4"
PROGRAM_M4 = "l3h8d0f2a4c6"  # run kinds (design only)
PROGRAM_HEAD = "m4i9e1g3b5d7"  # student shares (applied to Dev 2026-11-14)
CENTER_M3 = "n5j0f2h4c6e8"  # Master 3: Admin AI Center audit events + evaluation request queue (additive)
CENTER_HEAD = "o6k1g3i5d7f9"  # Master 4: runner leases/attempts + training resume request queue (additive)
SYNTHETIC_GOLD_BASE = "t2p6l8n0i2k4"  # Round 7: synthetic gold-label workflow (additive)
GOVERNANCE_BASE = "v4r8n0p2k4m6"  # Round 8: synthetic gold governance (registry / restriction / audit; additive)
READINESS_REV = "w5s9o1q3m5r7"  # Round 9: teacher readiness (assignments / guide acks / skips / human-only labelling; additive)
ATTEMPTS_REV = "x6t0p2r4n6s8"  # Round 10: speaking evaluation attempt audit (append-only retry/attempt rows; additive)
REJECTION_REV = "y7u1q3s5o7t9"  # Round 10: teacher verification rejection (CHECK widened; additive, schema-only)
GOLD_SCOPE_REV = "e3b8z0a2w4c6"  # Round 14: the two-Teacher review workflow is scoped to student samples (two trigger functions)
R17_REV = "f4c9a1b3d5e7"  # Round 17: slide_annotations + append-only ai_daily_limit_settings (additive), follows GOLD_SCOPE_REV
ACCTDEL_REV = "g5d0b2c4e6f8"  # 2026-12-07: admin account deletion (protections + append-only audit + SECURITY DEFINER functions; additive), follows R17_REV
IDENTITY_REV = "i7f2d4e6a8b0"  # 2026-12-08: login identity separated from historical identity (principals, archival), follows PROTECT4_REV
REVIEW_REV = "o5f8h0j2l4n6"  # 2026-12-16: the demo tables become the review stage of Speaking (renamed in place), follows DEMO_REV
DEMO_REV = "n4e7g9i1k3m5"  # 2026-12-15: controlled demo workflow (five separate tables; additive), follows CONSENTLAB_REV
CONSENTLAB_REV = "m3d6f8h0j2l4"  # 2026-12-14: consent & labeling workflow (participation source student_speaking_entry; additive; NOT applied to DEV), follows SECFIX_REV
SECFIX_REV = "k9h4f6a8c0d2"  # 2026-12-13: final security remediation (SoD guard, account audit trail, standing-participation policy lock; additive; NOT applied to DEV), follows LABELING_REV
LABELING_REV = "j8g3e5f7b9c1"  # 2026-12-09: teacher labelling consent (user_consents CHECKs widened; additive; NOT applied to DEV), follows IDENTITY_REV
PROTECT4_REV = "h6e1c3d5f7a9"  # 2026-12-07: protection reduced to 4 kept accounts, Primary Admin rule, refusal audit (additive), follows ACCTDEL_REV
GOLD_REV = "d2a7x9z1v3b5"  # Round 14: purpose-specific consent, two-Teacher gold review + adjudication, adult-verification method (additive)
D9_SEALED_REV = "c1y5v7x9t1z3"  # Round 12: the D9 function honours only SEALED proofs
SEAL_REV = "b0x4u6w8s0y2"  # Round 12: finished-capture seal (a finished session accepts no more chunks; a verified proof is bound to the finished audio)
D9_OPEN_REV = "a9w3s5u7q9v1"  # Round 12: the single function swap that opens D9 on capture integrity (speaker NOT verified)
SYNTHETIC_GOLD_HEAD = "z8v2r4t6p8u0"  # Round 11: trusted capture sessions (D9 track; additive tables, does NOT open D9)
LOGIN_CONSENT_HEAD = "s1o5k7m9h1j3"  # login consents (plan A): append-only user_consents (additive)
PARTICIPATION_HEAD = "r9n4j6l8g0i2"  # final integration round: first-login student participation + submission audit events + teacher rejection (additive)
CONSENT_HEAD = "q8m3i5k7f9h1"  # Master 4.2: consent governance (policy versions + event log, adult attestation, staff consent, audio deletions, replacements)
AUDIT_HEAD = "p7l2h4j6e8g0"  # Master 4 closure: append-only runner audit events written by a database trigger (additive)
DAY5M_HEAD = "k2g7b9d1e4f6"  # Day 5M: R-07 precheck + R-02 authorization + baseline freeze, after j1f6 (Option C)
APPLIED_HEAD = "h9d4f6b8c3e5a"  # revision of the dev / staging / UAT application databases (read-only check, Day 5 review and again after remediation)


def _file(prefix: str) -> Path:
    return next(VERSIONS.glob(f"{prefix}_*.py"))


def _load(prefix: str):
    spec = importlib.util.spec_from_file_location(f"mig_{prefix}", _file(prefix))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def script():
    cfg = Config()
    cfg.set_main_option("script_location", str(ALEMBIC))
    return ScriptDirectory.from_config(cfg)


@pytest.fixture(scope="module")
def core():
    return _load(CORE)


@pytest.fixture(scope="module")
def lineage():
    return _load(LINEAGE)


@pytest.fixture(scope="module")
def registry():
    return _load(REGISTRY)


def _tree(prefix: str) -> ast.Module:
    return ast.parse(_file(prefix).read_text(encoding="utf-8"))


def _func(tree: ast.Module, name: str) -> ast.FunctionDef:
    return next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)


def _op_calls(fn: ast.FunctionDef) -> list[tuple[str, list]]:
    out = []
    for node in ast.walk(fn):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name) and node.func.value.id == "op":
            out.append((node.func.attr, node.args))
    return out


def _norm(sql: str) -> str:
    return re.sub(r"\s+", " ", sql).strip()


# ---- chain -----------------------------------------------------------------------------------------------------------------------------------
def test_single_linear_chain_with_the_two_ai_migrations_at_the_head(script):
    # Day 5M (Option C): i0e5/j1f6 stay untouched; ONE new revision (k2g7b9d1e4f6) follows j1f6 and is the head.
    # Production program (M4, design only, NOT applied): l3h8d0f2a4c6 now follows k2 and is the head; k2/j1f6/i0e5 are unchanged.
    assert script.get_heads() == [REVIEW_REV], "exactly one head (no branches)"
    revs = list(script.walk_revisions())
    assert len(revs) == 49 and [r.revision for r in revs][:30] == [REVIEW_REV, DEMO_REV, CONSENTLAB_REV, SECFIX_REV, LABELING_REV, IDENTITY_REV, PROTECT4_REV, ACCTDEL_REV, R17_REV,GOLD_SCOPE_REV, GOLD_REV, D9_SEALED_REV, SEAL_REV, D9_OPEN_REV, SYNTHETIC_GOLD_HEAD, REJECTION_REV, ATTEMPTS_REV, READINESS_REV, GOVERNANCE_BASE, SYNTHETIC_GOLD_BASE, LOGIN_CONSENT_HEAD, PARTICIPATION_HEAD, CONSENT_HEAD, AUDIT_HEAD, CENTER_HEAD, CENTER_M3, PROGRAM_HEAD, PROGRAM_M4, DAY5M_HEAD, LINEAGE]
    assert script.get_revision(ACCTDEL_REV).down_revision == R17_REV
    assert script.get_revision(PROTECT4_REV).down_revision == ACCTDEL_REV
    assert script.get_revision(REVIEW_REV).down_revision == DEMO_REV
    assert script.get_revision(DEMO_REV).down_revision == CONSENTLAB_REV
    assert script.get_revision(CONSENTLAB_REV).down_revision == SECFIX_REV
    assert script.get_revision(SECFIX_REV).down_revision == LABELING_REV
    assert script.get_revision(LABELING_REV).down_revision == IDENTITY_REV
    assert script.get_revision(IDENTITY_REV).down_revision == PROTECT4_REV
    assert script.get_revision(R17_REV).down_revision == GOLD_SCOPE_REV
    assert script.get_revision(GOLD_SCOPE_REV).down_revision == GOLD_REV
    assert script.get_revision(GOLD_REV).down_revision == D9_SEALED_REV
    assert script.get_revision(D9_SEALED_REV).down_revision == SEAL_REV
    assert script.get_revision(SEAL_REV).down_revision == D9_OPEN_REV
    assert script.get_revision(D9_OPEN_REV).down_revision == SYNTHETIC_GOLD_HEAD
    assert script.get_revision(SYNTHETIC_GOLD_HEAD).down_revision == REJECTION_REV
    assert script.get_revision(REJECTION_REV).down_revision == ATTEMPTS_REV
    assert script.get_revision(ATTEMPTS_REV).down_revision == READINESS_REV
    assert script.get_revision(READINESS_REV).down_revision == GOVERNANCE_BASE
    assert script.get_revision(GOVERNANCE_BASE).down_revision == SYNTHETIC_GOLD_BASE
    assert script.get_revision(SYNTHETIC_GOLD_BASE).down_revision == LOGIN_CONSENT_HEAD
    assert script.get_revision(LOGIN_CONSENT_HEAD).down_revision == PARTICIPATION_HEAD
    assert script.get_revision(PARTICIPATION_HEAD).down_revision == CONSENT_HEAD
    assert script.get_revision(CONSENT_HEAD).down_revision == AUDIT_HEAD
    assert script.get_revision(AUDIT_HEAD).down_revision == CENTER_HEAD
    assert script.get_revision(CENTER_HEAD).down_revision == CENTER_M3
    assert script.get_revision(CENTER_M3).down_revision == PROGRAM_HEAD
    assert script.get_revision(PROGRAM_HEAD).down_revision == PROGRAM_M4
    assert script.get_revision(PROGRAM_M4).down_revision == DAY5M_HEAD
    assert all(len(r.nextrev) <= 1 for r in revs) and len({r.revision for r in revs}) == len(revs)
    assert script.get_revision(CORE).down_revision == APPLIED_HEAD and script.get_revision(LINEAGE).down_revision == CORE
    assert script.get_revision(DAY5M_HEAD).down_revision == LINEAGE


def test_every_revision_has_an_executable_downgrade(script):
    for rev in script.walk_revisions():
        tree = ast.parse(Path(rev.path).read_text(encoding="utf-8"))
        names = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
        assert {"upgrade", "downgrade"} <= names, rev.revision
        body = _func(tree, "downgrade").body
        assert not (len(body) == 1 and isinstance(body[0], ast.Pass)), f"{rev.revision}: empty downgrade"


# ---- additive-only (reviewed policy: ADD CONSTRAINT / VALIDATE CONSTRAINT on registry tables are the only ALTERs) -------------------------------
FORBIDDEN_OPS = {"drop_table", "drop_column", "drop_constraint", "drop_index", "alter_column", "rename_table"}
FORBIDDEN_SQL = (r"DELETE\s+FROM", r"UPDATE\s+\w+\s+SET", r"TRUNCATE\s+(TABLE\s+)?\w+\s*(;|$|\")", r"DROP\s+(TABLE|COLUMN|CONSTRAINT|INDEX)",
                 r"ALTER\s+TABLE\s+\S+\s+(DROP|ALTER|RENAME)")


@pytest.mark.parametrize("rev", [CORE, LINEAGE])
def test_ai_migrations_upgrade_never_drops_alters_or_rewrites_existing_data(rev):
    fn = _func(_tree(rev), "upgrade")
    for name, _ in _op_calls(fn):
        assert name not in FORBIDDEN_OPS, f"{rev}: upgrade() uses op.{name}"
    src = ast.get_source_segment(_file(rev).read_text(encoding="utf-8"), fn)
    for pattern in FORBIDDEN_SQL:
        assert not re.search(pattern, src, re.I | re.M), f"{rev}: upgrade() matches forbidden `{pattern}`"
    for lit in re.findall(r'f?"(ALTER TABLE[^"]*)"', src):
        assert re.search(r"ADD CONSTRAINT|VALIDATE CONSTRAINT", lit), f"{rev}: unreviewed ALTER TABLE: {lit}"
    header = _file(rev).read_text(encoding="utf-8").upper()
    assert "NOT APPLIED" in header or "SCRATCH" in header, "the not-applied / scratch-only warning must stay in the header"


def test_core_adds_exactly_the_four_reviewed_foreign_keys_all_restrict_and_not_valid_first(core):
    fks = {(t, n, c, tgt) for t, n, c, tgt in core.FOREIGN_KEYS}
    assert fks == {("ai_model_versions", "fk_ai_model_versions_passed_run", "passed_run_id", "ai_evaluation_runs"),
                   ("ai_model_versions", "fk_ai_model_versions_training_run", "training_run_ref", "ai_training_jobs"),
                   ("ai_model_versions", "fk_ai_model_versions_dataset_version", "dataset_version_ref", "ai_dataset_versions"),
                   ("ai_model_status_events", "fk_ai_model_status_events_evaluation_run", "evaluation_run_id", "ai_evaluation_runs")}
    src = ast.get_source_segment(_file(CORE).read_text(encoding="utf-8"), _func(_tree(CORE), "upgrade"))
    assert "ON DELETE RESTRICT NOT VALID" in src and "VALIDATE CONSTRAINT" in src
    assert "CASCADE" not in src.upper() and "SET NULL" not in "".join(re.findall(r"ALTER TABLE[^\"]*", src)).upper(), "audit evidence must never cascade or be nulled"
    assert src.index("UPGRADE_ORPHAN_CHECK") < src.index("ADD CONSTRAINT"), "orphans must be checked before the constraints are added"


# ---- the replaced registry guard -----------------------------------------------------------------------------------------------------------------
def test_original_registry_guard_is_restored_byte_for_byte_by_the_downgrade(core, registry):
    assert core.ORIGINAL_MODEL_VERSIONS_GUARD == registry.GUARD_FN, "downgrade must restore EXACTLY the function a1c4e9d27b30 installed"
    body = [ast.unparse(s) if isinstance(s, ast.stmt) else "" for s in _func(_tree(CORE), "downgrade").body]
    assert any("ORIGINAL_MODEL_VERSIONS_GUARD" in b for b in body)


def test_extended_guard_keeps_every_original_rule_and_only_adds(core):
    orig_lines = [l for l in core.ORIGINAL_MODEL_VERSIONS_GUARD.splitlines() if l.strip()]
    ext_lines = [l for l in core.EXTENDED_MODEL_VERSIONS_GUARD.splitlines() if l.strip()]
    it = iter(ext_lines)
    # every original line (except the single BEGIN we amend with a DECLARE) appears in the extended text, in order
    for line in orig_lines:
        assert any(line == e for e in it), f"original rule line lost or reordered: {line!r}"
    added = [l for l in ext_lines if l not in orig_lines]
    assert len(added) > 10 and any("ai_check_passed_run" in l for l in added) and any("write-once" in l for l in added)


# ---- M-3: refusal first, never an override -------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("rev,const", [(CORE, "DOWNGRADE_EVIDENCE_CHECK"), (LINEAGE, "LINEAGE_EVIDENCE_CHECK")])
def test_downgrade_refuses_before_any_ddl_and_has_no_override_flag(rev, const):
    body = [b for b in _func(_tree(rev), "downgrade").body if not (isinstance(b, ast.Expr) and isinstance(b.value, ast.Constant))]
    lock, check = ast.unparse(body[0]), ast.unparse(body[1])
    # Day-5C F-04: the ACCESS EXCLUSIVE lock comes first, the evidence check second, every DDL statement after both
    assert lock.startswith("op.execute(") and ("LOCK TABLE" in lock if rev == LINEAGE else "_downgrade_lock_sql()" in lock), f"{rev}: the lock must be the FIRST statement"
    assert check.startswith("op.execute(") and const in check, f"{rev}: the evidence check must be the SECOND statement (right after the lock)"
    text = _file(rev).read_text(encoding="utf-8")
    assert "os.environ" not in text and "getenv" not in text, "no environment override may bypass the refusal"
    assert "REFUSING DOWNGRADE" in text and "Nothing was changed" in text


def test_core_downgrade_drops_exactly_the_objects_its_upgrade_creates(core):
    created = {args[0].value for name, args in _op_calls(_func(_tree(CORE), "upgrade")) if name == "create_table"}
    assert created == set(core.TABLES) and len(core.TABLES) == 7
    creates = set()
    for stmt in core.GUARDS:
        creates |= set(re.findall(r"CREATE OR REPLACE FUNCTION (\w+)\(", stmt))
    assert creates == set(core.FUNCTIONS), "FUNCTIONS (dropped on downgrade) must equal the functions created by GUARDS"
    assert "ai_model_versions_guard" not in core.FUNCTIONS, "the registry guard is RESTORED, never dropped"


def test_every_evidence_table_blocks_truncate(core):
    src = _file(CORE).read_text(encoding="utf-8")
    assert "BEFORE TRUNCATE ON" in src and "ai_no_truncate_guard" in core.FUNCTIONS
    assert "for t in TABLES" in src, "the TRUNCATE trigger must be installed for EVERY table in TABLES"


def test_lineage_downgrade_restores_exactly_the_guard_installed_by_the_core_revision(core, lineage):
    core_guard = next(g for g in core.GUARDS if "FUNCTION ai_training_jobs_guard()" in g)
    assert _norm(lineage.GUARD_OLD) == _norm(core_guard), "j1f6 downgrade must restore the i0e5 function text"


# ---- ORM <-> migration drift -----------------------------------------------------------------------------------------------------------------------
def _columns_in_migration(table: str) -> set[str]:
    for name, args in _op_calls(_func(_tree(CORE), "upgrade")):
        if name == "create_table" and args[0].value == table:
            return {a.args[0].value for a in args[1:] if isinstance(a, ast.Call) and isinstance(a.func, ast.Attribute) and a.func.attr == "Column"}
    raise AssertionError(table)


def test_orm_models_match_the_migration_columns(core):
    from app.db.base import Base
    import app.models  # noqa: F401
    lineage_cols = {c.args[1].args[0].value for c in ast.walk(_func(_tree(LINEAGE), "upgrade")) if isinstance(c, ast.Call)
                    and isinstance(c.func, ast.Attribute) and c.func.attr == "add_column" and len(c.args) > 1 and isinstance(c.args[1], ast.Call)}
    assert lineage_cols == {"parent_job_id", "resume_from_step", "resume_checkpoint_sha256"}
    for table in core.TABLES:  # the ORM describes the head: i0e5 columns, plus the three that j1f6 adds to ai_training_jobs
        expected = _columns_in_migration(table) | (lineage_cols if table == "ai_training_jobs" else set())
        assert {c.name for c in Base.metadata.tables[table].columns} == expected, table
    t = Base.metadata.tables
    assert {fk.constraint.name for c in t["ai_model_versions"].columns for fk in c.foreign_keys if fk.constraint.name} >= {
        "fk_ai_model_versions_passed_run", "fk_ai_model_versions_training_run", "fk_ai_model_versions_dataset_version"}
    assert {fk.constraint.name for c in t["ai_model_status_events"].columns for fk in c.foreign_keys if fk.constraint.name} >= {"fk_ai_model_status_events_evaluation_run"}


# ---- manifests ---------------------------------------------------------------------------------------------------------------------------------------
def test_already_applied_migrations_still_match_their_signed_manifest():
    manifest = ALEMBIC / "MIGRATION_MANIFEST_STAGE3_3.sha256"
    if not manifest.exists():
        pytest.skip("manifest not present")
    bad = []
    for line in manifest.read_text(encoding="utf-8").splitlines():
        digest, rel = line.split(None, 1)
        if hashlib.sha256((ALEMBIC / rel.strip().lstrip("*")).read_bytes()).hexdigest() != digest:
            bad.append(rel)
    assert bad == []


# ---- F-07 / M-4: manifests. Format 1 (Day 5, raw bytes) is HISTORY; format 2 (Day 5C) hashes LF-canonical bytes. Both UNSIGNED. ----------------------
import json


def _canon(data: bytes) -> str:
    return hashlib.sha256(data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")).hexdigest()


def _manifest2():
    return json.loads((ALEMBIC / "MIGRATION_MANIFEST_DAY5C_AI.json").read_text(encoding="utf-8"))


def test_day5_format1_manifest_is_preserved_unchanged_as_history_and_not_used_for_the_live_files():
    old = json.loads((ALEMBIC / "MIGRATION_MANIFEST_DAY5_AI.json").read_text(encoding="utf-8"))
    assert old["manifest_format_version"] == 1 and old["signature"]["status"] == "UNSIGNED"
    assert [m["sha256"] for m in old["migrations"]] == ["762bd4a988d884064e8746c1ddf8e1f55f6a37ffb8d5b5e66b10e9231a8eba1c",
                                                          "cfb6c194ec937a548d7c08de0ce82324edd4e5da38513fb5dec5f44a84a78761"], "the Day-5 manifest must not be edited"
    # the live files were deliberately changed by Day 5C, so the OLD hashes must no longer match them (and nothing may pretend they do)
    assert hashlib.sha256((ALEMBIC / old["migrations"][0]["filename"]).read_bytes()).hexdigest() != old["migrations"][0]["sha256"]


def test_day5c_manifest_v2_matches_the_live_migrations_by_canonical_hash():
    doc = _manifest2()
    assert doc["manifest_format_version"] == 2 and doc["hash_basis"] == "lf-canonical-source-bytes"
    assert [m["revision"] for m in doc["migrations"]] == [CORE, LINEAGE] and doc["migrations"][0]["down_revision"] == APPLIED_HEAD and doc["migrations"][1]["down_revision"] == CORE
    for m in doc["migrations"]:
        assert _canon((ALEMBIC / m["filename"]).read_bytes()) == m["sha256"], f"{m['filename']} changed after the manifest was made"
    plain = (ALEMBIC / "MIGRATION_MANIFEST_DAY5C_AI.sha256").read_text(encoding="utf-8").splitlines()
    assert plain[0].startswith("#") and "hash_basis=lf-canonical-source-bytes" in plain[0]
    assert [(l.split(None, 1)[0], l.split(None, 1)[1]) for l in plain[1:]] == [(m["sha256"], m["filename"]) for m in doc["migrations"]]
    root = ALEMBIC.parent
    for rel, digest in doc["schema_artifacts_verified_by_test"].items():
        assert _canon((root / rel.removeprefix("backend/")).read_bytes()) == digest, f"{rel} changed after the manifest was made: regenerate and re-review"


def test_day5c_manifest_is_honest_about_not_being_signed():
    sig = _manifest2()["signature"]
    assert sig["status"] == "UNSIGNED" and "signature" not in sig and "no signing mechanism" in sig["reason"]


def test_canonical_hash_is_independent_of_line_endings_but_sensitive_to_real_changes():
    lf = _file(CORE).read_bytes().replace(b"\r\n", b"\n")
    crlf = lf.replace(b"\n", b"\r\n")                      # what a Windows working copy with core.autocrlf=true looks like
    assert _canon(lf) == _canon(crlf) == _manifest2()["migrations"][0]["sha256"]
    assert hashlib.sha256(lf).hexdigest() != hashlib.sha256(crlf).hexdigest(), "raw hashing WOULD differ: that is why raw bytes are not used"
    assert _canon(lf + b"# tampered\n") != _canon(lf)
    assert _canon(lf.replace(b"REFUSING DOWNGRADE", b"refusing downgrade", 1)) != _canon(lf)


def test_migration_sources_are_lf_and_gitattributes_pins_it():
    for rev in (CORE, LINEAGE):
        assert b"\r" not in _file(rev).read_bytes(), f"{rev}: migration sources are stored with LF (Day 5C F-07)"
    ga = ALEMBIC.parents[1] / ".gitattributes"
    if ga.exists():  # the repository root is not mounted into every test container
        text = ga.read_text(encoding="utf-8")
        assert "backend/alembic/versions/*.py" in text and "eol=lf" in text and "MIGRATION_MANIFEST_" in text


# ---- F-01 / F-02 / F-03 / F-04 static pins (the behaviour itself is tested against PostgreSQL in the integration module) ---------------------------
def test_guard_has_no_null_bypass_and_closes_the_disabled_side_door(core):
    g = core.EXTENDED_MODEL_VERSIONS_GUARD
    assert "IF NEW.status IN ('evaluation_passed', 'approved', 'active') AND NOT NEW.bootstrap THEN" in g
    assert "registered is reachable only from evaluating" in g
    assert "disabled is reachable only from approved or active" in g and "a disabled version can only be re-approved or archived" in g
    assert "the bootstrap flag can only be set when the row is inserted" in g and "cannot be attached at INSERT" in g
    assert g.count("PERFORM ai_check_training_lineage(") == 2, "F-02: the lineage rule runs on INSERT and on UPDATE"
    # the evidence check must not sit under a condition that a NULL passed_run_id can skip: NULL is rejected BEFORE the check, in the same block
    block = g[g.index("IF NEW.status IN ('evaluation_passed', 'approved', 'active') AND NOT NEW.bootstrap THEN"):]
    assert block.index("NEW.passed_run_id IS NULL") < block.index("PERFORM ai_check_passed_run(")
    assert "IF NEW.passed_run_id IS NOT NULL THEN\n      PERFORM" not in g, "the Day-5 form (check only when not NULL) must be gone"


def test_passed_run_check_requires_essential_context_without_inventing_thresholds(core):
    fn = next(s for s in core.GUARDS if "FUNCTION ai_check_passed_run" in s)
    assert "r.item_count IS NULL OR r.item_count < 1 OR r.metrics IS NULL OR r.finished_at IS NULL" in fn
    assert not re.search(r"(accuracy|\bf1\b|\bmae\b|threshold|>=\s*0\.\d)", fn, re.I), "no numeric quality threshold may be hard-coded (product decision)"


def test_downgrade_lock_order_covers_everything_it_inspects_or_drops(core):
    assert core.DOWNGRADE_LOCK_ORDER == ("ai_model_versions", "ai_model_status_events") + tuple(core.TABLES)
    assert len(set(core.DOWNGRADE_LOCK_ORDER)) == len(core.DOWNGRADE_LOCK_ORDER)
    assert core._downgrade_lock_sql().startswith("LOCK TABLE ai_model_versions, ") and core._downgrade_lock_sql().endswith("IN ACCESS EXCLUSIVE MODE")


def test_every_function_with_arguments_is_dropped_by_its_full_signature(core):
    """DROP FUNCTION IF EXISTS name() silently skips a function that takes arguments: such a function would survive the downgrade"""
    for stmt in core.GUARDS:
        name, args = re.search(r"CREATE OR REPLACE FUNCTION (\w+)\(([^)]*)\)", stmt).groups()
        if args.strip():
            types = ", ".join(a.split()[1] for a in args.split(","))
            assert core.FUNCTION_ARGS.get(name) == types, f"{name}: downgrade must drop it as {name}({types})"
