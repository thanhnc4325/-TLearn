"""CPU-only forced alignment + phoneme-CTC scoring + pitch/energy prosody,
adapted from the technique read (read-only) in SpeakUp's
`backend/app/services/speech/{alignment,pronunciation,prosody}/` -- this is
a fresh implementation written for TLearn's own module layout and result
shapes, not a copy of SpeakUp's source, and SpeakUp's source was never
modified to produce it.

Both models are loaded lazily and INDEPENDENTLY of each other, inside
`_ensure_align_loaded()`/`_ensure_phoneme_loaded()`, not at import time or
in `__init__` -- importing this module (and therefore
`app.services.speaking.pipeline`, and therefore the whole app) must never
require torch/torchaudio/transformers to be installed; only actually
scoring a submission does. This mirrors SpeakUp's own `factory.py`
docstring rationale for the same lazy-import discipline. The two loaders
are kept separate (not one shared `_ensure_loaded()`) because a real run
found the phoneme model's own loading to be unreliable against this
worker's exact `transformers` version -- see `_ensure_phoneme_loaded()`'s
own docstring and SPEAKING_PRONUNCIATION_DEMO_REPORT.md section 9. Keeping
them independent means that failure only disables phoneme scoring, never
alignment or prosody.

Licensing (verified fresh in Stage 1, see
SPEAKING_STAGE1_FEASIBILITY_REPORT.md section 2): torchaudio's
WAV2VEC2_ASR_BASE_960H bundle is MIT-licensed; facebook/wav2vec2-lv-60-
espeak-cv-ft is Apache-2.0-licensed. The latter is pinned to an exact
commit SHA (settings.speech_pronunciation_model_revision), not the mutable
`refs/pr/4` ref, per Stage 1's own finding that the mutable ref re-resolves
over the network on every process start."""

from typing import Any

from app.services.speaking.pronunciation.base import (
    AlignmentResult,
    PhonemeResult,
    PronunciationDependenciesUnavailableError,
    PronunciationEngineError,
    ProsodyResult,
    WordAlignment,
)

_MODEL_SAMPLE_RATE = 16000


