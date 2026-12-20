/**
 * Speaking Service — real backend integration (LOCAL-AI-12B).
 *
 * Unlike assignments.service.ts's submitSpeaking (a dead-code mock never
 * called from any UI, see LOCAL-AI-11C-12A), every function here calls the
 * real FastAPI routes:
 *   POST /speaking/submissions
 *   GET  /speaking/submissions/{submission_id}
 */

import { apiClient } from "./api-client";
import type {
  PronunciationResult,
  SpeakingSubmission,
  SpeakingSubmissionHistoryPage,
  SpeakingSubmissionStatusOnly,
} from "@/types/speaking";

export interface CreateSpeakingSubmissionOptions {
  lessonId?: string;
  // Additive, optional — omitting both keeps the exact pre-existing
  // free-topic request shape (LOCAL-SPEAKUP-INTEGRATION Phase F2).
  sentenceId?: string;
  questionId?: string;
  // Additive: the ONLY model-related input (validated by the server; omitted = legacy behaviour).
  modelOptionId?: string;
}

export const speakingService = {
  async createSubmission(
    topic: string,
    audioBlob: Blob,
    filename: string,
    options: CreateSpeakingSubmissionOptions = {}
  ): Promise<SpeakingSubmissionStatusOnly> {
    const formData = new FormData();
    formData.append("topic", topic);
    if (options.lessonId) {
      formData.append("lesson_id", options.lessonId);
    }
    if (options.sentenceId) {
      formData.append("sentence_id", options.sentenceId);
    }
    if (options.questionId) {
      formData.append("question_id", options.questionId);
    }
    if (options.modelOptionId) {
      formData.append("model_option_id", options.modelOptionId);
    }
    formData.append("audio_file", audioBlob, filename);

    return apiClient<SpeakingSubmissionStatusOnly>("/speaking/submissions", {
      method: "POST",
      body: formData,
    });
  },

  async getSubmission(submissionId: string): Promise<SpeakingSubmission> {
    return apiClient<SpeakingSubmission>(`/speaking/submissions/${submissionId}`);
  },

  async getHistory(page = 1, pageSize = 20): Promise<SpeakingSubmissionHistoryPage> {
    return apiClient<SpeakingSubmissionHistoryPage>(
      `/speaking/submissions/history?page=${page}&page_size=${pageSize}`
    );
  },

  // EXPERIMENTAL (LOCAL-PRONUNCIATION-PROTOTYPE) — never throws for the
  // common "nothing to show yet" cases (feature disabled, not computed,
  // no reference text); the backend returns 200 with a `status` field for
  // those, so callers branch on `result.status`, not on a caught error.
  async getPronunciation(submissionId: string): Promise<PronunciationResult> {
    return apiClient<PronunciationResult>(`/speaking/submissions/${submissionId}/pronunciation`);
  },
};
