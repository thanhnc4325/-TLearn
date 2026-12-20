/**
 * Courses Service.
 *
 * Connected to the real FastAPI backend:
 * - GET  /courses
 * - GET  /courses/{course_id}
 * - GET  /courses/{course_id}/lessons
 * - POST /courses/{course_id}/enroll
 * - GET  /enrollments/me
 *
 * Mock fixtures (`@/mocks/courses.mock`) are kept in the repo for tests but
 * are no longer used by this production flow.
 */

import { apiClient } from "./api-client";
import { Course, CourseLevel, Enrollment, RosterStudent } from "@/types/course";
import { LessonSummary } from "@/types/lesson";

export interface CourseCreatePayload {
  title: string;
  description?: string;
  level: CourseLevel;
  thumbnail?: string | null;
  durationHours?: number;
}

export interface CourseUpdatePayload {
  title?: string;
  description?: string;
  level?: CourseLevel;
  thumbnail?: string | null;
  durationHours?: number;
}

export const coursesService = {
  async getCourses(): Promise<Course[]> {
    return apiClient<Course[]>("/courses");
  },

  async createCourse(payload: CourseCreatePayload): Promise<Course> {
    return apiClient<Course>("/courses", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  async updateCourse(courseId: string, payload: CourseUpdatePayload): Promise<Course> {
    return apiClient<Course>(`/courses/${courseId}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    });
  },

  async getCourseRoster(courseId: string): Promise<RosterStudent[]> {
    return apiClient<RosterStudent[]>(`/courses/${courseId}/students`);
  },

  async getCourseById(courseId: string): Promise<Course | null> {
    try {
      return await apiClient<Course>(`/courses/${courseId}`);
    } catch {
      return null;
    }
  },

  async getCourseLessons(courseId: string): Promise<LessonSummary[]> {
    return apiClient<LessonSummary[]>(`/courses/${courseId}/lessons`);
  },

  async getStudentEnrollments(): Promise<Enrollment[]> {
    return apiClient<Enrollment[]>("/enrollments/me");
  },

  async enrollCourse(courseId: string): Promise<Enrollment> {
    return apiClient<Enrollment>(`/courses/${courseId}/enroll`, { method: "POST" });
  },
};

