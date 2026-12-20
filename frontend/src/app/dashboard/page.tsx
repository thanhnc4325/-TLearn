"use client";

import React, { useState, useEffect } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useAuthStore } from "@/stores/useAuthStore";
import { coursesService } from "@/services/courses.service";
import { analyticsService } from "@/services/analytics.service";
import { Course, Enrollment } from "@/types/course";
import { StudentAnalytics } from "@/types/analytics";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Progress } from "@/components/ui/progress";
import {
  PlayCircle,
  BookOpen,
  Clock,
  Award,
  Sparkles,
  BarChart2,
} from "lucide-react";
import { Footer } from "@/components/layout/Footer";

interface EnrolledCourseRow {
  enrollment: Enrollment;
  course: Course | null;
}

export default function DashboardPage() {
  const router = useRouter();
  const { user, hydrate } = useAuthStore();
  // LOCAL-TEACHER-LEARNING-MODE-P1: getStudentEnrollments() hits
  // GET /enrollments/me, which is require_role(STUDENT) on the backend
  // (api/v1/courses.py) -- a Teacher or Admin landing on this page would
  // otherwise get a 403 just from this page mounting, confirmed by
  // reading that route directly. Gated on the POSITIVE check
  // `role === "student"` (not `role !== "teacher"`), so the existing
  // behavior is the default/fallback for every other case.
  const isNonStudentRole = user?.role === "teacher" || user?.role === "admin";

  // This page calls hydrate() itself (Navbar also calls it, for its own
  // nav-label purposes -- the two are independent) rather than trusting
  // `user` to already be populated: on a hard reload, this page's effect
  // and Navbar's effect both fire around the same time, and `user` can
  // still be null here when this effect first runs. Without waiting for
  // hydrate() to actually settle, a real Teacher could briefly be
  // mis-read as "role unknown" and the Student-only call below would
  // still fire once before the role resolves -- exactly the 403 this
  // change exists to prevent. `isRoleReady` gates the data-fetch effect
  // below until that's settled, every time, not just "most of the time."
  const [isRoleReady, setIsRoleReady] = useState(false);
  const [rows, setRows] = useState<EnrolledCourseRow[]>([]);
  const [analytics, setAnalytics] = useState<StudentAnalytics | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    hydrate().finally(() => {
      if (!cancelled) setIsRoleReady(true);
    });
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (!isRoleReady) return;
    // ACCOUNT_ACTIVATION_IMPLEMENTATION_REPORT.md -- a pending Student would
    // otherwise hit this page's GET /enrollments/me, which now 403s for a
    // pending account; redirect before ever making that call, rather than
    // showing a raw error.
    if (user?.accountStatus === "pending_activation") {
      router.replace("/pending-activation");
      return;
    }
    if (isNonStudentRole) return;
    let cancelled = false;
    Promise.all([
      coursesService.getStudentEnrollments(),
      coursesService.getCourses(),
      analyticsService.getStudentAnalytics(),
    ])
      .then(([enrollments, courses, analyticsResult]) => {
        if (cancelled) return;
        setError(null);
        const courseById = new Map(courses.map((c) => [c.id, c]));
        setRows(enrollments.map((e) => ({ enrollment: e, course: courseById.get(e.courseId) || null })));
        setAnalytics(analyticsResult);
      })
      .catch((err) => {
        if (!cancelled) setError(err instanceof Error ? err.message : "Không thể tải khóa học của bạn.");
      })
      .finally(() => {
        if (!cancelled) setIsLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [isRoleReady, isNonStudentRole, user, router]);

  // LOCAL-TEACHER-LEARNING-MODE-P1: this page stays the Student dashboard
  // -- no new Teaching Mode dashboard is built here (explicitly out of
  // scope for this stage). A Teacher/Admin who still lands on this route
  // (bookmark, direct URL, back-button) gets a minimal redirect-style
  // message instead of the Student-only data, never the 403 that would
  // otherwise come from the API call above.
  if (isNonStudentRole) {
    return (
      <div className="flex flex-col min-h-screen">
        <div className="flex-1 bg-slate-50 py-16">
          <div className="mx-auto max-w-lg px-4 sm:px-6 lg:px-8 text-center space-y-4">
            <h1 className="text-2xl font-bold text-slate-900">
              Trang này dành cho học viên
            </h1>
            {user?.role === "admin" ? (
              <p className="text-sm text-slate-500">
                Tài khoản quản trị dùng trang Quản trị hệ thống riêng, không dùng Dashboard học tập này.
              </p>
            ) : (
              <p className="text-sm text-slate-500">
                Tài khoản giảng viên của bạn chưa có Dashboard riêng ở giai đoạn này. Bạn có thể vào
                &quot;Khóa học&quot; từ thanh điều hướng để truy cập khóa học và trình chiếu slide.
              </p>
            )}
            <Link href={user?.role === "admin" ? "/admin" : "/courses"} className="inline-block pt-2">
              <Button size="sm" className="bg-indigo-600 hover:bg-indigo-700 text-white">
                {user?.role === "admin" ? "Đến trang Quản trị hệ thống" : "Đến danh sách khóa học"}
              </Button>
            </Link>
          </div>
        </div>
        <Footer />
      </div>
    );
  }

  return (
    <div className="flex flex-col min-h-screen">
      <div className="flex-1 bg-slate-50 py-8">
        <div className="mx-auto max-w-7xl px-4 sm:px-6 lg:px-8 space-y-8">
          {/* Welcome Banner */}
          <div className="relative overflow-hidden rounded-2xl bg-gradient-to-r from-indigo-700 via-indigo-600 to-indigo-800 p-6 sm:p-8 text-white shadow-md">
            <div className="relative z-10 max-w-2xl space-y-3">
              <div className="inline-flex items-center gap-1.5 rounded-full bg-white/20 px-3 py-0.5 text-xs font-semibold backdrop-blur-xs">
                <Sparkles className="h-3.5 w-3.5" />
                <span>Không gian học tập cá nhân</span>
              </div>
              <h1 className="text-3xl sm:text-4xl font-extrabold tracking-tight">
                Chào mừng trở lại, {user?.fullName || "Học viên"}!
              </h1>
              <p className="text-xs sm:text-sm text-indigo-100 leading-relaxed">
                {analytics && analytics.completedLessonsCount > 0
                  ? `Bạn đã hoàn thành ${analytics.completedLessonsCount} bài học. Trợ giảng AI luôn sẵn sàng giải đáp khi bạn học.`
                  : "Trợ giảng AI luôn sẵn sàng giải đáp thắc mắc khi bạn học bài giảng."}
              </p>

              <div className="pt-2 flex flex-wrap items-center gap-3">
                {rows.length > 0 && (
                  <Link href={`/courses/${rows[0].enrollment.courseId}`}>
                    <Button size="sm" className="bg-white text-indigo-700 hover:bg-indigo-50 font-semibold shadow-xs">
                      <PlayCircle className="h-4 w-4 mr-1.5" /> Tiếp tục học
                    </Button>
                  </Link>
                )}
                <Link href="/analytics">
                  <Button size="sm" variant="subtle" className="bg-white/10 hover:bg-white/20 text-white border-0">
                    <BarChart2 className="h-4 w-4 mr-1.5" /> Xem phân tích AI
                  </Button>
                </Link>
              </div>
            </div>
          </div>

          {/* Quick Stats Grid */}
          <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
            <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-2xs">
              <div className="flex items-center justify-between text-slate-500 mb-2">
                <span className="text-xs font-medium">Khóa đang học</span>
                <BookOpen className="h-4 w-4 text-indigo-600" />
              </div>
              <div className="text-3xl font-bold text-slate-900">{rows.length}</div>
              <p className="text-xs text-slate-400 mt-1">
                {rows.filter((r) => r.enrollment.progressPercent >= 100).length} hoàn thành,{" "}
                {rows.filter((r) => r.enrollment.progressPercent < 100).length} đang học
              </p>
            </div>

            <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-2xs">
              <div className="flex items-center justify-between text-slate-500 mb-2">
                <span className="text-xs font-medium">Tổng giờ học</span>
                <Clock className="h-4 w-4 text-indigo-600" />
              </div>
              <div className="text-3xl font-bold text-slate-900">{analytics?.totalStudyHours ?? 0}h</div>
              <p className="text-xs text-slate-400 mt-1">Tính năng theo dõi thời lượng chưa khả dụng</p>
            </div>

            <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-2xs">
              <div className="flex items-center justify-between text-slate-500 mb-2">
                <span className="text-xs font-medium">Câu hỏi hỏi AI</span>
                <Sparkles className="h-4 w-4 text-indigo-600" />
              </div>
              <div className="text-3xl font-bold text-slate-900">{analytics?.totalQuestionsAskedToAi ?? 0}</div>
              <p className="text-xs text-slate-400 mt-1">Đã hỏi Trợ giảng AI</p>
            </div>

            <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-2xs">
              <div className="flex items-center justify-between text-slate-500 mb-2">
                <span className="text-xs font-medium">Điểm AI trung bình</span>
                <Award className="h-4 w-4 text-indigo-600" />
              </div>
              <div className="text-3xl font-bold text-slate-900">
                {analytics && analytics.skillBreakdown.length > 0 ? `${analytics.overallScore}/100` : "—"}
              </div>
              <p className="text-xs text-slate-400 mt-1">
                {analytics && analytics.skillBreakdown.length > 0 ? "Writing & Speaking" : "Chưa có bài chấm điểm"}
              </p>
            </div>
          </div>

          {/* Current Enrolled Courses */}
          <div className="space-y-4">
            <div className="flex items-center justify-between">
              <h2 className="text-xl font-bold text-slate-900">Khóa học của bạn</h2>
              <Link href="/courses" className="text-xs font-semibold text-indigo-600 hover:underline">
                Xem thêm khóa học
              </Link>
            </div>

            {isLoading && (
              <div className="py-8 text-center text-sm text-slate-500">Đang tải khóa học của bạn...</div>
            )}

            {!isLoading && error && (
              <div className="py-8 text-center text-sm text-red-600">{error}</div>
            )}

            {!isLoading && !error && rows.length === 0 && (
              <div className="rounded-xl border border-dashed border-slate-300 bg-white p-8 text-center">
                <p className="text-sm text-slate-500">Bạn chưa đăng ký khóa học nào.</p>
                <Link href="/courses" className="mt-3 inline-block">
                  <Button size="sm" className="bg-indigo-600 hover:bg-indigo-700 text-white text-xs">
                    Khám phá khóa học
                  </Button>
                </Link>
              </div>
            )}

            {!isLoading && !error && rows.length > 0 && (
              <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
                {rows.map(({ enrollment, course }) => (
                  <div
                    key={enrollment.id}
                    className="flex flex-col sm:flex-row gap-4 rounded-xl border border-slate-200 bg-white p-4 shadow-xs"
                  >
                    <img
                      src={
                        course?.thumbnail ||
                        "https://images.unsplash.com/photo-1503676260728-1c00da094a0b?w=300&auto=format&fit=crop&q=60"
                      }
                      alt={course?.title || "Khóa học"}
                      className="h-32 w-full sm:w-44 rounded-lg object-cover shrink-0"
                    />
                    <div className="flex flex-1 flex-col justify-between">
                      <div>
                        <div className="flex items-center justify-between">
                          <Badge
                            variant={enrollment.progressPercent >= 100 ? "success" : "default"}
                            className="text-xs"
                          >
                            {enrollment.progressPercent >= 100 ? "Hoàn thành" : "Đang học"}
                          </Badge>
                          <span className="text-xs font-bold text-indigo-600">
                            {Math.round(enrollment.progressPercent)}%
                          </span>
                        </div>
                        <h3 className="font-bold text-slate-900 text-lg mt-1.5">
                          {course?.title || "Khóa học"}
                        </h3>
                      </div>

                      <div className="pt-3 space-y-2">
                        <Progress value={enrollment.progressPercent} className="h-2" />
                        <div className="flex items-center justify-between pt-1">
                          <span className="text-xs text-slate-400">
                            {enrollment.completedLessonsCount}/{course?.totalLessons ?? 0} bài học
                          </span>
                          <Link href={`/courses/${enrollment.courseId}`}>
                            <Button size="sm" className="h-7 px-3 text-xs bg-indigo-600 hover:bg-indigo-700 text-white">
                              Học tiếp
                            </Button>
                          </Link>
                        </div>
                      </div>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      </div>
      <Footer />
    </div>
  );
}

