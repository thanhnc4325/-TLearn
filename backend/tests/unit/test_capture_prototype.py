"""D9 spike (Round 7): the pure verification rules of the challenge-response capture proof. Prototype only; D9 stays BLOCKED."""
import uuid
from datetime import UTC, datetime, timedelta

from app.services import capture_prototype as cp

T0 = datetime(2026, 11, 17, 10, 0, 0, tzinfo=UTC)
U = uuid.uuid4()


def ch(now=T0):
    return cp.issue(U, now)


def ok(c, **kw):
    base = dict(submission_user_id=U, received_at=c.issued_at + timedelta(seconds=30), audio=b"audio-1", transcript=f"hello today {c.phrase} thank you",
                seen_audio_sha256=set(), used_challenge_ids=set())
    base.update(kw)
    return cp.verify(c, **base)


def test_challenge_is_four_distinct_server_drawn_words_with_a_short_window():
    c = ch()
    w = c.phrase.split()
    assert len(w) == 4 and len(set(w)) == 4 and set(w) <= set(cp.WORDS)
    assert c.expires_at - c.issued_at == cp.TTL
    assert len({cp.issue(U, T0).phrase for _ in range(20)}) > 1  # not a constant


def test_valid_recording_yields_a_lower_and_an_upper_bound():
    c = ch()
    v = ok(c)
    assert v.verified and v.capture_not_before == c.issued_at and v.capture_not_after == c.issued_at + timedelta(seconds=30) and v.reasons == ()


def test_one_misrecognised_word_is_tolerated_two_are_not():
    c = ch()
    w = c.phrase.split()
    assert ok(c, transcript=" ".join([w[0], "xxxx", w[2], w[3]])).verified
    assert ok(c, transcript=" ".join([w[0], "xxxx", "yyyy", w[3]])).reasons == ("phrase_not_spoken",)


def test_every_forgery_is_refused_with_a_reason():
    c = ch()
    assert ok(c, submission_user_id=uuid.uuid4()).reasons == ("other_user",)
    assert ok(c, used_challenge_ids={c.id}).reasons == ("challenge_reused",)
    assert ok(c, received_at=c.issued_at - timedelta(seconds=1)).reasons == ("received_before_issue",)
    assert ok(c, received_at=c.expires_at + timedelta(seconds=1)).reasons == ("expired",)
    import hashlib
    assert ok(c, seen_audio_sha256={hashlib.sha256(b"audio-1").hexdigest()}).reasons == ("audio_replayed",)
    assert ok(c, transcript="").reasons == ("phrase_not_spoken",)
    assert ok(c, transcript="a recording made yesterday that does not contain the words").reasons == ("phrase_not_spoken",)


def test_a_prerecorded_phrase_from_an_older_challenge_does_not_verify_a_new_one():
    old, new = ch(T0), ch(T0 + timedelta(hours=1))
    assert old.phrase != new.phrase
    v = ok(new, transcript=f"hello {old.phrase}")
    assert not v.verified and "phrase_not_spoken" in v.reasons


def test_all_reasons_are_reported_together():
    c = ch()
    v = ok(c, submission_user_id=uuid.uuid4(), used_challenge_ids={c.id}, transcript="nothing")
    assert set(v.reasons) == {"other_user", "challenge_reused", "phrase_not_spoken"} and v.capture_not_before is None
