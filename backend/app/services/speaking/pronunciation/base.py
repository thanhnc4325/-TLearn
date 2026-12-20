"""Result shapes and exceptions for the experimental pronunciation-scoring
stage (LOCAL-PRONUNCIATION-PROTOTYPE). Deliberately plain dataclasses, not
the Pydantic schemas in app/schemas/speaking.py — those describe the wire
response; these describe what the engine itself computed, before this
module's own service.py decides how (or whether) to expose it.

Every numeric score here is EXPERIMENTAL and UNVALIDATED against human
judgment (see SPEAKING_STAGE1_FEASIBILITY_REPORT.md and
SPEAKING_CLEANUP_AND_PRONUNCIATION_FEASIBILITY.md) -- callers must never
present it as a certified pronunciation grade."""

from dataclasses import dataclass


class PronunciationEngineError(Exception):
    """Raised by the engine for any failure that is specific to this stage
    (model not loaded, decode failure, alignment failure) -- never allowed
    to propagate into the main Speaking pipeline's own FAILED/COMPLETED
    status (see pipeline.py's isolated try/except around this stage)."""


class PronunciationDependenciesUnavailableError(PronunciationEngineError):
    """Raised when torch/torchaudio/transformers/phonemizer are not
    installed in this worker process -- expected whenever a worker image
    was built without the optional `pronunciation` extra (see
    pyproject.toml) even though the feature flag is on. Distinguished from
    other engine errors so the caller can log a clear, specific message
    instead of a generic failure."""


@dataclass(frozen=True)
class WordAlignment:
    word: str
    start_frame: int
    end_frame: int
    align_score: float


@dataclass(frozen=True)
class AlignmentResult:
    words: list[WordAlignment]
    mean_align_score: float
    emission_frames: int


@dataclass(frozen=True)
class PhonemeResult:
    decoded_phonemes: str
    raw_logit_frames: int


@dataclass(frozen=True)
class ProsodyResult:
    mean_pitch_hz: float | None
    voiced_frame_ratio: float
    rms_energy: float


@dataclass(frozen=True)
class PronunciationScoringResult:
    """Everything the engine produced for one (audio, reference_text) pair.
    `prosody` is intentionally Optional and separate from `alignment`/
    `phoneme`: Stage 1 found torchaudio's pitch detector reports a false
    "fully voiced" result on digital silence, so the caller (service.py)
    only attaches a prosody result when the audio already passed the
    existing RMS silence gate -- never computed from unvalidated audio."""

    reference_text: str
    alignment: AlignmentResult
    phoneme: PhonemeResult
    prosody: ProsodyResult | None
