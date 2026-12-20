"use client";

import React, { useState, useEffect } from "react";
import Link from "next/link";
import {
  Sparkles,
  BookOpen,
  PlayCircle,
  BarChart2,
  FileCheck,
  ArrowRight,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { coursesService } from "@/services/courses.service";
import { Course } from "@/types/course";
import { Footer } from "@/components/layout/Footer";

const FALLBACK_THUMBNAIL =
  "https://images.unsplash.com/photo-1503676260728-1c00da094a0b?w=600&auto=format&fit=crop&q=60";

export default function HomePage() {
  const [courses, setCourses] = useState<Course[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    // (isLoading is already true and error already null at mount: this effect only runs once, so the initial state IS the loading state - no synchronous setState needed here)
    let cancelled = false;
    coursesService
      .getCourses()
      .then((result) => {
        if (!cancelled) setCourses(result);
      })
      .catch((err) => {
        if (!cancelled) setError(err instanceof Error ? err.message : "Không thể tải danh sách khóa học.");
      })
      .finally(() => {
        if (!cancelled) setIsLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  return (
    <div className="flex flex-col min-h-screen">
      {/* Hero Section */}
      <section className="relative overflow-hidden bg-gradient-to-b from-indigo-50/70 via-white to-slate-50 pt-16 pb-20 sm:pt-24 sm:pb-28 border-b border-slate-200">
        <div className="mx-auto max-w-7xl px-4 sm:px-6 lg:px-8 text-center">
          <div className="inline-flex items-center gap-2 rounded-full border border-indigo-200 bg-indigo-50/80 px-3.5 py-1 text-xs font-semibold text-indigo-700 mb-6 shadow-2xs">
            <Sparkles className="h-3.5 w-3.5 text-indigo-600" />
            <span>Trợ giảng AI theo ngữ cảnh Slide & Chấm điểm Tự động</span>
          </div>

          <h1 className="max-w-4xl mx-auto text-center">
            <span className="block text-4xl sm:text-6xl font-bold tracking-tight text-slate-900 leading-tight">
              Học Tiếng Anh Thông Minh
            </span>
            <span className="mt-2 sm:mt-3 flex flex-wrap items-baseline justify-center gap-x-2 sm:gap-x-3">
              <span className="text-4xl sm:text-6xl font-bold tracking-tight text-slate-900 leading-tight">
                Cùng
              </span>
              <span className="text-3xl sm:text-5xl font-bold tracking-tight bg-gradient-to-r from-indigo-600 to-indigo-500 bg-clip-text text-transparent leading-tight">
                Trợ Giảng AI
              </span>
            </span>
          </h1>

          <p className="mt-6 text-base sm:text-lg text-slate-600 max-w-2xl mx-auto leading-relaxed">
            Học viên theo dõi bài giảng slide tương tác 3 cột (chuẩn VLearn), đặt câu hỏi trực tiếp với AI có trích dẫn trang nguồn, luyện viết và nói với chấm điểm tự động tức thì.
          </p>

          <div className="mt-8 flex flex-wrap items-center justify-center gap-3 sm:gap-4">
            <Link href="/courses">
              <Button size="lg" className="gap-2 bg-indigo-600 hover:bg-indigo-700 text-white shadow-md shadow-indigo-200 text-sm sm:text-base h-12 px-6">
                <PlayCircle className="h-5 w-5" />
                <span>Bắt đầu học ngay</span>
              </Button>
            </Link>

            <Link href="/courses">
              <Button variant="outline" size="lg" className="gap-2 text-slate-700 h-12 px-6 text-sm sm:text-base">
                <BookOpen className="h-4 w-4 text-slate-500" />
                <span>Khám phá khóa học</span>
              </Button>
            </Link>
          </div>

          {/* Key Feature Badges */}
          <div className="mt-12 grid grid-cols-2 md:grid-cols-4 gap-4 max-w-4xl mx-auto text-left">
            <div className="rounded-xl border border-slate-200/80 bg-white p-4 shadow-xs">
              <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-indigo-100 text-indigo-700 mb-2">
                <PlayCircle className="h-4 w-4" />
              </div>
              <h4 className="font-bold text-xs text-slate-900">Trình xem 3 cột</h4>
              <p className="text-xs text-slate-500 mt-1">Dàn bài bên trái, Slide ở giữa, Trợ giảng AI bên phải.</p>
            </div>

            <div className="rounded-xl border border-slate-200/80 bg-white p-4 shadow-xs">
              <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-indigo-100 text-indigo-700 mb-2">
                <Sparkles className="h-4 w-4" />
              </div>
              <h4 className="font-bold text-xs text-slate-900">RAG Trích Dẫn Slide</h4>
              <p className="text-xs text-slate-500 mt-1">AI trả lời kèm nhãn [trang 7] click để nhảy trực tiếp đến trang.</p>
            </div>

            <div className="rounded-xl border border-slate-200/80 bg-white p-4 shadow-xs">
              <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-indigo-100 text-indigo-700 mb-2">
                <FileCheck className="h-4 w-4" />
              </div>
              <h4 className="font-bold text-xs text-slate-900">Chấm Writing & Speaking</h4>
              <p className="text-xs text-slate-500 mt-1">AI chấm ngữ pháp, từ vựng và độ trôi chảy dựa trên transcript bài nói.</p>
            </div>

            <div className="rounded-xl border border-slate-200/80 bg-white p-4 shadow-xs">
              <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-indigo-100 text-indigo-700 mb-2">
                <BarChart2 className="h-4 w-4" />
              </div>
              <h4 className="font-bold text-xs text-slate-900">Phân tích học tập</h4>
              <p className="text-xs text-slate-500 mt-1">Dashboard trực quan theo dõi điểm yếu và gợi ý bài ôn tập.</p>
            </div>
          </div>
        </div>
      </section>

      {/* Featured Courses Section */}
      <section className="py-16 bg-white">
        <div className="mx-auto max-w-7xl px-4 sm:px-6 lg:px-8">
          <div className="flex items-end justify-between mb-8">
            <div>
              <span className="text-xs font-bold uppercase tracking-wider text-indigo-600">
                Chương trình học tiêu biểu
              </span>
              <h2 className="text-2xl sm:text-3xl font-bold tracking-tight text-slate-900 mt-1">
                Các Khóa Học Tiếng Anh Nổi Bật
              </h2>
            </div>
            <Link href="/courses" className="text-xs font-semibold text-indigo-600 hover:underline flex items-center gap-1">
              Xem tất cả <ArrowRight className="h-3 w-3" />
            </Link>
          </div>

          {isLoading && (
            <div className="py-12 text-center text-sm text-slate-500">Đang tải danh sách khóa học...</div>
          )}

          {!isLoading && error && (
            <div className="py-12 text-center text-sm text-red-600">{error}</div>
          )}

          {!isLoading && !error && courses.length === 0 && (
            <div className="py-12 text-center text-sm text-slate-500">Chưa có khóa học nào.</div>
          )}

          {!isLoading && !error && courses.length > 0 && (
            <div className="grid grid-cols-1 md:grid-cols-3 gap-6">
              {courses.slice(0, 3).map((course) => (
                <div
                  key={course.id}
                  className="group flex flex-col overflow-hidden rounded-xl border border-slate-200 bg-white shadow-xs hover:shadow-md transition-all duration-200"
                >
                  <div className="relative h-44 w-full overflow-hidden bg-slate-100">
                    <img
                      src={course.thumbnail || FALLBACK_THUMBNAIL}
                      alt={course.title}
                      className="h-full w-full object-cover group-hover:scale-105 transition-transform duration-300"
                    />
                    <div className="absolute top-3 left-3">
                      <Badge variant={course.level === "advanced" ? "destructive" : course.level === "intermediate" ? "default" : "secondary"}>
                        {course.level === "beginner" ? "Cơ bản" : course.level === "intermediate" ? "Trung cấp" : "Nâng cao"}
                      </Badge>
                    </div>
                  </div>

                  <div className="flex flex-1 flex-col p-5">
                    <div className="text-xs text-slate-500 mb-1">Giảng viên: {course.teacherName}</div>
                    <h3 className="font-bold text-slate-900 text-sm sm:text-base leading-snug line-clamp-2">
                      {course.title}
                    </h3>
                    <p className="mt-2 text-xs text-slate-500 line-clamp-2 leading-relaxed">
                      {course.description}
                    </p>

                    <div className="mt-auto pt-4 flex items-center justify-between border-t border-slate-100 text-xs text-slate-500">
                      <span>{course.totalLessons} bài học • {course.durationHours} giờ</span>
                      <Link href={`/courses/${course.id}`}>
                        <Button size="sm" variant="subtle" className="text-xs">
                          Chi tiết
                        </Button>
                      </Link>
                    </div>
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      </section>

      <Footer />
    </div>
  );
}
