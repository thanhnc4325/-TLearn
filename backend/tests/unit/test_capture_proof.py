"""D9 track: every attack in the threat model against the pure verifier (no database, no model). A verified result is the ONLY thing the capture attestation trusts."""
import inspect
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from app.services.capture import proof as p

T0 = datetime(2026, 11, 19, 10, 0, 0, tzinfo=UTC)
WORDS = ["amber", "river", "candle", "marble"]
U = uuid.uuid4()


def honest(**over):
    chunks = [p.ChunkFact(i, T0 + timedelta(seconds=1 + i), 4000) for i in range(9)]          # a chunk per second for 9 s
    heard = [p.HeardWord("amber", 2000, 2500, 0.9), p.HeardWord("river", 3000, 3500, 0.9), p.HeardWord("candle", 6500, 7000, 0.9), p.HeardWord("marble", 7500, 8000, 0.9)]
    kw = dict(words=WORDS, issued_at=T0, expires_at=T0 + timedelta(seconds=180), reveal_second_half_after_ms=5000, chunk_interval_ms=1000, session_user_id=U, submission_user_id=U,
              chunks=chunks, audio_ms=9000, audio_sha256="a" * 64, seen_audio_sha256=set(), heard=heard)
    kw.update(over)
    return p.verify(**kw)


def test_an_honest_live_capture_is_verified():
    v = honest()
    assert v.verified and v.reasons == ()


def test_verify_takes_no_client_time_at_all():
    assert not any("client" in n or "timestamp" in n for n in inspect.signature(p.verify).parameters)


def test_replay_of_an_already_verified_audio_is_refused():
    assert "audio_replayed" in honest(seen_audio_sha256={"a" * 64}).reasons


def test_a_bulk_uploaded_prerecorded_file_is_refused_because_it_arrives_faster_than_real_time():
    burst = [p.ChunkFact(i, T0 + timedelta(seconds=1, milliseconds=50 * i), 4000) for i in range(9)]      # the whole 9 s of audio inside half a second
    assert "faster_than_real_time" in honest(chunks=burst).reasons


@pytest.mark.parametrize("k", [0, 1, 2, 3])
def test_one_wrong_challenge_word_out_of_four_is_refused(k):
    heard = [p.HeardWord("amber", 2000, 2500, 0.9), p.HeardWord("river", 3000, 3500, 0.9), p.HeardWord("candle", 6500, 7000, 0.9), p.HeardWord("marble", 7500, 8000, 0.9)]
    heard[k] = p.HeardWord("lemon", heard[k].start_ms, heard[k].end_ms, 0.95)
    v = honest(heard=heard)
    assert not v.verified and f"word_{k + 1}_missing" in v.reasons


def test_a_low_confidence_word_does_not_count():
    h = [p.HeardWord("amber", 2000, 2500, 0.9), p.HeardWord("river", 3000, 3500, 0.2), p.HeardWord("candle", 6500, 7000, 0.9), p.HeardWord("marble", 7500, 8000, 0.9)]
    assert "word_2_missing" in honest(heard=h).reasons


def test_the_words_must_come_in_the_issued_order():
    h = [p.HeardWord("river", 2000, 2500, 0.9), p.HeardWord("amber", 3000, 3500, 0.9), p.HeardWord("candle", 6500, 7000, 0.9), p.HeardWord("marble", 7500, 8000, 0.9)]
    v = honest(heard=h)
    assert not v.verified and any(x.endswith("out_of_order") for x in v.reasons)


def test_old_speech_plus_challenge_words_at_the_start_is_refused_because_the_second_half_was_not_revealed_yet():
    h = [p.HeardWord("amber", 500, 900, 0.9), p.HeardWord("river", 1000, 1400, 0.9), p.HeardWord("candle", 1500, 1900, 0.9), p.HeardWord("marble", 2000, 2400, 0.9)]
    assert "second_half_before_reveal" in honest(heard=h).reasons


def test_a_slow_speaker_who_says_all_four_words_early_is_still_refused():
    # words 3-4 start at 3.7 s of audio, i.e. wall time ~3.7 s: before the reveal (5 s) + margin
    h = [p.HeardWord("amber", 800, 1200, 0.9), p.HeardWord("river", 2000, 2400, 0.9), p.HeardWord("candle", 3700, 4100, 0.9), p.HeardWord("marble", 4800, 5200, 0.9)]
    assert "second_half_before_reveal" in honest(heard=h).reasons


def test_delaying_the_last_chunk_does_not_make_early_words_look_late():
    # same early words, but the final chunk is held back 20 s: the estimate is anchored on the FIRST chunk, so the early words are still refused
    chunks = [p.ChunkFact(i, T0 + timedelta(seconds=1 + i), 4000) for i in range(5)] + [p.ChunkFact(5, T0 + timedelta(seconds=26), 4000)]
    h = [p.HeardWord("amber", 300, 700, 0.9), p.HeardWord("river", 800, 1200, 0.9), p.HeardWord("candle", 1500, 1900, 0.9), p.HeardWord("marble", 2000, 2400, 0.9)]
    assert "second_half_before_reveal" in honest(chunks=chunks, audio_ms=6000, heard=h).reasons


def test_KNOWN_LIMITATION_an_attacker_who_waits_for_the_reveal_and_streams_a_pre_assembled_file_in_real_time_is_NOT_detected():
    # Documented residual risk (threat model T3): wait until the later words are shown, assemble old speech + the four words offline, then stream it at real-time speed. The streaming time is
    # truthful, the content is not. Only a speaker / device attestation (owner decision) or a human check can close this.
    chunks = [p.ChunkFact(i, T0 + timedelta(seconds=7 + i), 4000) for i in range(9)]                      # streaming starts after the reveal
    assert honest(chunks=chunks).verified


def test_a_recording_that_started_long_before_the_session_cannot_hide_inside_the_time_bound():
    # 60 s of audio but only 9 s of upload time: the real-time rule refuses it whatever the words say
    assert "faster_than_real_time" in honest(audio_ms=60000).reasons


def test_other_user_gap_expiry_before_issue_and_short_audio():
    assert "other_user" in honest(submission_user_id=uuid.uuid4()).reasons
    gap = [p.ChunkFact(i if i < 4 else i + 1, T0 + timedelta(seconds=1 + i), 4000) for i in range(9)]
    assert "chunk_gap" in honest(chunks=gap).reasons
    late = [p.ChunkFact(i, T0 + timedelta(seconds=175 + i), 4000) for i in range(9)]
    assert "expired" in honest(chunks=late).reasons
    early = [p.ChunkFact(i, T0 - timedelta(seconds=5) + timedelta(seconds=i), 4000) for i in range(9)]
    assert "chunk_before_issue" in honest(chunks=early).reasons
    assert "too_short" in honest(audio_ms=900).reasons
    assert "no_chunks" in honest(chunks=[]).reasons


def test_KNOWN_LIMITATION_a_second_voice_or_a_live_relay_that_speaks_the_words_in_real_time_is_NOT_detected():
    # Documented, not hidden: nothing in this verifier can tell whose voice it is. This test exists so nobody mistakes a verified result for speaker authentication.
    assert honest().verified
