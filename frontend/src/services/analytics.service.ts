import { apiClient } from "@/services/api-client";
import { CourseAnalytics, StudentAnalytics } from "@/types/analytics";

export const analyticsService = {
  async getStudentAnalytics(): Promise<StudentAnalytics> {
    return apiClient<StudentAnalytics>("/analytics/me");
  },

  async getCourseAnalytics(courseId: string): Promise<CourseAnalytics> {
    return apiClient<CourseAnalytics>(`/analytics/courses/${courseId}`);
  },

  /** Round 16: questions asked to the AI tutor in a course (no student identity), optionally only disliked/reported answers. */
  async getCourseAiQuestions(courseId: string, p: { onlyFlagged?: boolean; limit?: number; offset?: number } = {}): Promise<CourseAiQuestionPage> {
    const q = new URLSearchParams({ only_flagged: String(!!p.onlyFlagged), limit: String(p.limit ?? 20), offset: String(p.offset ?? 0) });
    return apiClient<CourseAiQuestionPage>(`/analytics/courses/${courseId}/ai-questions?${q.toString()}`);
  },
};

export interface CourseAiQuestion {
  messageId: string;
  question: string;
  askedAt: string | null;
  lessonId: string;
  lessonTitle: string;
  answerExcerpt: string | null;
  citedPages: unknown[];
  rating: "like" | "dislike" | null;
  reported: boolean;
}
export interface CourseAiQuestionPage {
  courseId: string;
  total: number;
  onlyFlagged: boolean;
  items: CourseAiQuestion[];
}
