"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError } from "@/services/api-client";
import { speakingService } from "@/services/speaking.service";
import type { PronunciationResult, SpeakingSubmission } from "@/types/speaking";

// Browsers vary in which audio MIME types MediaRecorder can actually
// produce (e.g. Safari commonly only supports audio/mp4, which the backend
// does not accept — see _AUDIO_EXTENSION_ALLOWLIST in speaking_service.py:
// only webm/wav/ogg). We never fall back silently to an unsupported type,
// and never transcode client-side (no new package for that in this phase).
const SUPPORTED_MIME_TYPES = ["audio/webm", "audio/ogg"] as const;

const MAX_UPLOAD_BYTES = 15 * 1024 * 1024; // backend: max_audio_upload_size_mb = 15

// The recording is uploaded as one file (POST /speaking/submissions). The student is NOT asked to read verification words first (Owner decision 2026-12-18: the
// server-timed capture with four challenge words is no longer used by this page). The backend refuses audio longer than audio_max_duration_seconds = 300 s,
// so the recording stops itself a little earlier.
const MAX_RECORDING_SECONDS = 290;

// Polling tuning (frontend UX parameters, not backend-approved thresholds —
// chosen as reasonable defaults given observed real Ollama+Vosk latency of
// roughly 15-25s per LOCAL-AI-11C-10B/11B; flagged here, not silently
// buried, since no prior phase approved a specific polling cadence).
const POLL_INTERVAL_MS = 3_000;
const POLL_WARN_AFTER_MS = 45_000;
const POLL_TIMEOUT_MS = 180_000;
const MAX_CONSECUTIVE_NETWORK_FAILURES = 3;

// EXPERIMENTAL (LOCAL-PRONUNCIATION-PROTOTYPE) — the pronunciation stage
// runs AFTER the main submission is already committed as "completed" (see
// pipeline.py), so a short, bounded retry window covers the gap between
// the submission flipping to "completed" and the pronunciation JSON
// actually being written. Never retries indefinitely — a genuine
// "not_available" (flag off, no reference text, etc.) must still resolve
// to that status rather than spin forever.
const PRONUNCIATION_RETRY_INTERVAL_MS = 2_000;
const PRONUNCIATION_MAX_RETRIES = 5;

export type MicPhase = "idle" | "requesting" | "recording" | "recorded";
export type SubmitPhase = "idle" | "uploading" | "processing" | "completed" | "failed" | "error";

export interface UseSpeakingPracticeOptions {
  // Additive, optional — omitting all three keeps the exact pre-existing
  // free-topic behavior (LOCAL-SPEAKUP-INTEGRATION Phase F2/E4).
  initialTopic?: string;
  sentenceId?: string;
  questionId?: string;
}

function pickSupportedMimeType(): string | null {
  if (typeof MediaRecorder === "undefined") return null;
  for (const type of SUPPORTED_MIME_TYPES) {
    if (MediaRecorder.isTypeSupported(type)) return type;
  }
  return null;
}

function extensionForMimeType(mimeType: string): string {
  return mimeType.startsWith("audio/ogg") ? "ogg" : "webm";
}

