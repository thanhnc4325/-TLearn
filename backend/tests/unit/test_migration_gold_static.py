"""Static checks for the PROPOSED gold-label migration (backend/alembic_proposed/n5j0f2h4c6e8_*.py). It is deliberately NOT in alembic/versions (so it is not part of the
head and cannot be applied by `alembic upgrade head`); no database is touched."""
import importlib.util
import re
from pathlib import Path

import pytest

from app.services import gold_labels as g

BACKEND = Path(__file__).resolve().parents[2]
PROPOSED = next((BACKEND / "alembic_proposed").glob("n5j0f2h4c6e8_*.py"))


@pytest.fixture(scope="module")
def mig():
    spec = importlib.util.spec_from_file_location("mig_n5", PROPOSED)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_it_is_not_part_of_the_live_chain_and_follows_the_shares_revision(mig):
    # the PROPOSAL (this file) must not be in the live chain. NOTE (Master 3): the live Admin AI Center migration was later given the SAME revision id
    # n5j0f2h4c6e8 (applied to Dev), so the check is by file name, and the proposal MUST be re-identified (new id, down_revision n5j0f2h4c6e8) before it can ever be adopted.
    assert not (BACKEND / "alembic" / "versions" / PROPOSED.name).exists()
    assert mig.revision == "n5j0f2h4c6e8" and mig.down_revision == "m4i9e1g3b5d7"
    live = next((BACKEND / "alembic" / "versions").glob("n5j0f2h4c6e8_*.py")).name
    assert "ai_center" in live and "gold" not in live, "the live n5j0f2h4c6e8 is the Admin AI Center migration, not the Gold proposal"


def test_sql_disagreement_thresholds_equal_the_python_rules(mig):
    sql = mig.ANN_GUARD_FN
    for dim in g.DIMENSIONS:
        limit = g.DISAGREEMENT_FRACTION * g.RUBRIC_MAX_SCORES[dim]
        assert re.search(rf"abs\(f\.{dim} - s\.{dim}\) > {limit:g}\b", sql), dim
    assert re.search(r"> 10\b", sql) and g.DISAGREEMENT_FRACTION * g.OVERALL_MAX_SCORE == 10
    assert all(f"{d} BETWEEN 0 AND {g.RUBRIC_MAX_SCORES[d]}" in mig.CREATE_ANN for d in g.DIMENSIONS)
    assert g.STEP == 0.5 and "* 2 = floor(" in mig.CREATE_ANN
    assert tuple(re.findall(r"'(A1|A2|B1|B2|C1|C2)'", mig.CREATE_CASES)) == g.CEFR_LEVELS


def test_annotations_are_append_only_and_independent(mig):
    assert "append-only" in mig.ANN_GUARD_FN and "BEFORE INSERT OR UPDATE OR DELETE" in mig.ANN_TRIGGER
    for rule in ("nobody annotates their own recording", "the second annotator must be a different person", "the adjudicator must be a third person",
                 "the second annotation needs the first", "adjudication is only for annotations that disagree", "annotation versions must be consecutive",
                 "no further annotations", "only a teacher can annotate"):
        assert rule in mig.ANN_GUARD_FN, rule
    assert "ON DELETE RESTRICT" in mig.CREATE_ANN and "CASCADE" not in mig.CREATE_ANN + mig.CREATE_CASES


def test_cases_identity_is_frozen_and_rejection_or_finalisation_is_final(mig):
    for rule in ("never deleted", "identity (sample, level, topic) is immutable", "a rejection is final", "a finalised gold case is immutable"):
        assert rule in mig.CASE_GUARD_FN, rule
    assert "ck_training_gold_cases_exclusive" in mig.CREATE_CASES


def test_downgrade_refuses_before_any_ddl_while_human_labels_exist(mig):
    src = PROPOSED.read_text(encoding="utf-8")
    down = src[src.index("def downgrade"):]
    assert down.index("DOWNGRADE_CHECK") < down.index("DROP TRIGGER") < down.index("DROP TABLE")
    assert "REFUSING DOWNGRADE of n5j0f2h4c6e8" in mig.DOWNGRADE_CHECK