class Wav2Vec2PronunciationEngine:
    def __init__(self, *, model_name: str, model_revision: str, device: str = "cpu") -> None:
        self._model_name = model_name
        self._model_revision = model_revision
        self._device_name = device
        # Typed `Any | None`, not the real torch/transformers classes --
        # those libraries are only ever imported lazily, inside methods
        # (see this class's own docstring and _ensure_loaded()), so a
        # top-level type-only import would defeat that discipline.
        self._align_model: Any | None = None
        self._align_labels: Any | None = None
        self._align_dictionary: dict[str, int] | None = None
        self._align_sample_rate: int | None = None
        self._phoneme_model: Any | None = None
        self._phoneme_processor: Any | None = None

    def _ensure_align_loaded(self) -> None:
        """Loaded independently of the phoneme model (see
        _ensure_phoneme_loaded()) -- a real run against this worker's own
        environment found `transformers==4.57.6` fails to load the
        phoneme model's tokenizer against this specific HF repo
        (Wav2Vec2PhonemeCTCTokenizer.from_pretrained silently returns a
        bool instead of a tokenizer instance -- reproduced directly, not
        assumed; see SPEAKING_PRONUNCIATION_DEMO_REPORT.md section 9).
        Keeping the two loaders separate means that known issue only
        disables phoneme scoring, not alignment or prosody too."""
        if self._align_model is not None:
            return
        try:
            import torch
            import torchaudio
        except ImportError as exc:
            raise PronunciationDependenciesUnavailableError(
                "torch/torchaudio are not installed in this worker process"
            ) from exc

        device = torch.device(self._device_name)
        bundle = torchaudio.pipelines.WAV2VEC2_ASR_BASE_960H
        self._align_model = bundle.get_model().to(device).eval()
        self._align_labels = bundle.get_labels()
        self._align_dictionary = {c: i for i, c in enumerate(self._align_labels)}
        self._align_sample_rate = bundle.sample_rate

    def _ensure_phoneme_loaded(self) -> None:
        if self._phoneme_model is not None:
            return
        try:
            import torch
        except ImportError as exc:
            raise PronunciationDependenciesUnavailableError(
                "torch is not installed in this worker process"
            ) from exc
        try:
            from transformers import Wav2Vec2ForCTC, Wav2Vec2Processor
        except ImportError as exc:
            raise PronunciationDependenciesUnavailableError(
                "transformers is not installed in this worker process"
            ) from exc

        device = torch.device(self._device_name)
        self._phoneme_processor = Wav2Vec2Processor.from_pretrained(
            self._model_name, revision=self._model_revision
        )
        self._phoneme_model = (
            Wav2Vec2ForCTC.from_pretrained(self._model_name, revision=self._model_revision)
            .to(device)
            .eval()
        )

    def warmup(self) -> None:
        """Pays the model-loading cost once, outside of any single
        submission's request path -- see factory.py's own docstring for
        when this is actually called (only if the feature flag is on).
        Alignment and phoneme loading are attempted independently -- a
        failure in one (see _ensure_phoneme_loaded()'s docstring) must not
        prevent the other from warming up."""
        try:
            self._ensure_align_loaded()
        except PronunciationDependenciesUnavailableError:
            pass
        try:
            self._ensure_phoneme_loaded()
        except Exception:  # noqa: BLE001 -- warmup must never crash worker startup
            pass

    def _load_waveform(self, wav_bytes: bytes):
        import io

        import torchaudio

        # `wav_bytes` is always this pipeline's own normalize_to_wav()
        # output (mono 16-bit PCM WAV) -- explicit `format="wav"` is
        # required here, not optional: a real run found torchaudio 2.5.1
        # cannot sniff the format from a bare BytesIO buffer (no filename/
        # extension to infer from) and raises "Couldn't find appropriate
        # backend to handle uri ... and format None" without it.
        waveform, sample_rate = torchaudio.load(io.BytesIO(wav_bytes), format="wav")
        if waveform.numel() == 0:
            raise PronunciationEngineError("Audio contains no samples")
        if waveform.shape[0] > 1:
            waveform = waveform.mean(dim=0, keepdim=True)
        return waveform, sample_rate

    def align(self, wav_bytes: bytes, reference_text: str) -> AlignmentResult:
        self._ensure_align_loaded()
        assert self._align_dictionary is not None
        assert self._align_model is not None
        import torch
        import torchaudio.functional as F

        waveform, sample_rate = self._load_waveform(wav_bytes)
        if sample_rate != self._align_sample_rate:
            waveform = F.resample(waveform, sample_rate, self._align_sample_rate)

        # The model's label set uses "|" as the word-boundary token, not a
        # literal space (confirmed via the loaded label list) -- without
        # this substitution, every space is simply absent from the
        # dictionary and silently dropped, collapsing the whole sentence
        # into one "word" below instead of grouping per real word.
        normalized_text = reference_text.upper().replace(" ", "|")
        reference_chars = [c for c in normalized_text if c in self._align_dictionary]
        tokens = [self._align_dictionary[c] for c in reference_chars]
        if not tokens:
            raise PronunciationEngineError(
                "Reference text produced zero valid tokens for this model's label set"
            )

        with torch.inference_mode():
            emissions, _ = self._align_model(waveform)
        targets = torch.tensor([tokens], dtype=torch.int32)
        input_lengths = torch.tensor([emissions.shape[1]])
        target_lengths = torch.tensor([len(tokens)])
        aligned_tokens, scores = F.forced_align(
            emissions, targets, input_lengths, target_lengths, blank=0
        )
        token_spans = F.merge_tokens(aligned_tokens[0], scores[0])
        words: list[WordAlignment] = []
        current_word_chars: list[str] = []
        current_start: int | None = None
        current_end: int | None = None
        current_scores: list[float] = []

        def _flush_word() -> None:
            if current_word_chars and current_start is not None and current_end is not None:
                words.append(
                    WordAlignment(
                        word="".join(current_word_chars),
                        start_frame=current_start,
                        end_frame=current_end,
                        align_score=(
                            sum(current_scores) / len(current_scores) if current_scores else 0.0
                        ),
                    )
                )

        for span, char in zip(token_spans, reference_chars, strict=False):
            if char == "|":
                _flush_word()
                current_word_chars, current_start, current_end, current_scores = [], None, None, []
                continue
            current_word_chars.append(char)
            current_start = span.start if current_start is None else current_start
            current_end = span.end
            current_scores.append(span.score)
        _flush_word()

        return AlignmentResult(
            words=words,
            mean_align_score=float(scores.mean().item()),
            emission_frames=int(emissions.shape[1]),
        )

    def score_phonemes(self, wav_bytes: bytes) -> PhonemeResult:
        self._ensure_phoneme_loaded()
        assert self._phoneme_model is not None
        assert self._phoneme_processor is not None
        import torch
        import torchaudio.functional as F

        waveform, sample_rate = self._load_waveform(wav_bytes)
        if sample_rate != _MODEL_SAMPLE_RATE:
            waveform = F.resample(waveform, sample_rate, _MODEL_SAMPLE_RATE)

        inputs = self._phoneme_processor(
            waveform.squeeze(0).numpy(), sampling_rate=_MODEL_SAMPLE_RATE, return_tensors="pt"
        )
        with torch.inference_mode():
            logits = self._phoneme_model(inputs.input_values).logits
        predicted_ids = torch.argmax(logits, dim=-1)
        decoded = self._phoneme_processor.batch_decode(predicted_ids)
        return PhonemeResult(
            decoded_phonemes=decoded[0] if decoded else "",
            raw_logit_frames=int(logits.shape[1]),
        )

    def analyze_prosody(self, wav_bytes: bytes) -> ProsodyResult:
        """Caller's responsibility, not this method's: only call this on
        audio that already passed the existing RMS silence gate (see
        service.py) -- Stage 1 found this pitch detector reports a false
        "fully voiced" signal on pure digital silence."""
        import torch
        import torchaudio.functional as F

        waveform, sample_rate = self._load_waveform(wav_bytes)
        pitch = F.detect_pitch_frequency(waveform, sample_rate)
        rms = torch.sqrt(torch.mean(waveform**2))
        nonzero_pitch = pitch[pitch > 0]
        return ProsodyResult(
            mean_pitch_hz=float(nonzero_pitch.mean().item()) if nonzero_pitch.numel() else None,
            voiced_frame_ratio=float((pitch > 0).float().mean().item()),
            rms_energy=float(rms.item()),
        )
