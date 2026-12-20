"""Unit tests for the pure model-option rules (no DB, no network)."""
import dataclasses

import pytest

from app.models.enums import AiModelOrigin, AiModelStatus
from app.services.ai.model_selection import (
    BADGE_IN_DEVELOPMENT,
    BADGE_RECOMMENDED,
    Audience,
    OptionFacts,
    SelectionError,
    build_options,
    resolve_option,
)

DIG = "sha256:" + "a" * 64
BASE = OptionFacts(
    option_id="speaking-qwen3-8b", display_name="Qwen3:8B", version_id="v-base", status=AiModelStatus.ACTIVE,
    origin=AiModelOrigin.EXTERNAL_PULL, is_baseline=True, binding_active=True, is_default=True,
    selectable_by_students=True, selectable_by_teachers=True, registered_digest=DIG, installed_digest=DIG, contract_valid=True,
)
CAND = OptionFacts(
    option_id="speaking-qwen3-1p7b", display_name="Qwen3-1.7B", version_id="v-cand", status=AiModelStatus.REGISTERED,
    origin=AiModelOrigin.TRAINING_OUTPUT, is_baseline=False, binding_active=False, is_default=False,
    selectable_by_students=False, selectable_by_teachers=False, registered_digest=None, installed_digest=None, contract_valid=False,
)


def with_(f, **kw):
    return dataclasses.replace(f, **kw)


@pytest.mark.parametrize("aud", [Audience.STUDENT, Audience.TEACHER])
def test_baseline_is_recommended_and_an_ineligible_candidate_is_not_listed_at_all(aud):
    """Master 4.2 (M-D1): only options the caller may choose are returned; nothing is greyed out."""
    opts = build_options([CAND, BASE], aud)
    assert [o.label for o in opts] == [f"Qwen3:8B ({BADGE_RECOMMENDED})"] and [o.selectable for o in opts] == [True] and [o.recommended for o in opts] == [True]
    assert [o.option_id for o in build_options([CAND, BASE], aud, include_unavailable=True)] == [BASE.option_id, CAND.option_id]   # operator/test view only


@pytest.mark.parametrize("aud", [Audience.STUDENT, Audience.TEACHER])
def test_default_resolution_is_the_active_baseline(aud):
    assert resolve_option(None, [CAND, BASE], aud).option_id == BASE.option_id
    assert resolve_option(BASE.option_id, [CAND, BASE], aud) is BASE


def test_candidate_is_refused_server_side_in_every_non_active_status():
    for st in (AiModelStatus.REGISTERED, AiModelStatus.EVALUATING, AiModelStatus.EVALUATION_PASSED, AiModelStatus.APPROVED,
               AiModelStatus.DISABLED, AiModelStatus.REJECTED, AiModelStatus.ARCHIVED):
        f = with_(CAND, status=st, binding_active=True, selectable_by_students=True, selectable_by_teachers=True,
                  registered_digest=DIG, installed_digest=DIG, contract_valid=True)
        with pytest.raises(SelectionError) as e:
            resolve_option(f.option_id, [BASE, f], Audience.STUDENT)
        assert e.value.code == "not_active", st


def test_training_checkpoint_is_never_servable_even_if_marked_active():
    f = with_(CAND, status=AiModelStatus.ACTIVE, origin=AiModelOrigin.TRAINING_CHECKPOINT, is_training_checkpoint=True,
              binding_active=True, selectable_by_students=True, registered_digest=DIG, installed_digest=DIG, contract_valid=True)
    with pytest.raises(SelectionError) as e:
        resolve_option(f.option_id, [BASE, f], Audience.STUDENT)
    assert e.value.code == "training_output"
    assert build_options([f], Audience.STUDENT) == [] and build_options([f], Audience.STUDENT, include_unavailable=True)[0].selectable is False


@pytest.mark.parametrize("kw,code", [
    ({"binding_active": False}, "binding_inactive"),
    ({"serving_enabled": False}, "serving_disabled"),
    ({"contract_valid": False}, "contract_mismatch"),
    ({"installed_digest": None}, "digest_unavailable"),
    ({"registered_digest": None}, "digest_unavailable"),
    ({"installed_digest": "sha256:" + "b" * 64}, "stale_digest"),
])
def test_active_option_is_refused_when_a_server_side_check_fails(kw, code):
    f = with_(BASE, option_id="other", is_default=False, **kw)
    with pytest.raises(SelectionError) as e:
        resolve_option("other", [BASE, f], Audience.STUDENT)
    assert e.value.code == code


def test_audience_flags_are_enforced_separately_for_student_and_teacher():
    f = with_(BASE, option_id="t-only", is_default=False, selectable_by_students=False, selectable_by_teachers=True)
    assert resolve_option("t-only", [BASE, f], Audience.TEACHER).option_id == "t-only"
    with pytest.raises(SelectionError) as e:
        resolve_option("t-only", [BASE, f], Audience.STUDENT)
    assert e.value.code == "not_for_audience"


@pytest.mark.parametrize("bad", ["", "unknown", "SPEAKING-QWEN3-8B", "../x", "speaking-qwen3-8b ' or 1=1"])
def test_unknown_or_malformed_option_ids_are_rejected_without_substitution(bad):
    with pytest.raises(SelectionError) as e:
        resolve_option(bad, [BASE, CAND], Audience.STUDENT)
    assert e.value.code == "unknown_model"


