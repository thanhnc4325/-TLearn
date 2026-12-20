"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError } from "@/services/api-client";
import { speakingConversationService } from "@/services/speaking-conversation.service";
import type { CourseLevel } from "@/types/course";
import type { SpeakingSession, SpeakingSessionTurn } from "@/types/speaking-session";

// Mirrors useSpeakingPractice.ts's exact MediaRecorder format constraints
// (and its reasoning: browsers vary in which audio MIME types they can
// actually produce; the backend only accepts webm/wav/ogg; never
// transcode client-side, never fall back silently to an unsupported type).
const SUPPORTED_MIME_TYPES = ["audio/webm", "audio/ogg"] as const;
const MAX_UPLOAD_BYTES = 15 * 1024 * 1024;

// Same polling cadence as useSpeakingPractice.ts, for the same reason:
// real Vosk+Ollama(+now TTS) latency observed in this project is roughly
// 10-30s per turn -- these are frontend UX parameters, not backend-
// approved thresholds.
const POLL_INTERVAL_MS = 3_000;
const POLL_WARN_AFTER_MS = 30_000;
const POLL_TIMEOUT_MS = 120_000;
const MAX_CONSECUTIVE_NETWORK_FAILURES = 3;

export type MicPhase = "idle" | "requesting" | "recording" | "recorded";
export type SessionPhase = "selecting" | "starting" | "start_error" | "active" | "ended";
export type TurnPhase = "idle" | "uploading" | "processing" | "error";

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

