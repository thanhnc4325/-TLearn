import { Course, Enrollment } from "@/types/course";

export const mockCourses: Course[] = [
  {
    id: "course-agile-tech",
    title: "English for Tech Professionals: Daily Standups & Agile Collaboration",
    description:
      "Khóa học chuyên sâu trang bị tiếng Anh thực tế trong môi trường phát triển phần mềm Agile/Scrum. Luyện cách báo cáo Daily Standup, thảo luận blocker, viết ticket Jira và tham gia Sprint Retrospective.",
    level: "intermediate",
    teacherId: "usr-teacher-01",
    teacherName: "Dr. Sarah Jenkins",
    thumbnail: "https://images.unsplash.com/photo-1531403009284-440f080d1e12?w=800&auto=format&fit=crop&q=80",
    totalLessons: 12,
    durationHours: 18,
    enrolledStudentsCount: 1420,
    rating: 4.9,
    createdAt: "2026-01-10T00:00:00Z",
  },
  {
    id: "course-ielts-writing",
    title: "Mastering IELTS Writing Task 2 & Academic Collocations",
    description:
      "Rèn luyện kỹ năng phân tích đề bài, lập dàn ý logic, mở rộng vốn từ vựng học thuật C1-C2 và tối ưu ngữ pháp phức tạp để bứt phá band 7.5+ trong phần thi Viết IELTS.",
    level: "advanced",
    teacherId: "usr-teacher-01",
    teacherName: "Dr. Sarah Jenkins",
    thumbnail: "https://images.unsplash.com/photo-1456513080510-7bf3a84b82f8?w=800&auto=format&fit=crop&q=80",
    totalLessons: 16,
    durationHours: 24,
    enrolledStudentsCount: 890,
    rating: 4.8,
    createdAt: "2026-02-01T00:00:00Z",
  },
  {
    id: "course-foundations",
    title: "Foundational English Grammar & Speaking for Career Starters",
    description:
      "Khóa học nền tảng giúp chuẩn hóa phát âm, xóa tan nỗi sợ nói tiếng Anh, làm chủ các cấu trúc ngữ pháp cơ bản hay gặp trong giao tiếp văn phòng và phỏng vấn xin việc.",
    level: "beginner",
    teacherId: "usr-teacher-01",
    teacherName: "Dr. Sarah Jenkins",
    thumbnail: "https://images.unsplash.com/photo-1522202176988-66273c2fd55f?w=800&auto=format&fit=crop&q=80",
    totalLessons: 10,
    durationHours: 15,
    enrolledStudentsCount: 2310,
    rating: 4.95,
    createdAt: "2025-12-01T00:00:00Z",
  },
];

export const mockEnrollments: Enrollment[] = [
  {
    id: "enr-01",
    userId: "usr-student-01",
    courseId: "course-agile-tech",
    enrolledAt: "2026-02-15T09:00:00Z",
    progressPercent: 50,
    completedLessonsCount: 6,
    lastAccessedLessonId: "lesson-agile-06",
  },
  {
    id: "enr-02",
    userId: "usr-student-01",
    courseId: "course-foundations",
    enrolledAt: "2026-01-20T10:30:00Z",
    progressPercent: 100,
    completedLessonsCount: 10,
    lastAccessedLessonId: "lesson-found-10",
  },
];

