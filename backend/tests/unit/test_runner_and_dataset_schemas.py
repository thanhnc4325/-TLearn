"""Pure logic of the Master 4 workflow pieces: lifecycle names mapped onto the single state machine, retry backoff, dataset declaration schemas, runner input guards. No DB, no network."""
import pytest
from pydantic import ValidationError

from app.schemas.ai_center import CreateDatasetRequest, SchemaDeclaration, SourceDeclaration
from app.services.ai import runner_service as rs
from app.services.ai.center_service import lifecycle_name

SRC = {"origin": "synthetic_generated", "description": "synthetic source"}


@pytest.mark.parametrize("args,expected", [
    (("queued", "pending", 0, None, None), "PENDING"), (("queued", "pending", 1, "2026-01-01", None), "RETRY_WAIT"), (("running", "claimed", 1, None, None), "CLAIMED"),
    (("running", "validating_checkpoint", 1, None, None), "VALIDATING_CHECKPOINT"), (("running", "child_enqueued", 1, None, None), "QUEUED"), (("running", "running", 1, None, None), "RUNNING"),
    (("completed", "done", 1, None, None), "SUCCEEDED"), (("cancelled", "failed", 1, None, None), "CANCELLED"), (("failed", "failed", 2, None, "timed_out"), "TIMED_OUT"), (("failed", "failed", 1, None, "x"), "FAILED")])
def test_lifecycle_names_map_onto_the_one_state_machine(args, expected):
    assert lifecycle_name(*args) == expected


def test_backoff_doubles_and_is_capped():
    assert [rs.backoff_seconds(n) for n in (1, 2, 3, 4)] == [60, 120, 240, 480] and rs.backoff_seconds(99) == rs.MAX_BACKOFF_SECONDS


def test_only_the_two_queue_tables_can_ever_be_interpolated_and_owners_are_validated():
    assert {rs._table("evaluation"), rs._table("resume")} == {"ai_evaluation_requests", "ai_training_resume_requests"}
    for bad in ("evaluation; drop table users", "users", ""):
        with pytest.raises(rs.RunnerError):
            rs._table(bad)
    for bad in ("", "a", "x" * 81, "o wner", "o;wner", "o'wner"):
        with pytest.raises(rs.RunnerError):
            rs._owner(bad)


def test_artifact_references_must_be_training_run_artifact_paths():
    ok = "training/runs/ee4acc03-0692-4e3b-aa56-6548f020cba8/artifact"
    assert rs.ARTIFACT_REF.match(ok)
    for bad in (ok + "\n", ok + "/../..", "../" + ok, "/" + ok, "qwen3:8b", ok.replace("training/runs", "training/models")):
        assert rs.ARTIFACT_REF.match(bad) is None, bad


def test_dataset_request_accepts_only_silver_synthetic_metadata():
    ok = CreateDatasetRequest(name="m4-dataset_1", source=SRC, reason="unit test")
    assert ok.kind == "synthetic_silver" and ok.data_schema.categories == {"content": 40.0, "grammar": 25.0, "vocabulary": 20.0, "fluency": 15.0}
    for bad in ({"name": "Bad Name"}, {"name": "ab"}, {"kind": "teacher_gold"}, {"task": "tutor_chat"}, {"source": {**SRC, "origin": "teacher_recorded"}}, {"data_schema": {"label_kind": "gold"}},
                {"reason": "x"}, {"unexpected": 1}):
        with pytest.raises(ValidationError):
            CreateDatasetRequest(**{"name": "m4-dataset_1", "source": SRC, "reason": "unit test", **bad})
    with pytest.raises(ValidationError):
        SchemaDeclaration(categories={"content": 10.0, "grammar": 25.0, "vocabulary": 20.0, "fluency": 15.0})
    assert SourceDeclaration(**SRC).contains_personal_data is False
