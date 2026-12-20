/**
 * AI Speaking Partner conversation service — real backend integration
 * (SPEAKING_AI_IMPLEMENTATION_PLAN.md Phase 1-3). Deliberately a NEW,
 * separate file from speaking.service.ts (the existing single-shot
 * `/speaking/submissions*` flow, untouched by this feature):
 *   POST /speaking/sessions
 *   GET  /speaking/sessions/{id}
 *   POST /speaking/sessions/{id}/turns
 *   GET  /speaking/sessions/{id}/turns/{turnId}
 *   GET  /speaking/sessions/{id}/turns/{turnId}/audio
 *   POST /speaking/sessions/{id}/end
 *   POST /speaking/sessions/{id}/evaluate
 *   GET  /speaking/sessions/history
 */

import { apiClient, fetchAuthorizedBlob } from "./api-client";
import type { CourseLevel } from "@/types/course";
import type {
  CreateSpeakingTurnResponse,
  SpeakingSession,
  SpeakingSessionHistoryPage,
} from "@/types/speaking-session";

export const speakingConversationService = {
  async createSession(topic: string, level: CourseLevel): Promise<SpeakingSession> {
    return apiClient<SpeakingSession>("/speaking/sessions", {
      method: "POST",
      body: JSON.stringify({ topic, level }),
    });
  },

  async getHistory(page = 1, pageSize = 20): Promise<SpeakingSessionHistoryPage> {
    return apiClient<SpeakingSessionHistoryPage>(
      `/speaking/sessions/history?page=${page}&page_size=${pageSize}`
    );
  },

  async getSession(sessionId: string): Promise<SpeakingSession> {
    return apiClient<SpeakingSession>(`/speaking/sessions/${sessionId}`);
  },

  async createTurn(
    sessionId: string,
    audioBlob: Blob,
    filename: string
  ): Promise<CreateSpeakingTurnResponse> {
    const formData = new FormData();
    formData.append("audio_file", audioBlob, filename);
    return apiClient<CreateSpeakingTurnResponse>(`/speaking/sessions/${sessionId}/turns`, {
      method: "POST",
      body: formData,
    });
  },

  // Returns the full session (not just the one turn) so the caller always
  // has the up-to-date turn list in one response — mirrors how
  // useSpeakingConversation.ts actually needs to refresh its state.
  async getSessionAfterPoll(sessionId: string): Promise<SpeakingSession> {
    return apiClient<SpeakingSession>(`/speaking/sessions/${sessionId}`);
  },

  async getTurnAudioBlob(sessionId: string, turnId: string): Promise<Blob> {
    return fetchAuthorizedBlob(`/speaking/sessions/${sessionId}/turns/${turnId}/audio`);
  },

  async endSession(sessionId: string, reason: string = "learner_ended"): Promise<SpeakingSession> {
    return apiClient<SpeakingSession>(`/speaking/sessions/${sessionId}/end`, {
      method: "POST",
      body: JSON.stringify({ reason }),
    });
  },

  // Phase 5 — (re-)runs evaluation for an already-ended session: covers
  // both a session auto-ended by the turn/duration limit (never evaluated
  // automatically, see backend conversation_service.py::_mark_ended()) and
  // retrying after a genuine evaluation failure (evaluationError set).
  async retryEvaluation(sessionId: string): Promise<SpeakingSession> {
    return apiClient<SpeakingSession>(`/speaking/sessions/${sessionId}/evaluate`, {
      method: "POST",
    });
  },
};
