"""Retention eligibility: boundaries, time zones, holds, configuration, and the guarantee that the module cannot change anything."""
import inspect
from datetime import UTC, datetime, timedelta, timezone

import pytest

from app.services import retention_policy as rp

NOW = datetime(2026, 11, 14, 12, 0, tzinfo=UTC)


def test_defaults_are_the_owner_targets():
    c = rp.RetentionConfig()
    assert (c.audio_days, c.evaluation_days) == (90, 365)


def test_boundary_instant_is_expired_and_one_second_earlier_is_not():
    created = NOW - timedelta(days=90)
    assert rp.is_expired(created, 90, NOW) is True
    assert rp.is_expired(created + timedelta(seconds=1), 90, NOW) is False
    assert rp.is_expired(NOW - timedelta(days=365), 365, NOW) is True


def test_comparison_is_done_in_utc_whatever_the_offset_of_the_inputs():
    vn = timezone(timedelta(hours=7))
    created_vn = (NOW - timedelta(days=90)).astimezone(vn)
    assert created_vn.utcoffset() == timedelta(hours=7)
    assert rp.is_expired(created_vn, 90, NOW) is True
    assert rp.is_expired(created_vn + timedelta(seconds=1), 90, NOW.astimezone(vn)) is False


def test_naive_datetimes_are_refused():
    with pytest.raises(ValueError):
        rp.is_expired(datetime(2026, 1, 1), 90, NOW)
    with pytest.raises(ValueError):
        rp.is_expired(NOW, 90, datetime(2026, 1, 1))


def test_holds_and_training_consent_are_never_eligible():
    old = NOW - timedelta(days=500)
    items = [rp.Item("a", old), rp.Item("b", old, hold=True), rp.Item("c", old, training_consent=True), rp.Item("d", NOW - timedelta(days=1))]
    assert rp.eligible(items, 90, NOW) == ["a"]


def test_dry_run_report_counts_ids_and_reports_zero_destructive_actions():
    audio = [rp.Item("a1", NOW - timedelta(days=91)), rp.Item("a2", NOW - timedelta(days=10)), rp.Item("a3", NOW - timedelta(days=200), hold=True),
             rp.Item("a4", NOW - timedelta(days=200), training_consent=True)]
    evals = [rp.Item("e1", NOW - timedelta(days=366)), rp.Item("e2", NOW - timedelta(days=200))]
    r = rp.dry_run_report(audio=audio, evaluations=evals, now=NOW)
    assert r["audio"]["eligibleForAudioDeletion"] == 1 and r["audio"]["ids"] == ["a1"] and r["audio"]["skippedByHold"] == 1 and r["audio"]["skippedByTrainingConsent"] == 1
    assert r["evaluations"]["eligibleForAnonymisation"] == 1 and r["evaluations"]["ids"] == ["e1"]
    assert r["destructive_actions"] == 0 and "correlation_id" in r["preservedAuditFields"] and "actual_model_digest" in r["preservedAuditFields"]


def test_anonymisation_never_touches_the_audit_identity_fields():
    assert set(rp.ANONYMISABLE_FIELDS).isdisjoint(rp.IMMUTABLE_AUDIT_FIELDS)


@pytest.mark.parametrize("env,expected", [({}, (90, 365)), ({"AUDIO_RETENTION_DAYS": "30", "EVALUATION_RETENTION_DAYS": "400"}, (30, 400)), ({"AUDIO_RETENTION_DAYS": " "}, (90, 365))])
def test_configuration_from_environment(env, expected):
    c = rp.config_from_env(env)
    assert (c.audio_days, c.evaluation_days) == expected


@pytest.mark.parametrize("env", [{"AUDIO_RETENTION_DAYS": "0"}, {"AUDIO_RETENTION_DAYS": "-5"}, {"EVALUATION_RETENTION_DAYS": "abc"}, {"EVALUATION_RETENTION_DAYS": "99999"}])
def test_invalid_configuration_is_refused_not_defaulted(env):
    with pytest.raises(rp.RetentionConfigError):
        rp.config_from_env(env)


def test_module_has_no_database_filesystem_or_network_access():
    src = inspect.getsource(rp)
    for banned in ("sqlalchemy", "import shutil", "os.remove", "unlink", "rmtree", "open(", "requests", "httpx", "redis", "DELETE", "UPDATE"):
        assert banned not in src, banned