export function useSpeakingConversation() {
  const [topic, setTopic] = useState("");
  const [level, setLevel] = useState<CourseLevel>("beginner");

  const [sessionPhase, setSessionPhase] = useState<SessionPhase>("selecting");
  const [startError, setStartError] = useState<string | null>(null);
  const [session, setSession] = useState<SpeakingSession | null>(null);

  const [micPhase, setMicPhase] = useState<MicPhase>("idle");
  const [recordingSeconds, setRecordingSeconds] = useState(0);
  const [micError, setMicError] = useState<string | null>(null);

  const [turnPhase, setTurnPhase] = useState<TurnPhase>("idle");
  const [turnError, setTurnError] = useState<string | null>(null);
  const [pollTimedOut, setPollTimedOut] = useState(false);
  const [pollTakingLong, setPollTakingLong] = useState(false);

  const [playingTurnId, setPlayingTurnId] = useState<string | null>(null);
  const [audioPlaybackError, setAudioPlaybackError] = useState<string | null>(null);

  // Phase 5 — evaluation is already embedded in `session` (session.evaluation
  // / session.evaluationError), these just track the in-flight retry call.
  const [isRetryingEvaluation, setIsRetryingEvaluation] = useState(false);
  const [retryEvaluationError, setRetryEvaluationError] = useState<string | null>(null);
  const autoRetriedSessionIdRef = useRef<string | null>(null);

  const mediaRecorderRef = useRef<MediaRecorder | null>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const audioChunksRef = useRef<Blob[]>([]);
  const audioBlobRef = useRef<Blob | null>(null);
  const mimeTypeRef = useRef<string | null>(null);
  const recordingTimerRef = useRef<ReturnType<typeof setInterval> | null>(null);

  const pollIntervalRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const pollStartedAtRef = useRef<number | null>(null);
  const consecutiveNetworkFailuresRef = useRef(0);
  // Bumped on every new session/turn attempt; any in-flight poll response
  // for an older generation is discarded -- same pattern as
  // useSpeakingPractice.ts, prevents a stale response from overwriting
  // newer state after the learner moves on.
  const generationRef = useRef(0);
  const activeTurnIdRef = useRef<string | null>(null);
  const mountedRef = useRef(true);

  const audioElRef = useRef<HTMLAudioElement | null>(null);
  const audioObjectUrlRef = useRef<string | null>(null);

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

  // --- Audio playback (AI turns) ---------------------------------------------

  const stopAudio = useCallback(() => {
    if (audioElRef.current) {
      audioElRef.current.pause();
      audioElRef.current.currentTime = 0;
    }
    if (audioObjectUrlRef.current) {
      URL.revokeObjectURL(audioObjectUrlRef.current);
      audioObjectUrlRef.current = null;
    }
    setPlayingTurnId(null);
  }, []);

  const playTurnAudio = useCallback(
    async (sessionId: string, turn: SpeakingSessionTurn) => {
      if (!turn.hasAudio) return;
      setAudioPlaybackError(null);
      stopAudio();
      try {
        const blob = await speakingConversationService.getTurnAudioBlob(sessionId, turn.id);
        if (!mountedRef.current) return;
        const url = URL.createObjectURL(blob);
        audioObjectUrlRef.current = url;
        const audioEl = new Audio(url);
        audioElRef.current = audioEl;
        audioEl.onended = () => {
          if (mountedRef.current) setPlayingTurnId(null);
        };
        setPlayingTurnId(turn.id);
        await audioEl.play();
      } catch {
        // Non-fatal, matches backend's own non-fatal TTS design: the
        // text reply is already visible regardless of whether playback
        // succeeds.
        if (mountedRef.current) {
          setAudioPlaybackError("Không thể phát âm thanh phản hồi của AI.");
          setPlayingTurnId(null);
        }
      }
    },
    [stopAudio]
  );

  // Auto-play the latest AI turn's audio whenever the session's turn list
  // grows with a new completed assistant turn (covers both the opening
  // line right after session creation, and each new reply after a
  // learner turn completes) -- never auto-opens the microphone, only
  // plays audio the learner already triggered by starting/continuing the
  // session.
  const lastAutoPlayedTurnIdRef = useRef<string | null>(null);
  useEffect(() => {
    if (!session) return;
    const lastAssistantTurn = [...session.turns]
      .reverse()
      .find((t) => t.role === "assistant" && t.status === "completed");
    if (
      lastAssistantTurn &&
      lastAssistantTurn.hasAudio &&
      lastAssistantTurn.id !== lastAutoPlayedTurnIdRef.current
    ) {
      lastAutoPlayedTurnIdRef.current = lastAssistantTurn.id;
      void playTurnAudio(session.id, lastAssistantTurn);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [session]);

  // --- Session lifecycle -------------------------------------------------------

  const startSession = useCallback(async () => {
    const trimmedTopic = topic.trim();
    if (!trimmedTopic) {
      setStartError("Vui lòng nhập chủ đề bạn muốn luyện nói.");
      setSessionPhase("start_error");
      return;
    }
    generationRef.current += 1;
    const generation = generationRef.current;
    setSessionPhase("starting");
    setStartError(null);
    try {
      const newSession = await speakingConversationService.createSession(trimmedTopic, level);
      if (!mountedRef.current || generation !== generationRef.current) return;
      setSession(newSession);
      setSessionPhase("active");
    } catch (err) {
      if (!mountedRef.current || generation !== generationRef.current) return;
      setSessionPhase("start_error");
      setStartError(
        err instanceof Error ? err.message : "Không thể bắt đầu phiên luyện nói. Vui lòng thử lại."
      );
    }
  }, [topic, level]);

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
        if (event.data.size > 0) audioChunksRef.current.push(event.data);
      };
      mediaRecorder.onstop = () => {
        const blob = new Blob(audioChunksRef.current, { type: mimeType });
        audioBlobRef.current = blob;
        stopMediaStream();
        setMicPhase("recorded");
      };

      mediaRecorder.start();
      setMicPhase("recording");
      setRecordingSeconds(0);
      clearRecordingTimer();
      recordingTimerRef.current = setInterval(() => {
        setRecordingSeconds((prev) => prev + 1);
      }, 1000);
    } catch {
      setMicPhase("idle");
      setMicError(
        "Không thể truy cập microphone. Vui lòng cấp quyền truy cập microphone cho trình duyệt và thử lại."
      );
    }
  }, [clearRecordingTimer, stopMediaStream]);

  const stopRecording = useCallback(() => {
    if (mediaRecorderRef.current && micPhase === "recording") {
      mediaRecorderRef.current.stop();
      clearRecordingTimer();
    }
  }, [clearRecordingTimer, micPhase]);

  const resetRecording = useCallback(() => {
    clearRecordingTimer();
    stopMediaStream();
    audioBlobRef.current = null;
    mimeTypeRef.current = null;
    setRecordingSeconds(0);
    setMicPhase("idle");
    setMicError(null);
  }, [clearRecordingTimer, stopMediaStream]);

  // --- Submit turn + poll ----------------------------------------------------

  const pollOnce = useCallback(async (generation: number, sessionId: string) => {
    try {
      const updated = await speakingConversationService.getSessionAfterPoll(sessionId);
      consecutiveNetworkFailuresRef.current = 0;
      if (!mountedRef.current || generation !== generationRef.current) return;
      setSession(updated);

      const activeTurn = updated.turns.find((t) => t.id === activeTurnIdRef.current);
      if (!activeTurn) return;
      if (activeTurn.status === "completed") {
        setTurnPhase("idle");
        stopPolling();
        resetRecording();
      } else if (activeTurn.status === "failed") {
        setTurnPhase("error");
        setTurnError(activeTurn.processingError || "Không thể xử lý lượt nói này.");
        stopPolling();
      }
      // status === "processing": keep polling.
    } catch (err) {
      if (!mountedRef.current || generation !== generationRef.current) return;
      if (err instanceof ApiError) {
        stopPolling();
        setTurnPhase("error");
        setTurnError(err.message);
        return;
      }
      consecutiveNetworkFailuresRef.current += 1;
      if (consecutiveNetworkFailuresRef.current >= MAX_CONSECUTIVE_NETWORK_FAILURES) {
        stopPolling();
        setTurnPhase("error");
        setTurnError("Mất kết nối khi đang kiểm tra kết quả. Vui lòng kiểm tra mạng và thử lại.");
      }
    }
  }, [stopPolling, resetRecording]);

  const startPolling = useCallback((generation: number, sessionId: string) => {
    stopPolling();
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
      if (elapsed >= POLL_WARN_AFTER_MS) setPollTakingLong(true);
      void pollOnce(generation, sessionId);
    }, POLL_INTERVAL_MS);

    void pollOnce(generation, sessionId);
  }, [pollOnce, stopPolling]);

  const submitTurn = useCallback(async () => {
    if (!session) return;
    const blob = audioBlobRef.current;
    const mimeType = mimeTypeRef.current;
    if (!blob || blob.size === 0) {
      setTurnError("Không có bản ghi âm hợp lệ để gửi. Vui lòng ghi âm lại.");
      setTurnPhase("error");
      return;
    }
    if (blob.size > MAX_UPLOAD_BYTES) {
      setTurnError("File ghi âm vượt quá giới hạn 15MB. Vui lòng ghi âm ngắn hơn.");
      setTurnPhase("error");
      return;
    }
    if (!mimeType) {
      setTurnError("Không xác định được định dạng ghi âm. Vui lòng ghi âm lại.");
      setTurnPhase("error");
      return;
    }

    generationRef.current += 1;
    const generation = generationRef.current;
    setTurnPhase("uploading");
    setTurnError(null);

    try {
      const filename = `turn.${extensionForMimeType(mimeType)}`;
      const result = await speakingConversationService.createTurn(session.id, blob, filename);
      if (!mountedRef.current || generation !== generationRef.current) return;
      activeTurnIdRef.current = result.turnId;
      setTurnPhase("processing");
      startPolling(generation, session.id);
    } catch (err) {
      if (!mountedRef.current || generation !== generationRef.current) return;
      setTurnPhase("error");
      setTurnError(
        err instanceof Error ? err.message : "Gửi lượt nói thất bại. Vui lòng thử lại."
      );
      // A 409 here can mean the backend just auto-ended the session itself
      // (turn/duration limit hit, see conversation_service.py::
      // create_learner_turn()'s own auto-end branches) -- refetch so the UI
      // reflects status=ended instead of silently staying on "active" with
      // just a turn error shown.
      if (err instanceof ApiError && err.status === 409) {
        try {
          const refreshed = await speakingConversationService.getSession(session.id);
          if (!mountedRef.current || generation !== generationRef.current) return;
          if (refreshed.status === "ended") {
            setSession(refreshed);
            setSessionPhase("ended");
          }
        } catch {
          // Best-effort refresh only; the turn error above is still shown.
        }
      }
    }
  }, [session, startPolling]);

  const retryPollNow = useCallback(() => {
    if (!session) return;
    const generation = generationRef.current;
    setPollTimedOut(false);
    startPolling(generation, session.id);
  }, [session, startPolling]);

  const endSession = useCallback(async () => {
    if (!session) return;
    generationRef.current += 1;
    stopPolling();
    stopAudio();
    try {
      const ended = await speakingConversationService.endSession(session.id);
      if (!mountedRef.current) return;
      setSession(ended);
      setSessionPhase("ended");
    } catch {
      // Ending is best-effort from the UI's perspective -- if the request
      // fails, the learner can simply try again; the session isn't lost.
    }
  }, [session, stopPolling, stopAudio]);

  // Phase 5 — manual retry, used both for the "Try evaluation again" button
  // (evaluationError set) and called automatically (see effect below) right
  // after discovering a session the BACKEND auto-ended on turn/duration
  // limit, which never runs evaluation itself (see conversation_service.py
  // ::_mark_ended()'s own docstring) -- that session has evaluation=null,
  // evaluationError=null until this call happens once.
  const retryEvaluationNow = useCallback(async () => {
    if (!session) return;
    setIsRetryingEvaluation(true);
    setRetryEvaluationError(null);
    try {
      const updated = await speakingConversationService.retryEvaluation(session.id);
      if (!mountedRef.current) return;
      setSession(updated);
    } catch (err) {
      if (!mountedRef.current) return;
      setRetryEvaluationError(
        err instanceof Error ? err.message : "Không thể đánh giá phiên luyện nói. Vui lòng thử lại."
      );
    } finally {
      if (mountedRef.current) setIsRetryingEvaluation(false);
    }
  }, [session]);

  // Covers the case where the session was auto-ended by the backend (turn
  // or duration limit hit while submitting a turn, see submitTurn's catch
  // block below, which refetches the session on a 409) rather than via the
  // explicit "End session" button -- that path never runs evaluation on its
  // own. Runs at most once per session id.
  useEffect(() => {
    if (
      session &&
      session.status === "ended" &&
      session.evaluation === null &&
      session.evaluationError === null &&
      autoRetriedSessionIdRef.current !== session.id
    ) {
      autoRetriedSessionIdRef.current = session.id;
      void retryEvaluationNow();
    }
  }, [session, retryEvaluationNow]);

  const startOver = useCallback(() => {
    generationRef.current += 1;
    stopPolling();
    stopAudio();
    resetRecording();
    setSession(null);
    setSessionPhase("selecting");
    setStartError(null);
    setTurnPhase("idle");
    setTurnError(null);
    setPollTimedOut(false);
    setPollTakingLong(false);
    activeTurnIdRef.current = null;
    lastAutoPlayedTurnIdRef.current = null;
  }, [stopPolling, stopAudio, resetRecording]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      clearRecordingTimer();
      stopPolling();
      stopMediaStream();
      stopAudio();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Prevents submitting a new turn while the current one hasn't finished
  // processing, and prevents starting to record while the session itself
  // isn't active yet.
  const canRecord = sessionPhase === "active" && turnPhase === "idle" && session?.status === "active";
  const canSubmitTurn = canRecord && micPhase === "recorded";

  return {
    topic,
    setTopic,
    level,
    setLevel,
    sessionPhase,
    startError,
    session,
    startSession,

    micPhase,
    recordingSeconds,
    micError,
    startRecording,
    stopRecording,
    resetRecording,
    canRecord,

    turnPhase,
    turnError,
    pollTimedOut,
    pollTakingLong,
    canSubmitTurn,
    submitTurn,
    retryPollNow,

    playingTurnId,
    audioPlaybackError,
    playTurnAudio,
    stopAudio,

    isRetryingEvaluation,
    retryEvaluationError,
    retryEvaluationNow,

    endSession,
    startOver,
  };
}
