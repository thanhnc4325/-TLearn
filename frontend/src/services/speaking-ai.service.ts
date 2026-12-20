/**
 * Model-selectable AI scoring (Student + Teacher). Every endpoint is flag-gated on the server and answers
 * 404 `feature_disabled` while its flag is off; callers treat that as "feature not available", not as an error.
 * The client only ever sends an option id - eligibility is decided and re-checked by the server.
 */
import { API_BASE_URL, ApiError, apiClient } from "./api-client";
import type { EvaluationModel, ModelOptionsPayload, RescoreResult, ShareRecord, ShareTeacher, SharedWithMe, StudentRescoreView } from "@/types/speaking-ai";
import type { SpeakingSubmissionStatusOnly } from "@/types/speaking";

export function isFeatureDisabled(err: unknown): boolean {
  return err instanceof ApiError && err.status === 404 && err.code === "feature_disabled";
}

export const speakingAiService = {
  /** Resolves to null when the feature is off (never throws for that case). Only options the caller may choose are returned; `recommendedAvailable` says whether the deployed model can be used now. */
  async listModels(): Promise<ModelOptionsPayload | null> {
    try {
      return await apiClient<ModelOptionsPayload>("/speaking/ai/models");
    } catch (err) {
      if (isFeatureDisabled(err)) return null;
      throw err;
    }
  },

  /** The model that really scored a submission (M-G4); null for a legacy-scored submission or when the feature is off. */
  async evaluationModel(submissionId: string): Promise<EvaluationModel | null> {
    try {
      return await apiClient<EvaluationModel | null>(`/speaking/submissions/${submissionId}/evaluation-model`);
    } catch (err) {
      if (isFeatureDisabled(err) || (err instanceof ApiError && err.status === 404)) return null;
      throw err;
    }
  },

  async createTeacherSelfSubmission(
    topic: string,
    audio: Blob,
    filename: string,
    modelOptionId: string | null
  ): Promise<SpeakingSubmissionStatusOnly> {
    const fd = new FormData();
    fd.append("topic", topic);
    if (modelOptionId) fd.append("model_option_id", modelOptionId);
    fd.append("audio_file", audio, filename);
    return apiClient<SpeakingSubmissionStatusOnly>("/teacher/speaking/self-submissions", {
      method: "POST",
      body: fd,
    });
  },

  async rescore(submissionId: string, modelOptionId: string | null, idempotencyKey: string): Promise<RescoreResult> {
    return apiClient<RescoreResult>(`/teacher/speaking/submissions/${submissionId}/rescores`, {
      method: "POST",
      headers: { "Idempotency-Key": idempotencyKey },
      body: JSON.stringify({ modelOptionId }),
    });
  },
  listRescores: (submissionId: string) =>
    apiClient<Array<Record<string, unknown>>>(`/teacher/speaking/submissions/${submissionId}/rescores`),
  sharedWithMe: () => apiClient<SharedWithMe[]>("/teacher/speaking/shared-with-me"),

  myTeacherRescores: (submissionId: string) =>
    apiClient<StudentRescoreView[]>(`/speaking/submissions/${submissionId}/teacher-rescores`),

  shareTeachers: () => apiClient<ShareTeacher[]>("/speaking/share-teachers"),
  myShares: () => apiClient<ShareRecord[]>("/speaking/shares"),
  share: (submissionId: string, teacherId: string, days: number) =>
    apiClient<{ shareId: string; expiresAt: string }>(`/speaking/submissions/${submissionId}/shares`, {
      method: "POST",
      body: JSON.stringify({ teacherId, days }),
    }),
  async revokeShare(shareId: string): Promise<void> {
    const token = typeof window !== "undefined" ? localStorage.getItem("tlearn_token") : null;
    const res = await fetch(`${API_BASE_URL}/speaking/shares/${shareId}`, {
      method: "DELETE",
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    if (!res.ok) throw new ApiError("Không thể thu hồi chia sẻ.", res.status);
  },
};
