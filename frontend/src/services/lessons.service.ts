/**
 * Lessons Service.
 *
 * Connected to the real FastAPI backend:
 * - GET  /lessons/{lesson_id}
 * - GET  /lessons/{lesson_id}/slides/{page_number}  — real rendered slide
 *   page image (PNG), authorized the same way as the lesson itself
 *   (owning student / enrolled student / teacher-of-course / admin).
 * - POST /lessons/{lesson_id}/feedback
 *
 * Mock fixtures (`@/mocks/lessons.mock`) are kept in the repo for tests but
 * are no longer used by this production flow.
 */

import { apiClient, fetchAuthorizedBlob } from "./api-client";
import { Lesson, LessonSummary, StudentNote, TeacherNote } from "@/types/lesson";

export interface LessonCreatePayload {
  title: string;
  description?: string;
  durationMinutes?: number;
  orderIndex?: number;
}

export interface LessonUpdatePayload {
  title?: string;
  description?: string;
  durationMinutes?: number;
  orderIndex?: number;
}

export interface SlideDeckStatus {
  slideDeckId: string;
  status: "processing" | "ready" | "failed";
  processingError?: string | null;
  totalPages: number;
}

export const lessonsService = {
  async getLessonById(lessonId: string): Promise<Lesson> {
    return apiClient<Lesson>(`/lessons/${lessonId}`);
  },

  async createLesson(courseId: string, payload: LessonCreatePayload): Promise<LessonSummary> {
    return apiClient<LessonSummary>(`/courses/${courseId}/lessons`, {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  async updateLesson(lessonId: string, payload: LessonUpdatePayload): Promise<LessonSummary> {
    return apiClient<LessonSummary>(`/lessons/${lessonId}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    });
  },

  async uploadSlides(lessonId: string, file: File): Promise<SlideDeckStatus> {
    const formData = new FormData();
    formData.append("file", file);
    return apiClient<SlideDeckStatus>(`/lessons/${lessonId}/slides/upload`, {
      method: "POST",
      body: formData,
    });
  },

  async getSlideUploadStatus(lessonId: string): Promise<SlideDeckStatus> {
    return apiClient<SlideDeckStatus>(`/lessons/${lessonId}/slides/status`);
  },

  async getSlideImageBlob(lessonId: string, pageNumber: number): Promise<Blob> {
    return fetchAuthorizedBlob(`/lessons/${lessonId}/slides/${pageNumber}`);
  },

  async updateSlideFeedback(
    lessonId: string,
    pageNumber: number,
    feedback: "like" | "dislike" | "report"
  ): Promise<{ success: boolean }> {
    return apiClient<{ success: boolean }>(`/lessons/${lessonId}/feedback`, {
      method: "POST",
      body: JSON.stringify({ pageNumber, feedback }),
    });
  },

  /** Student marks the lesson completed (POST /lessons/{id}/complete); the server recomputes course progress. */
  async completeLesson(lessonId: string): Promise<{ lessonId: string; status: "not_started" | "in_progress" | "completed"; completedAt: string | null }> {
    return apiClient(`/lessons/${lessonId}/complete`, { method: "POST" });
  },

  async upsertTeacherNote(lessonId: string, pageNumber: number, content: string): Promise<TeacherNote> {
    return apiClient<TeacherNote>(`/lessons/${lessonId}/slides/${pageNumber}/teacher-note`, {
      method: "PUT",
      body: JSON.stringify({ content }),
    });
  },

  async upsertStudentNote(lessonId: string, pageNumber: number, content: string): Promise<StudentNote> {
    return apiClient<StudentNote>(`/lessons/${lessonId}/slides/${pageNumber}/student-note`, {
      method: "PUT",
      body: JSON.stringify({ content }),
    });
  },
};

