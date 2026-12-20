export type CourseLevel = "beginner" | "intermediate" | "advanced";

export interface Course {
  id: string;
  title: string;
  description: string;
  level: CourseLevel;
  teacherId: string;
  teacherName: string;
  thumbnail: string | null;
  totalLessons: number;
  durationHours: number;
  enrolledStudentsCount: number;
  rating: number;
  createdAt: string;
}

export interface RosterStudent {
  userId: string;
  fullName: string;
  email: string | null; // null = archived login identity
  enrolledAt: string;
  progressPercent: number;
  completedLessonsCount: number;
}

export interface Enrollment {
  id: string;
  userId: string;
  courseId: string;
  enrolledAt: string;
  progressPercent: number;
  completedLessonsCount: number;
  lastAccessedLessonId?: string;
}

