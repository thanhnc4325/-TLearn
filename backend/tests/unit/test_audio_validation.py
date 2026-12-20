"""Upload-time audio validation (Round 10): signature, decode, duration, MIME, size; standard HTTP statuses.
All audio is generated (sine tones); nothing here is a recording of a person."""
import asyncio
import subprocess
import tempfile
from pathlib import Path

import pytest
from fastapi import HTTPException

from app.services.speaking import audio_validation as av
from tests.unit.audio_fixtures import valid_audio, wav_bytes


def reject(data, ext, **kw):
    with pytest.raises(av.AudioRejected) as e:
        av.inspect_audio(data, extension=ext, **kw)
    return e.value


@pytest.mark.parametrize("ext", ["wav", "webm", "ogg"])
def test_valid_audio_in_each_supported_container_is_accepted(ext):
    f = av.inspect_audio(valid_audio(ext, 1.0), extension=ext, content_type=f"audio/{ext}")
    assert f.container == ext and 0.8 <= f.duration_s <= 1.3 and f.sample_rate > 0 and f.channels >= 1


def test_webm_without_duration_header_uses_decoded_length():
    # MediaRecorder output has no duration in the header; ffmpeg's live-muxed webm is the closest synthetic equivalent
    with tempfile.TemporaryDirectory() as t:
        src, dst = Path(t) / "a.wav", Path(t) / "a.webm"
        src.write_bytes(wav_bytes(1.5))
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(src), "-c:a", "libopus", "-live", "1", str(dst)], check=True, capture_output=True)
        f = av.inspect_audio(dst.read_bytes(), extension="webm")
    assert 1.2 <= f.duration_s <= 1.8


def test_not_audio_bytes_named_webm_are_refused_415():
    e = reject(b"this is plainly not audio " * 10, "webm", content_type="audio/webm")
    assert (e.code, e.status_code) == ("signature_mismatch", 415)


def test_pdf_bytes_named_wav_are_refused_415():
    assert reject(b"%PDF-1.7\n" + b"x" * 100, "wav").status_code == 415


def test_extension_must_match_the_signature():
    e = reject(valid_audio("ogg"), "wav")
    assert (e.code, e.status_code) == ("signature_mismatch", 415)


def test_unsupported_extension_415():
    assert reject(valid_audio("wav"), "mp3").code == "unsupported_extension"
    assert reject(valid_audio("wav"), "").status_code == 415


@pytest.mark.parametrize("mime", ["text/html", "image/png", "application/pdf", "application/x-msdownload"])
def test_client_declared_non_audio_mime_is_refused_even_if_bytes_look_fine(mime):
    e = reject(valid_audio("wav"), "wav", content_type=mime)
    assert (e.code, e.status_code) == ("unsupported_mime", 415)


@pytest.mark.parametrize("mime", [None, "", "audio/webm;codecs=opus", "video/webm", "application/octet-stream", "audio/x-wav"])
def test_browser_mime_variants_are_accepted_as_hints(mime):
    av.inspect_audio(valid_audio("wav"), extension="wav", content_type=mime)


def test_client_mime_is_never_trusted_over_content():
    # claims audio/wav, extension wav, but the bytes are a PE executable header
    assert reject(b"MZ\x90\x00" + b"\x00" * 200, "wav", content_type="audio/wav").code == "signature_mismatch"


def test_empty_is_422():
    e = reject(b"", "wav")
    assert (e.code, e.status_code) == ("empty_audio", 422)


def test_too_large_is_413_before_any_decoding():
    e = reject(b"RIFF" + b"x" * 2048, "wav", max_bytes=1024)
    assert (e.code, e.status_code) == ("too_large", 413)


def test_valid_header_with_garbage_body_is_corrupt_422():
    good = wav_bytes(1.0)
    bad = good[:44] + bytes((i * 37) % 251 for i in range(len(good) - 44)) if False else good[:20] + b"\xff" * 24 + good[44:]
    e = reject(bad, "wav")
    assert e.status_code == 422 and e.code in {"corrupt_audio", "no_audio_stream"}


def test_truncated_ogg_is_not_silently_accepted_as_good():
    data = valid_audio("ogg", 2.0)
    try:
        f = av.inspect_audio(data[: len(data) // 2], extension="ogg")
        assert f.duration_s < 2.0  # a clean cut at a page boundary is decodable: it must report the shorter true length
    except av.AudioRejected as e:
        assert e.status_code == 422


def test_header_only_wav_has_no_audio_and_is_refused():
    e = reject(wav_bytes(1.0)[:44], "wav")
    assert e.status_code == 422


def test_too_short_and_too_long(monkeypatch):
    assert reject(wav_bytes(0.05), "wav").code == "too_short"
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "audio_max_duration_seconds", 2.0)
    e = reject(wav_bytes(3.0), "wav")
    assert (e.code, e.status_code) == ("too_long", 422)


def test_tool_missing_is_503_not_a_student_error(monkeypatch):
    def boom(*a, **k):
        raise FileNotFoundError("ffprobe")

    monkeypatch.setattr(av, "_run", boom)
    e = reject(wav_bytes(1.0), "wav")
    assert (e.code, e.status_code) == ("validator_unavailable", 503)


def test_messages_do_not_leak_tool_output_or_content():
    e = reject(b"secret-token-abc " * 20, "webm")
    assert "secret" not in e.message and "ffmpeg" not in e.message.lower()


def test_async_entry_point_raises_http_exception_with_the_same_status():
    async def go():
        return await av.validate_audio_upload(b"junk" * 10, extension="ogg")

    with pytest.raises(HTTPException) as e:
        asyncio.run(go())
    assert e.value.status_code == 415
