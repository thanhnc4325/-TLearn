"""Structured human assessment of an AI evaluation (final-workflow Phase 3): pure validation rules."""
import pytest

from app.services.training_data.domain import DomainError
from app.services.training_data.service import validate_assessment

OK = {"aiCorrect": True, "asrCorrect": True, "errorSource": "none", "gold": False, "criteria": {"content": "agree", "grammar": "agree", "vocabulary": "agree", "fluency": "agree"}}


def test_a_complete_agreeing_assessment_needs_no_reason_and_is_normalised() -> None:
    out = validate_assessment({**OK, "reason": "  "})
    assert out == OK and "reason" not in out


def test_disagreement_or_an_error_report_requires_a_reason() -> None:
    for bad in ({"aiCorrect": False}, {"errorSource": "asr"}, {"criteria": {**OK["criteria"], "grammar": "too_high"}}):
        with pytest.raises(DomainError) as e:
            validate_assessment({**OK, **bad})
        assert e.value.code == "invalid_assessment" and "reason" in str(e.value)
        assert validate_assessment({**OK, **bad, "reason": "grammar score is too generous"})["reason"] == "grammar score is too generous"


@pytest.mark.parametrize("mutate", [
    lambda p: p.pop("aiCorrect"), lambda p: p.update(asrCorrect="yes"), lambda p: p.update(gold=1), lambda p: p.update(errorSource="other"),
    lambda p: p["criteria"].pop("fluency"), lambda p: p["criteria"].update(content="great"), lambda p: p["criteria"].update(extra="agree"),
    lambda p: p.update(unknown=True), lambda p: p.update(reason="x" * 1001),
])
def test_malformed_assessments_are_refused(mutate) -> None:
    p = {**OK, "criteria": dict(OK["criteria"])}
    mutate(p)
    with pytest.raises(DomainError) as e:
        validate_assessment(p)
    assert e.value.code == "invalid_assessment"


def test_a_non_object_is_refused() -> None:
    with pytest.raises(DomainError):
        validate_assessment("agree")  # type: ignore[arg-type]
