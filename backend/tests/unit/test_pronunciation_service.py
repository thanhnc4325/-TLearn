"""Unit tests for the experimental pronunciation-scoring orchestrator
(LOCAL-PRONUNCIATION-PROTOTYPE). The engine itself (torch/torchaudio/
transformers) is always mocked here -- these tests assert the
service's own contract: never raise, never fabricate a score, and
degrade to a specific `status` for every failure mode. Uses only
synthetic placeholder bytes, never a real recording."""

from unittest.mock import MagicMock, patch

from app.services.speaking.pronunciation.base import (
    AlignmentResult,
    PhonemeResult,
    PronunciationDependenciesUnavailableError,
    PronunciationEngineError,
    ProsodyResult,
    WordAlignment,
)
from app.services.speaking.pronunciation.service import score_pronunciation


def _make_alignment() -> AlignmentResult:
    return AlignmentResult(
        words=[WordAlignment(word="HELLO", start_frame=0, end_frame=10, align_score=9.5)],
        mean_align_score=9.5,
        emission_frames=50,
    )


def _make_phoneme() -> PhonemeResult:
    return PhonemeResult(decoded_phonemes="h ə l oʊ", raw_logit_frames=50)


def _make_prosody() -> ProsodyResult:
    return ProsodyResult(mean_pitch_hz=180.0, voiced_frame_ratio=0.9, rms_energy=0.05)


def test_score_pronunciation_returns_insufficient_data_when_no_reference_text() -> None:
    """No reference text (free-topic submission) -- must never attempt to
    load the heavy engine at all."""
    target = "app.services.speaking.pronunciation.service.get_pronunciation_engine"
    with patch(target) as get_engine:
        result = score_pronunciation(
            wav_bytes=b"fake-wav", reference_text=None, audio_passed_silence_check=True
        )
    get_engine.assert_not_called()
    assert result["status"] == "insufficient_data"
    assert result["reason"] == "no_reference_text"


def test_score_pronunciation_returns_insufficient_data_for_blank_reference_text() -> None:
    target = "app.services.speaking.pronunciation.service.get_pronunciation_engine"
    with patch(target) as get_engine:
        result = score_pronunciation(
            wav_bytes=b"fake-wav", reference_text="   ", audio_passed_silence_check=True
        )
    get_engine.assert_not_called()
    assert result["status"] == "insufficient_data"


def test_score_pronunciation_ok_when_all_three_stages_succeed() -> None:
    engine = MagicMock()
    engine.align.return_value = _make_alignment()
    engine.score_phonemes.return_value = _make_phoneme()
    engine.analyze_prosody.return_value = _make_prosody()

    with patch(
        "app.services.speaking.pronunciation.service.get_pronunciation_engine",
        return_value=engine,
    ):
        result = score_pronunciation(
            wav_bytes=b"fake-wav",
            reference_text="Hello world",
            audio_passed_silence_check=True,
        )

    assert result["status"] == "ok"
    assert result["reference_text"] == "Hello world"
    assert result["alignment"]["mean_align_score"] == 9.5
    assert result["phoneme"]["decoded_phonemes"] == "h ə l oʊ"
    assert result["prosody"]["mean_pitch_hz"] == 180.0
    assert "note" in result


def test_score_pronunciation_skips_prosody_when_audio_did_not_pass_silence_check() -> None:
    """Stage 1 found the pitch detector reports a false 'fully voiced'
    result on digital silence -- prosody must never even be attempted on
    audio that did not pass the existing RMS gate."""
    engine = MagicMock()
    engine.align.return_value = _make_alignment()
    engine.score_phonemes.return_value = _make_phoneme()

    with patch(
        "app.services.speaking.pronunciation.service.get_pronunciation_engine",
        return_value=engine,
    ):
        result = score_pronunciation(
            wav_bytes=b"fake-wav",
            reference_text="Hello world",
            audio_passed_silence_check=False,
        )

    engine.analyze_prosody.assert_not_called()
    assert result["status"] == "ok"
    assert result["prosody"] is None


def test_score_pronunciation_returns_dependencies_unavailable_when_torch_not_installed() -> None:
    engine = MagicMock()
    engine.align.side_effect = PronunciationDependenciesUnavailableError("torch not installed")

    with patch(
        "app.services.speaking.pronunciation.service.get_pronunciation_engine",
        return_value=engine,
    ):
        result = score_pronunciation(
            wav_bytes=b"fake-wav",
            reference_text="Hello world",
            audio_passed_silence_check=True,
        )

    assert result["status"] == "dependencies_unavailable"
    assert "torch not installed" in result["reason"]


def test_score_pronunciation_returns_insufficient_data_when_alignment_fails() -> None:
    engine = MagicMock()
    engine.align.side_effect = PronunciationEngineError("could not decode audio")

    with patch(
        "app.services.speaking.pronunciation.service.get_pronunciation_engine",
        return_value=engine,
    ):
        result = score_pronunciation(
            wav_bytes=b"fake-wav",
            reference_text="Hello world",
            audio_passed_silence_check=True,
        )

    assert result["status"] == "insufficient_data"
    assert "alignment_failed" in result["reason"]


def test_score_pronunciation_returns_error_on_unexpected_alignment_exception() -> None:
    """A totally unexpected exception type (not one of the named engine
    errors) must still degrade to a status, never raise."""
    engine = MagicMock()
    engine.align.side_effect = RuntimeError("totally unexpected")

    with patch(
        "app.services.speaking.pronunciation.service.get_pronunciation_engine",
        return_value=engine,
    ):
        result = score_pronunciation(
            wav_bytes=b"fake-wav",
            reference_text="Hello world",
            audio_passed_silence_check=True,
        )

    assert result["status"] == "error"
    assert "totally unexpected" in result["reason"]


def test_score_pronunciation_keeps_alignment_when_phoneme_scoring_fails() -> None:
    """Phoneme scoring is independent of alignment succeeding -- a phoneme
    failure must not discard the alignment result already computed."""
    engine = MagicMock()
    engine.align.return_value = _make_alignment()
    engine.score_phonemes.side_effect = RuntimeError("phoneme model crashed")
    engine.analyze_prosody.return_value = _make_prosody()

    with patch(
        "app.services.speaking.pronunciation.service.get_pronunciation_engine",
        return_value=engine,
    ):
        result = score_pronunciation(
            wav_bytes=b"fake-wav",
            reference_text="Hello world",
            audio_passed_silence_check=True,
        )

    assert result["status"] == "ok"
    assert result["alignment"] is not None
    assert result["phoneme"] is None
    assert result["prosody"] is not None


def test_score_pronunciation_keeps_other_stages_when_prosody_returns_invalid_result() -> None:
    engine = MagicMock()
    engine.align.return_value = _make_alignment()
    engine.score_phonemes.return_value = _make_phoneme()
    engine.analyze_prosody.side_effect = ValueError("pitch detector produced nonsense")

    with patch(
        "app.services.speaking.pronunciation.service.get_pronunciation_engine",
        return_value=engine,
    ):
        result = score_pronunciation(
            wav_bytes=b"fake-wav",
            reference_text="Hello world",
            audio_passed_silence_check=True,
        )

    assert result["status"] == "ok"
    assert result["phoneme"] is not None
    assert result["prosody"] is None
