"""Unit tests for EspeakTtsProvider (AI Speaking Partner Phase 3) —
subprocess.run is always mocked; no real espeak-ng binary is invoked.
Mirrors test_speaking_audio_processing.py's exact mocking style for the
analogous ffmpeg subprocess wrapper."""

import subprocess
from unittest.mock import patch

import pytest

from app.services.speaking.tts.espeak_provider import EspeakTtsProvider, get_tts_provider
from app.services.speaking.tts.tts_provider import TtsError, TtsProvider


async def test_synthesize_returns_espeak_output_bytes() -> None:
    expected_wav = b"RIFF-fake-wav-bytes"

    def fake_run(cmd, **kwargs):
        output_path = cmd[cmd.index("-w") + 1]
        with open(output_path, "wb") as f:
            f.write(expected_wav)
        return subprocess.CompletedProcess(cmd, 0)

    with patch("subprocess.run", side_effect=fake_run) as mock_run:
        result = await EspeakTtsProvider().synthesize("Hello, how are you?")

    assert result == expected_wav
    args = mock_run.call_args[0][0]
    assert args[0] == "espeak-ng"
    assert "-v" in args and "en-us" in args
    assert "Hello, how are you?" in args


async def test_synthesize_uses_configured_voice_and_speed() -> None:
    def fake_run(cmd, **kwargs):
        output_path = cmd[cmd.index("-w") + 1]
        with open(output_path, "wb") as f:
            f.write(b"wav-bytes")
        return subprocess.CompletedProcess(cmd, 0)

    with patch("subprocess.run", side_effect=fake_run) as mock_run:
        await EspeakTtsProvider(voice="en-gb", speed_wpm=140).synthesize("text")

    args = mock_run.call_args[0][0]
    assert "en-gb" in args
    assert "140" in args


async def test_synthesize_raises_on_empty_text() -> None:
    with pytest.raises(TtsError, match="empty"):
        await EspeakTtsProvider().synthesize("   ")


async def test_synthesize_raises_on_process_error() -> None:
    def fake_run(cmd, **kwargs):
        raise subprocess.CalledProcessError(returncode=1, cmd=cmd, stderr=b"voice not found")

    with patch("subprocess.run", side_effect=fake_run):
        with pytest.raises(TtsError, match="espeak-ng failed"):
            await EspeakTtsProvider().synthesize("text")


async def test_synthesize_raises_on_timeout() -> None:
    def fake_run(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=20)

    with patch("subprocess.run", side_effect=fake_run):
        with pytest.raises(TtsError, match="timed out"):
            await EspeakTtsProvider().synthesize("text")


async def test_synthesize_raises_when_binary_missing() -> None:
    with patch("subprocess.run", side_effect=FileNotFoundError()):
        with pytest.raises(TtsError, match="espeak-ng binary not found"):
            await EspeakTtsProvider().synthesize("text")


async def test_synthesize_raises_on_empty_output_file() -> None:
    def fake_run(cmd, **kwargs):
        output_path = cmd[cmd.index("-w") + 1]
        open(output_path, "wb").close()  # produces the file but zero bytes
        return subprocess.CompletedProcess(cmd, 0)

    with patch("subprocess.run", side_effect=fake_run):
        with pytest.raises(TtsError, match="empty audio file"):
            await EspeakTtsProvider().synthesize("text")


def test_get_tts_provider_returns_singleton_espeak_instance() -> None:
    provider = get_tts_provider()
    assert isinstance(provider, TtsProvider)
    assert isinstance(provider, EspeakTtsProvider)
    assert get_tts_provider() is provider  # singleton