export function useSpeakingPractice(options: UseSpeakingPracticeOptions = {}) {
  const [topic, setTopic] = useState(options.initialTopic ?? "");

  const [micPhase, setMicPhase] = useState<MicPhase>("idle");
  const [recordingSeconds, setRecordingSeconds] = useState(0);
  const [audioUrl, setAudioUrl] = useState<string | null>(null);
  const [micError, setMicError] = useState<string | null>(null);

  const [submitPhase, setSubmitPhase] = useState<SubmitPhase>("idle");
  const [submission, setSubmission] = useState<SpeakingSubmission | null>(null);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [pollTimedOut, setPollTimedOut] = useState(false);
  const [pollTakingLong, setPollTakingLong] = useState(false);
  // EXPERIMENTAL (LOCAL-PRONUNCIATION-PROTOTYPE) — null means "not fetched
  // yet"; a real result (even status "not_available"/"disabled"/"error")
  // means the fetch resolved. Never blocks or errors the main submission
  // UI if this fails.
  const [pronunciation, setPronunciation] = useState<PronunciationResult | null>(null);

  const mediaRecorderRef = useRef<MediaRecorder | null>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const audioChunksRef = useRef<Blob[]>([]);
  const audioBlobRef = useRef<Blob | null>(null);
  const mimeTypeRef = useRef<string | null>(null);
  const recordingTimerRef = useRef<ReturnType<typeof setInterval> | null>(null);

  const pollIntervalRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const pollStartedAtRef = useRef<number | null>(null);
  const consecutiveNetworkFailuresRef = useRef(0);
  // Bumped on every new submission attempt; any in-flight poll response for
  // an older generation is discarded, so a stale fetch can never overwrite
  // a newer submission's result.
  const generationRef = useRef(0);
  const activeSubmissionIdRef = useRef<string | null>(null);
  const mountedRef = useRef(true);

  const revokeAudioUrl = useCallback(() => {
    setAudioUrl((prev) => {
      if (prev) URL.revokeObjectURL(prev);
      return null;
    });
  }, []);

  const stopMediaStream = useCallback(() => {
    streamRef.current?.getTracks().forEach((track) => track.stop());
    streamRef.current = null;
  }, []);

  const clearRecordingTimer = useCallback(() => {
    if (recordingTimerRef.current) {
      clearInterval(recordingTimerRef.current);
      recordingTimerRef.current = null;
    }
  }, []);

  const stopPolling = useCallback(() => {
    if (pollIntervalRef.current) {
      clearInterval(pollIntervalRef.current);
      pollIntervalRef.current = null;
    }
    pollStartedAtRef.current = null;
  }, []);

  // --- Recording -----------------------------------------------------------

  const startRecording = useCallback(async () => {
    setMicError(null);
    const mimeType = pickSupportedMimeType();
    if (!mimeType) {
      setMicError(
        "Trình duyệt của bạn không hỗ trợ ghi âm ở định dạng WebM hoặc OGG mà hệ thống yêu cầu. Vui lòng thử lại bằng Google Chrome hoặc Firefox."
      );
      return;
    }

    setMicPhase("requesting");
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      streamRef.current = stream;
      mimeTypeRef.current = mimeType;

      const mediaRecorder = new MediaRecorder(stream, { mimeType });
      mediaRecorderRef.current = mediaRecorder;
      audioChunksRef.current = [];

      mediaRecorder.ondataavailable = (event) => {
        if (event.data.size > 0) {
          audioChunksRef.current.push(event.data);
        }
      };

      mediaRecorder.onstop = () => {
        const blob = new Blob(audioChunksRef.current, { type: mimeType });
        audioBlobRef.current = blob;
        revokeAudioUrl();
        setAudioUrl(URL.createObjectURL(blob));
        stopMediaStream();
        setMicPhase("recorded");
      };

      mediaRecorder.start();
      setMicPhase("recording");
      setRecordingSeconds(0);
      clearRecordingTimer();
      recordingTimerRef.current = setInterval(() => {
        setRecordingSeconds((prev) => {
          if (prev + 1 >= MAX_RECORDING_SECONDS && mediaRecorderRef.current?.state === "recording") {
            mediaRecorderRef.current.stop();
            clearRecordingTimer();
          }
          return prev + 1;
        });
      }, 1000);
    } catch {
      setMicPhase("idle");
      setMicError(
        "Không thể truy cập microphone. Vui lòng cấp quyền truy cập microphone cho trình duyệt và thử lại."
      );
    }
  }, [clearRecordingTimer, revokeAudioUrl, stopMediaStream]);

  const stopRecording = useCallback(() => {
    if (mediaRecorderRef.current && micPhase === "recording") {
      mediaRecorderRef.current.stop();
      clearRecordingTimer();
    }
  }, [clearRecordingTimer, micPhase]);

  const resetRecording = useCallback(() => {
    clearRecordingTimer();
    stopMediaStream();
    revokeAudioUrl();
    audioBlobRef.current = null;
    mimeTypeRef.current = null;
    setRecordingSeconds(0);
    setMicPhase("idle");
    setMicError(null);
  }, [clearRecordingTimer, revokeAudioUrl, stopMediaStream]);

  // --- Submit + polling ------------------------------------------------------

  // EXPERIMENTAL (LOCAL-PRONUNCIATION-PROTOTYPE) — fetches once the main
  // submission is "completed", retrying a bounded number of times if the
  // result isn't written yet (see the constants above). Never surfaces an
  // error to the main submission UI — a failed fetch just leaves
  // `pronunciation` as whatever it last resolved to (or null). Held in a
  // ref (not just a useCallback) so the retry's own `setTimeout` can call
  // the latest version of itself without a before-declaration reference.
  const fetchPronunciationRef = useRef<
    (generation: number, submissionId: string, attempt?: number) => Promise<void>
  >(async () => {});

  const fetchPronunciationImpl = useCallback(
    async (generation: number, submissionId: string, attempt = 0) => {
      try {
        const result = await speakingService.getPronunciation(submissionId);
        if (!mountedRef.current || generation !== generationRef.current) return;
        if (result.status === "not_available" && attempt < PRONUNCIATION_MAX_RETRIES) {
          setTimeout(() => {
            void fetchPronunciationRef.current(generation, submissionId, attempt + 1);
          }, PRONUNCIATION_RETRY_INTERVAL_MS);
          return;
        }
        setPronunciation(result);
      } catch {
        // Silently leaves `pronunciation` as-is -- this experimental
        // feature must never surface an error on top of a successfully
        // completed submission.
      }
    },
    []
  );

  // Assigned via an effect, not during render, per the lint rule's own
  // guidance (refs must not be written while rendering) -- the ref exists
  // only so the retry's `setTimeout` closure can reach the latest version
  // of this (stably-identitied, empty-deps) callback.
  useEffect(() => {
    fetchPronunciationRef.current = fetchPronunciationImpl;
  }, [fetchPronunciationImpl]);

  const applySubmissionResult = useCallback((generation: number, result: SpeakingSubmission) => {
    if (!mountedRef.current || generation !== generationRef.current) return;
    setSubmission(result);
    if (result.status === "completed") {
      setSubmitPhase("completed");
      stopPolling();
      void fetchPronunciationRef.current(generation, result.id);
    } else if (result.status === "failed") {
      setSubmitPhase("failed");
      stopPolling();
    }
    // status === "processing": keep polling, phase stays "processing".
  }, [stopPolling]);

  const pollOnce = useCallback(async (generation: number, submissionId: string) => {
    try {
      const result = await speakingService.getSubmission(submissionId);
      consecutiveNetworkFailuresRef.current = 0;
      applySubmissionResult(generation, result);
    } catch (err) {
      if (!mountedRef.current || generation !== generationRef.current) return;
      // Distinguish: a real HTTP error from the backend (e.g. 404/403) is
      // not a transient network issue -- stop immediately. A thrown
      // network-level error (fetch itself failed) is retried a limited
      // number of times before giving up, per the safe-default rule: when
      // in doubt, surface an error rather than retry forever.
      if (err instanceof ApiError) {
        stopPolling();
        setSubmitPhase("error");
        setSubmitError(
          err instanceof Error ? err.message : "Không thể lấy kết quả bài nộp."
        );
        return;
      }
      consecutiveNetworkFailuresRef.current += 1;
      if (consecutiveNetworkFailuresRef.current >= MAX_CONSECUTIVE_NETWORK_FAILURES) {
        stopPolling();
        setSubmitPhase("error");
        setSubmitError(
          "Mất kết nối khi đang kiểm tra kết quả. Vui lòng kiểm tra mạng và thử lại."
        );
      }
    }
  }, [applySubmissionResult, stopPolling]);

  const startPolling = useCallback((generation: number, submissionId: string) => {
    stopPolling();
    activeSubmissionIdRef.current = submissionId;
    consecutiveNetworkFailuresRef.current = 0;
    pollStartedAtRef.current = Date.now();
    setPollTimedOut(false);
    setPollTakingLong(false);

    pollIntervalRef.current = setInterval(() => {
      if (!mountedRef.current || generation !== generationRef.current) return;
      const elapsed = Date.now() - (pollStartedAtRef.current ?? Date.now());
      if (elapsed >= POLL_TIMEOUT_MS) {
        stopPolling();
        setPollTimedOut(true);
        return;
      }
      if (elapsed >= POLL_WARN_AFTER_MS) {
        setPollTakingLong(true);
      }
      void pollOnce(generation, submissionId);
    }, POLL_INTERVAL_MS);

    // Also check immediately rather than waiting a full interval.
    void pollOnce(generation, submissionId);
  }, [pollOnce, stopPolling]);

  // null = no selector shown (feature off): the request is the unchanged legacy shape.
  const [modelOptionId, setModelOptionId] = useState<string | null>(null);

  const submit = useCallback(async () => {
    const trimmedTopic = topic.trim();
    const blob = audioBlobRef.current;
    const mimeType = mimeTypeRef.current;

    if (!trimmedTopic) {
      setSubmitError("Vui lòng nhập chủ đề bài nói trước khi gửi.");
      setSubmitPhase("error");
      return;
    }
    if (!blob || blob.size === 0) {
      setSubmitError("Không có bản ghi âm hợp lệ để gửi. Vui lòng ghi âm lại.");
      setSubmitPhase("error");
      return;
    }
    if (blob.size > MAX_UPLOAD_BYTES) {
      setSubmitError("File ghi âm vượt quá giới hạn 15MB. Vui lòng ghi âm ngắn hơn.");
      setSubmitPhase("error");
      return;
    }
    if (!mimeType) {
      setSubmitError("Không xác định được định dạng ghi âm. Vui lòng ghi âm lại.");
      setSubmitPhase("error");
      return;
    }

    // Bump generation + set phase synchronously, before any await, so a
    // rapid double-click cannot start two uploads for the same recording.
    generationRef.current += 1;
    const generation = generationRef.current;
    setSubmitPhase("uploading");
    setSubmitError(null);
    setSubmission(null);
    setPronunciation(null);

    try {
      const filename = `recording.${extensionForMimeType(mimeType)}`;
      const statusResult = await speakingService.createSubmission(trimmedTopic, blob, filename, {
        sentenceId: options.sentenceId,
        questionId: options.questionId,
        modelOptionId: modelOptionId ?? undefined,
      });
      const submissionId = statusResult.submissionId;
      if (!mountedRef.current || generation !== generationRef.current) return;
      setSubmitPhase("processing");
      startPolling(generation, submissionId);
    } catch (err) {
      if (!mountedRef.current || generation !== generationRef.current) return;
      setSubmitPhase("error");
      setSubmitError(
        err instanceof Error ? err.message : "Gửi bài nói thất bại. Vui lòng thử lại."
      );
    }
  }, [startPolling, topic, options.sentenceId, options.questionId, modelOptionId]);

  const retryPollNow = useCallback(() => {
    const submissionId = activeSubmissionIdRef.current;
    if (!submissionId) return;
    const generation = generationRef.current;
    setPollTimedOut(false);
    startPolling(generation, submissionId);
  }, [startPolling]);

  const startOver = useCallback(() => {
    generationRef.current += 1; // invalidate any still-in-flight poll
    stopPolling();
    resetRecording();
    setSubmitPhase("idle");
    setSubmission(null);
    setPronunciation(null);
    setSubmitError(null);
    setPollTimedOut(false);
    setPollTakingLong(false);
    activeSubmissionIdRef.current = null;
  }, [resetRecording, stopPolling]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      clearRecordingTimer();
      stopPolling();
      stopMediaStream();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const canSubmit =
    micPhase === "recorded" && topic.trim().length > 0 && submitPhase !== "uploading";

  return {
    topic,
    setTopic,
    modelOptionId,
    setModelOptionId,
    micPhase,
    recordingSeconds,
    audioUrl,
    micError,
    startRecording,
    stopRecording,
    resetRecording,
    submitPhase,
    submission,
    pronunciation,
    submitError,
    pollTimedOut,
    pollTakingLong,
    canSubmit,
    submit,
    retryPollNow,
    startOver,
  };
}