def test_no_default_available_is_an_error_not_a_silent_choice():
    unhealthy = with_(BASE, installed_digest=None)
    with pytest.raises(SelectionError) as e:
        resolve_option(None, [unhealthy, CAND], Audience.STUDENT)
    assert e.value.code == "no_default_model"
    two = [BASE, with_(BASE, option_id="second")]
    with pytest.raises(SelectionError) as e2:
        resolve_option(None, two, Audience.STUDENT)  # ambiguous default
    assert e2.value.code == "ambiguous_default"
    with pytest.raises(SelectionError) as e3:
        resolve_option(BASE.option_id, two, Audience.STUDENT)  # also refused for an explicit choice: the registry itself is inconsistent
    assert e3.value.code == "ambiguous_default"


def test_client_supplied_status_cannot_exist_in_the_contract():
    # resolve_option only accepts an option id; there is no parameter through which a client could pass a badge/status/digest.
    import inspect
    assert list(inspect.signature(resolve_option).parameters) == ["option_id", "facts", "audience"]


def test_badges_are_computed_not_stored():
    opts = {o.option_id: o for o in build_options([BASE, CAND], Audience.STUDENT, include_unavailable=True)}
    assert opts[BASE.option_id].badge == BADGE_RECOMMENDED and opts[CAND.option_id].badge == BADGE_IN_DEVELOPMENT
    assert build_options([with_(BASE, installed_digest=None)], Audience.STUDENT) == []   # an unhealthy baseline is not offered and is no longer "Khuyến nghị"
    degraded = build_options([with_(BASE, installed_digest=None)], Audience.STUDENT, include_unavailable=True)[0]
    assert degraded.badge is None and degraded.selectable is False and degraded.recommended is False


def test_product_names_are_applied_to_labels_but_never_to_identity():
    base = with_(BASE, model_key="qwen3-8b", display_name="qwen3:8b")
    cand = with_(CAND, model_key="qwen3-1-7b-lora", display_name="student-v1")
    other = with_(CAND, option_id="x", model_key="something-else", display_name="Other Model")
    opts = {o.option_id: o for o in build_options([base, cand, other], Audience.STUDENT, include_unavailable=True)}
    assert opts[base.option_id].label == "Qwen3:8B (Khuyến nghị)"
    assert opts[cand.option_id].label == "Qwen3-1.7B (Đang phát triển)" and opts[cand.option_id].selectable is False
    assert opts["x"].display_name == "Other Model"
    assert resolve_option(base.option_id, [base, cand], Audience.STUDENT).display_name == "qwen3:8b", "identity facts keep the raw registry name"


# ---- Master 4.2: a model is offered only when every eligibility rule holds; the recommended flag is a server fact ----

ELIGIBLE_TRAINING = with_(CAND, option_id="trained-v1", display_name="trained-v1", version_id="v-tr", status=AiModelStatus.ACTIVE, binding_active=True,
                          selectable_by_students=True, selectable_by_teachers=True, registered_digest=DIG, installed_digest=DIG, contract_valid=True,
                          evaluation_passed=True, model_key="trained")


def test_an_eligible_training_model_is_listed_but_never_recommended_or_default():
    opts = build_options([BASE, ELIGIBLE_TRAINING], Audience.STUDENT)
    assert [(o.option_id, o.recommended, o.badge) for o in opts] == [(BASE.option_id, True, BADGE_RECOMMENDED), ("trained-v1", False, None)]


@pytest.mark.parametrize("kw", [
    {"evaluation_passed": False},                         # candidate that failed / was never evaluated
    {"status": AiModelStatus.APPROVED},                   # approved but not activated
    {"status": AiModelStatus.REJECTED}, {"status": AiModelStatus.DISABLED},   # revoked
    {"is_training_checkpoint": True},                     # unfinished checkpoint
    {"registered_digest": None}, {"installed_digest": None}, {"installed_digest": "sha256:" + "b" * 64},   # digest cannot be verified / changed
    {"contract_valid": False},                            # wrong task contract / prompt hashes
    {"binding_active": False},                            # not bound to THIS task
    {"selectable_by_students": False},                    # wrong audience
])
def test_every_ineligible_variant_is_hidden_and_refused_by_the_server(kw):
    f = with_(ELIGIBLE_TRAINING, **kw)
    assert [o.option_id for o in build_options([BASE, f], Audience.STUDENT)] == [BASE.option_id]
    with pytest.raises(SelectionError):
        resolve_option(f.option_id, [BASE, f], Audience.STUDENT)


def test_a_failed_evaluation_is_named_in_the_refusal_code():
    with pytest.raises(SelectionError) as e:
        resolve_option("trained-v1", [BASE, with_(ELIGIBLE_TRAINING, evaluation_passed=False)], Audience.STUDENT)
    assert e.value.code == "evaluation_not_passed"


def test_without_the_deployed_model_nothing_is_recommended_and_nothing_is_substituted():
    broken = with_(BASE, installed_digest=None)
    opts = build_options([broken, ELIGIBLE_TRAINING], Audience.STUDENT)
    assert [o.option_id for o in opts] == ["trained-v1"] and not any(o.recommended for o in opts)
    with pytest.raises(SelectionError) as e:
        resolve_option(None, [broken, ELIGIBLE_TRAINING], Audience.STUDENT)          # no silent fallback to the training model
    assert e.value.code == "no_default_model"
    with pytest.raises(SelectionError):
        resolve_option(BASE.option_id, [broken, ELIGIBLE_TRAINING], Audience.STUDENT)  # an explicit choice of the broken baseline is refused, not redirected


def test_the_baseline_is_exempt_from_the_evaluation_rule_but_not_from_the_others():
    assert [o.option_id for o in build_options([with_(BASE, evaluation_passed=False)], Audience.STUDENT)] == [BASE.option_id]
