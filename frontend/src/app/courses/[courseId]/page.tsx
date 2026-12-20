"use client";

import React, { useState, useEffect, useCallback } from "react";
import { UserAvatar } from "@/components/ui/user-avatar";
import { useAsyncLoad } from "@/hooks/useAsyncLoad";
import Link from "next/link";
import { useParams } from "next/navigation";
import { coursesService } from "@/services/courses.service";
import { useAuthStore } from "@/stores/useAuthStore";
import { Course } from "@/types/course";
import { LessonSummary } from "@/types/lesson";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import {
  Clock,
  Star,
  CheckCircle2,
  PlayCircle,
  FileText,
  Lock,
} from "lucide-react";
import { Footer } from "@/components/layout/Footer";

const FALLBACK_THUMBNAIL =
  "https://images.unsplash.com/photo-1503676260728-1c00da094a0b?w=1200&auto=format&fit=crop&q=60";

type LessonAccessState = "checking" | "granted" | "locked";

export default function CourseDetailPage() {
  const params = useParams();
  const courseId = params?.courseId as string;
  const { user } = useAuthStore();

  const fetchCourse = useCallback(() => coursesService.getCourseById(courseId), [courseId]);
  const {
    data: loadedCourse,
    error: loadCourseError,
    loading: isLoadingCourse,
  } = useAsyncLoad<Course | null>(fetchCourse, "Không thể tải khóa học.", !!courseId);
  const course: Course | null = loadedCourse ?? null;
  const courseError: string | null =
    loadCourseError ?? (!isLoadingCourse && courseId && !course ? "Không tìm thấy khóa học." : null);

  const [lessons, setLessons] = useState<LessonSummary[]>([]);
  const [lessonAccess, setLessonAccess] = useState<LessonAccessState>("checking");

  const [isEnrolling, setIsEnrolling] = useState(false);
  const [enrollError, setEnrollError] = useState<string | null>(null);

  // Bumped after enrolling to re-check lesson access.
  const [lessonsNonce, setLessonsNonce] = useState(0);
  const loadLessons = useCallback(async () => {
    setLessonAccess("checking");
    setLessonsNonce((n) => n + 1);
  }, []);

  useEffect(() => {
    if (!courseId) return;
    let cancelled = false;
    coursesService
      .getCourseLessons(courseId)
      .then((result) => {
        if (cancelled) return;
        setLessons(result);
        setLessonAccess("granted");
      })
      .catch(() => {
        // 403 (not enrolled) and any other failure both lock the lessons.
        if (!cancelled) setLessonAccess("locked");
      });
    return () => {
      cancelled = true;
    };
  }, [courseId, lessonsNonce]);

  const handleEnroll = async () => {
    setEnrollError(null);
    setIsEnrolling(true);
    try {
      await coursesService.enrollCourse(courseId);
      await loadLessons();
    } catch (err) {
      setEnrollError(err instanceof Error ? err.message : "Đăng ký khóa học thất bại.");
    } finally {
      setIsEnrolling(false);
    }
  };

  if (isLoadingCourse) {
    return (
      <div className="flex flex-col min-h-screen">
        <div className="flex-1 flex items-center justify-center bg-slate-50 py-24">
          <p className="text-sm text-slate-500">Đang tải khóa học...</p>
        </div>
        <Footer />
      </div>
    );
  }

  if (courseError || !course) {
    return (
      <div className="flex flex-col min-h-screen">
        <div className="flex-1 flex items-center justify-center bg-slate-50 py-24">
          <p className="text-sm text-red-600">{courseError || "Không tìm thấy khóa học."}</p>
        </div>
        <Footer />
      </div>
    );
  }

  const isTeacherOrAdmin = user?.role === "teacher" || user?.role === "admin";

  return (
    <div className="flex flex-col min-h-screen">
      {/* Course Hero Header */}
      <section className="bg-slate-900 text-white py-12 sm:py-16">
        <div className="mx-auto max-w-7xl px-4 sm:px-6 lg:px-8">
          <div className="grid grid-cols-1 lg:grid-cols-3 gap-8 items-center">
            {/* Left 2 Cols: Details */}
            <div className="lg:col-span-2 space-y-4">
              <div className="flex items-center gap-2">
                <Badge variant="default" className="bg-indigo-500">
                  {course.level === "beginner" ? "Cơ bản" : course.level === "intermediate" ? "Trung cấp" : "Nâng cao"}
                </Badge>
              </div>

              <h1 className="text-2xl sm:text-4xl font-extrabold tracking-tight leading-tight">
                {course.title}
              </h1>

              <p className="text-sm sm:text-base text-slate-300 leading-relaxed max-w-2xl">
                {course.description}
              </p>

              <div className="flex flex-wrap items-center gap-6 pt-2 text-xs sm:text-sm text-slate-300">
                <div className="flex items-center gap-1.5 text-amber-400 font-bold">
                  <Star className="h-4 w-4 fill-amber-400" />
                  <span>{course.rating}</span>
                  <span className="text-slate-400 font-normal">({course.enrolledStudentsCount} học viên)</span>
                </div>
                <div>Giảng viên: <span className="font-semibold text-white">{course.teacherName}</span></div>
                <div>Thời lượng: <span className="font-semibold text-white">{course.durationHours} giờ</span></div>
              </div>
            </div>

            {/* Right 1 Col: Floating Enrollment Card */}
            <div className="rounded-2xl border border-slate-800 bg-slate-800/90 p-6 shadow-xl space-y-5">
              <div className="aspect-video w-full rounded-xl overflow-hidden bg-slate-700 relative">
                <img
                  src={course.thumbnail || FALLBACK_THUMBNAIL}
                  alt={course.title}
                  className="h-full w-full object-cover"
                />
                <div className="absolute inset-0 bg-black/40 flex items-center justify-center">
                  <PlayCircle className="h-12 w-12 text-white/90" />
                </div>
              </div>

              <div className="space-y-3">
                {isTeacherOrAdmin || lessonAccess === "granted" ? (
                  <>
                    {lessons.length > 0 ? (
                      <Link href={`/courses/${course.id}/learn/${lessons[0].id}`} className="block">
                        <Button size="lg" className="w-full bg-indigo-600 hover:bg-indigo-700 text-white font-semibold shadow-md">
                          <PlayCircle className="h-5 w-5 mr-2" />
                          Vào học ngay
                        </Button>
                      </Link>
                    ) : (
                      <Button size="lg" disabled className="w-full">
                        Chưa có bài học nào
                      </Button>
                    )}
                    <p className="text-xs text-center text-slate-400">
                      Truy cập trọn đời • Hỗ trợ trợ giảng AI 24/7
                    </p>
                  </>
                ) : lessonAccess === "checking" ? (
                  <Button size="lg" disabled className="w-full">
                    Đang kiểm tra...
                  </Button>
                ) : (
                  <>
                    <Button
                      size="lg"
                      onClick={handleEnroll}
                      disabled={isEnrolling}
                      className="w-full bg-indigo-600 hover:bg-indigo-700 text-white font-semibold shadow-md"
                    >
                      {isEnrolling ? "Đang đăng ký..." : "Đăng ký khóa học"}
                    </Button>
                    {enrollError && (
                      <p className="text-xs text-center text-red-400">{enrollError}</p>
                    )}
                    <p className="text-xs text-center text-slate-400">
                      Bạn cần đăng ký để xem nội dung bài học
                    </p>
                  </>
                )}
              </div>
            </div>
          </div>
        </div>
      </section>

      {/* Curriculum Syllabus Section */}
      <section className="flex-1 bg-slate-50 py-12">
        <div className="mx-auto max-w-7xl px-4 sm:px-6 lg:px-8">
          <div className="grid grid-cols-1 lg:grid-cols-3 gap-8">
            <div className="lg:col-span-2 space-y-6">
              {/* Syllabus Breakdown */}
              <div className="rounded-xl border border-slate-200 bg-white p-6 shadow-xs">
                <div className="flex items-center justify-between mb-4">
                  <h2 className="text-xl font-bold text-slate-900">
                    Nội dung chương trình học
                  </h2>
                  <span className="text-xs text-slate-500 font-medium">
                    {course.totalLessons} bài học • {course.durationHours} giờ
                  </span>
                </div>

                {lessonAccess === "checking" && (
                  <p className="p-4 text-xs text-slate-500">Đang tải danh sách bài học...</p>
                )}

                {lessonAccess === "locked" && !isTeacherOrAdmin && (
                  <div className="flex items-center gap-3 rounded-lg border border-dashed border-slate-300 p-4 text-xs text-slate-500">
                    <Lock className="h-4 w-4 shrink-0" />
                    <span>Đăng ký khóa học để xem danh sách bài học.</span>
                  </div>
                )}

                {lessonAccess === "granted" && lessons.length === 0 && (
                  <p className="p-4 text-xs text-slate-500">Khóa học này chưa có bài học nào.</p>
                )}

                {lessonAccess === "granted" && lessons.length > 0 && (
                  <div className="divide-y divide-slate-100 rounded-lg border border-slate-200 overflow-hidden">
                    {lessons
                      .slice()
                      .sort((a, b) => a.orderIndex - b.orderIndex)
                      .map((lesson) => (
                        <div
                          key={lesson.id}
                          className="flex items-center justify-between p-3.5 hover:bg-slate-50 text-xs"
                        >
                          <div className="flex items-center gap-3">
                            {lesson.status === "completed" ? (
                              <CheckCircle2 className="h-4 w-4 text-emerald-500" />
                            ) : (
                              <FileText className="h-4 w-4 text-slate-400" />
                            )}
                            <div>
                              <span className="font-medium text-slate-800">{lesson.title}</span>
                              {lesson.description && (
                                <p className="text-xs text-slate-500 mt-0.5">{lesson.description}</p>
                              )}
                            </div>
                          </div>
                          <div className="flex items-center gap-3 shrink-0">
                            {lesson.durationMinutes > 0 && (
                              <span className="text-slate-400 flex items-center gap-1">
                                <Clock className="h-3 w-3" /> {lesson.durationMinutes} phút
                              </span>
                            )}
                            <Link href={`/courses/${course.id}/learn/${lesson.id}`}>
                              <Button size="sm" className="text-xs bg-indigo-600 hover:bg-indigo-700 text-white">
                                Xem bài học
                              </Button>
                            </Link>
                          </div>
                        </div>
                      ))}
                  </div>
                )}
              </div>
            </div>

            {/* Instructor Info */}
            <div className="space-y-6">
              <div className="rounded-xl border border-slate-200 bg-white p-6 shadow-xs">
                <h3 className="text-lg font-bold text-slate-900 mb-3">Về giảng viên</h3>
                <div className="flex items-center gap-3">
                  <UserAvatar name={course.teacherName} role="teacher" size="lg" />
                  <div>
                    <h4 className="font-bold text-slate-900 text-lg">{course.teacherName}</h4>
                    <p className="text-xs text-slate-500">Giảng viên TLearn</p>
                  </div>
                </div>
              </div>
            </div>
          </div>
        </div>
      </section>

      <Footer />
    </div>
  );
}
