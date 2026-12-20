import { apiClient, fetchAuthorizedBlob } from "./api-client";
import type { AdminReviewData, Paged, ReviewDecision, ReviewGroup, ReviewOverview, ReviewStatus, RubricScores, StaffItem, StudentReview, TeacherReviewData } from "@/types/speaking-review";

const post = <T>(path: string, body?: unknown) => apiClient<T>(path, { method: "POST", body: body === undefined ? undefined : JSON.stringify(body) });
type Moved = { status: ReviewStatus };
const TEACHER = "/teacher/speaking-reviews";
const ADMIN = "/admin/speaking-reviews";

export const speakingReviewStudent = {
  review: (id: string) => apiClient<StudentReview>(`/speaking/submissions/${id}/review`),
  audio: (id: string) => fetchAuthorizedBlob(`/speaking/submissions/${id}/audio`),
  retryScoring: (id: string) => post<Moved>(`/speaking/submissions/${id}/retry-scoring`),
};

export const speakingReviewTeacher = {
  queue: () => apiClient<{ items: (StaffItem & { open: boolean })[]; openCount: number }>(TEACHER),
  detail: (id: string) => apiClient<TeacherReviewData>(`${TEACHER}/${id}`),
  audio: (id: string) => fetchAuthorizedBlob(`${TEACHER}/${id}/audio`),
  start: (id: string) => post<Moved>(`${TEACHER}/${id}/start`),
  assess: (id: string, body: RubricScores & { labels: string[]; explanation: string; feedback: string }) => post<Moved>(`${TEACHER}/${id}/assessment`, body),
};

export const speakingReviewAdmin = {
  overview: () => apiClient<ReviewOverview>(`${ADMIN}/overview`),
  list: (group: ReviewGroup | null, page = 1, pageSize = 20) => apiClient<Paged<StaffItem>>(`${ADMIN}?page=${page}&pageSize=${pageSize}${group ? `&group=${group}` : ""}`),
  detail: (id: string) => apiClient<AdminReviewData>(`${ADMIN}/${id}`),
  audio: (id: string) => fetchAuthorizedBlob(`${ADMIN}/${id}/audio`),
  start: (id: string) => post<Moved>(`${ADMIN}/${id}/start`),
  decide: (id: string, decision: ReviewDecision, explanation: string) => post<Moved>(`${ADMIN}/${id}/decision`, { decision, explanation: explanation.trim() || null }),
  recover: (id: string) => post<Moved>(`${ADMIN}/${id}/recover`),
};
