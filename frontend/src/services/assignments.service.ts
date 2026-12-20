import { apiClient } from "@/services/api-client";
import {
  Assignment,
  CreateAssignmentPayload,
  Submission,
  GradingResult,
  TeacherSubmissionListItem,
} from "@/types/assignment";

export const assignmentsService = {
  async getAssignments(params?: { lessonId?: string; courseId?: string }): Promise<Assignment[]> {
    const query = new URLSearchParams();
    if (params?.lessonId) query.set("lesson_id", params.lessonId);
    if (params?.courseId) query.set("course_id", params.courseId);
    const qs = query.toString();
    return apiClient<Assignment[]>(`/assignments${qs ? `?${qs}` : ""}`);
  },

  async createAssignment(payload: CreateAssignmentPayload): Promise<Assignment> {
    return apiClient<Assignment>("/assignments", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  async getAssignmentById(assignmentId: string): Promise<Assignment> {
    return apiClient<Assignment>(`/assignments/${assignmentId}`);
  },

  async submitWriting(assignmentId: string, content: string): Promise<Submission> {
    return apiClient<Submission>(`/assignments/${assignmentId}/submit`, {
      method: "POST",
      body: JSON.stringify({ contentText: content }),
    });
  },

  async submitQuiz(assignmentId: string, answers: Record<string, string>): Promise<Submission> {
    return apiClient<Submission>(`/assignments/${assignmentId}/submit`, {
      method: "POST",
      body: JSON.stringify({ answers }),
    });
  },

  async getSubmissionResult(submissionId: string): Promise<Submission> {
    return apiClient<Submission>(`/submissions/${submissionId}/result`);
  },

  async listSubmissions(assignmentId: string): Promise<TeacherSubmissionListItem[]> {
    return apiClient<TeacherSubmissionListItem[]>(`/assignments/${assignmentId}/submissions`);
  },

  async overrideScore(
    submissionId: string,
    payload: { teacherOverrideScore: number; teacherComment?: string }
  ): Promise<GradingResult> {
    return apiClient<GradingResult>(`/submissions/${submissionId}/override`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    });
  },
};
