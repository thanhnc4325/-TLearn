"""Round 14 follow-up: scope of the two-Teacher gold REVIEW workflow = STUDENT samples. Two trigger functions replaced; nothing else is touched; no row is read or changed.

Teacher-source recordings are self-labelled by their owner and no mechanism lets another Teacher claim them, so the review workflow cannot apply to them. They keep their ORDINARY owner review
(pending_teacher_review -> pending_admin, as before d2a7x9z1v3b5) but they can NEVER become dataset / gold items: `training_members_gold_guard` (unchanged) still requires a complete two-Teacher gold
review for student AND teacher sources, which a teacher-source sample cannot obtain. Fail closed.
Downgrade restores the d2a7x9z1v3b5 functions. Parent: d2a7x9z1v3b5."""
import importlib.util
from pathlib import Path
from typing import Sequence, Union

from alembic import op

revision: str = "e3b8z0a2w4c6"
down_revision: Union[str, None] = "d2a7x9z1v3b5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

ROUND_START = """COALESCE((SELECT max(r.created_at) FROM training_sample_reviews r WHERE r.sample_id = NEW.sample_id AND r.stage = 'admin' AND r.decision = 'needs_correction'), '-infinity'::timestamptz)"""

UP = [
    f"""CREATE OR REPLACE FUNCTION training_reviews_gold_guard() RETURNS trigger AS $$
DECLARE smp training_samples%ROWTYPE; rs timestamptz; n integer;
BEGIN
  IF NEW.stage <> 'teacher' OR NEW.decision <> 'submitted' THEN RETURN NEW; END IF;
  SELECT * INTO smp FROM training_samples WHERE id = NEW.sample_id;
  IF smp.source_type <> 'student' THEN RETURN NEW; END IF;
  IF COALESCE((SELECT role::text FROM users WHERE id = NEW.reviewer_user_id), '') <> 'teacher' THEN
    RAISE EXCEPTION 'a gold review must be submitted by a Teacher' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF smp.owner_user_id = NEW.reviewer_user_id THEN
    RAISE EXCEPTION 'a Teacher cannot review their own recording for gold data' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  rs := {ROUND_START};
  IF EXISTS (SELECT 1 FROM training_sample_reviews r WHERE r.sample_id = NEW.sample_id AND r.stage = 'teacher' AND r.decision = 'submitted'
             AND r.created_at > rs AND r.reviewer_user_id = NEW.reviewer_user_id) THEN
    RAISE EXCEPTION 'this Teacher already reviewed this sample in this round' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  SELECT count(*) INTO n FROM training_sample_reviews r WHERE r.sample_id = NEW.sample_id AND r.stage = 'teacher' AND r.decision = 'submitted' AND r.created_at > rs;
  IF n >= 2 THEN RAISE EXCEPTION 'two independent Teacher reviews already exist in this round' USING ERRCODE = 'integrity_constraint_violation'; END IF;
  RETURN NEW;
END $$ LANGUAGE plpgsql""",
    """CREATE OR REPLACE FUNCTION training_samples_gold_guard() RETURNS trigger AS $$
BEGIN
  IF NEW.status IS DISTINCT FROM OLD.status AND OLD.status = 'pending_teacher_review' AND NEW.status = 'pending_admin'
     AND NEW.source_type = 'student' AND NOT training_gold_review_complete(NEW.id) THEN
    RAISE EXCEPTION 'two independent Teacher reviews in agreement (or an adjudication) are required before Admin review' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NEW;
END $$ LANGUAGE plpgsql""",
]


def _d2a7():
    path = next(Path(__file__).parent.glob("d2a7x9z1v3b5_*.py"))
    spec = importlib.util.spec_from_file_location("d2a7_mod", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def upgrade() -> None:
    for stmt in UP:
        op.execute(stmt)


def downgrade() -> None:
    old = _d2a7().UP
    for fn in ("training_reviews_gold_guard", "training_samples_gold_guard"):
        op.execute(next(s for s in old if f"FUNCTION {fn}()" in s))
