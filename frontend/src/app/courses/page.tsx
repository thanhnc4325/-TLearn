"use client";

import React, { useState, useEffect } from "react";
import Link from "next/link";
import { coursesService } from "@/services/courses.service";
import { Course } from "@/types/course";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Search, BookOpen, Clock, Users, Star } from "lucide-react";
import { Footer } from "@/components/layout/Footer";

const FALLBACK_THUMBNAIL =
  "https://images.unsplash.com/photo-1503676260728-1c00da094a0b?w=600&auto=format&fit=crop&q=60";

export default function CoursesPage() {
  const [search, setSearch] = useState("");
  const [levelFilter, setLevelFilter] = useState<string>("all");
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

  const filteredCourses = courses.filter((c) => {
    const matchesSearch =
      c.title.toLowerCase().includes(search.toLowerCase()) ||
      c.description.toLowerCase().includes(search.toLowerCase());
    const matchesLevel = levelFilter === "all" || c.level === levelFilter;
    return matchesSearch && matchesLevel;
  });

  return (
    <div className="flex flex-col min-h-screen">
      <div className="flex-1 bg-slate-50 py-10">
        <div className="mx-auto max-w-7xl px-4 sm:px-6 lg:px-8">
          {/* Header */}
          <div className="mb-8">
            <h1 className="text-3xl sm:text-4xl font-bold tracking-tight text-slate-900">
              Danh Sách Khóa Học Tiếng Anh
            </h1>
            <p className="mt-1 text-sm text-slate-500">
              Tất cả các khóa học đều được tích hợp tài liệu slide bài giảng và Trợ giảng AI hỗ trợ 24/7.
            </p>
          </div>

          {/* Search & Filter Bar */}
          <div className="mb-8 flex flex-col sm:flex-row items-center justify-between gap-4 rounded-xl border border-slate-200 bg-white p-4 shadow-2xs">
            <div className="relative w-full sm:w-80">
              <Search className="absolute left-3 top-1/2 -translate-y-1/2 h-5 w-5 text-slate-400" />
              <input
                type="text"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder="Tìm kiếm khóa học, kỹ năng..."
                className="h-11 w-full rounded-lg border border-slate-200 pl-10 pr-3 text-base text-slate-800 focus:border-indigo-500 focus:outline-none"
              />
            </div>

            <div className="flex items-center gap-1.5 w-full sm:w-auto overflow-x-auto pb-1 sm:pb-0">
              <span className="text-xs text-slate-400 mr-1 hidden sm:inline">Cấp độ:</span>
              {[
                { id: "all", label: "Tất cả" },
                { id: "beginner", label: "Cơ bản" },
                { id: "intermediate", label: "Trung cấp" },
                { id: "advanced", label: "Nâng cao" },
              ].map((lvl) => (
                <button
                  key={lvl.id}
                  onClick={() => setLevelFilter(lvl.id)}
                  className={`rounded-lg px-3 py-1.5 text-xs font-medium transition-colors cursor-pointer ${
                    levelFilter === lvl.id
                      ? "bg-indigo-600 text-white"
                      : "bg-slate-100 text-slate-600 hover:bg-slate-200"
                  }`}
                >
                  {lvl.label}
                </button>
              ))}
            </div>
          </div>

          {/* Loading state */}
          {isLoading && (
            <div className="py-16 text-center text-sm text-slate-500">Đang tải danh sách khóa học...</div>
          )}

          {/* Error state */}
          {!isLoading && error && (
            <div className="py-16 text-center text-sm text-red-600">{error}</div>
          )}

          {/* Empty state */}
          {!isLoading && !error && filteredCourses.length === 0 && (
            <div className="py-16 text-center text-sm text-slate-500">
              Không tìm thấy khóa học nào phù hợp.
            </div>
          )}

          {/* Courses Grid */}
          {!isLoading && !error && filteredCourses.length > 0 && (
          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-6">
            {filteredCourses.map((course) => (
              <div
                key={course.id}
                className="flex flex-col overflow-hidden rounded-xl border border-slate-200 bg-white shadow-xs hover:shadow-md transition-all duration-200"
              >
                <div className="relative h-48 w-full overflow-hidden bg-slate-100">
                  <img
                    src={course.thumbnail || FALLBACK_THUMBNAIL}
                    alt={course.title}
                    className="h-full w-full object-cover"
                  />
                  <div className="absolute top-3 left-3">
                    <Badge variant={course.level === "advanced" ? "destructive" : course.level === "intermediate" ? "default" : "secondary"}>
                      {course.level === "beginner" ? "Cơ bản" : course.level === "intermediate" ? "Trung cấp" : "Nâng cao"}
                    </Badge>
                  </div>
                  <div className="absolute bottom-3 right-3 flex items-center gap-1 rounded bg-black/70 px-2 py-0.5 text-xs font-bold text-amber-300 backdrop-blur-xs">
                    <Star className="h-3 w-3 fill-amber-300" />
                    <span>{course.rating}</span>
                  </div>
                </div>

                <div className="flex flex-1 flex-col p-5">
                  <div className="text-xs text-slate-400 mb-1">
                    Giảng viên: <span className="text-slate-700 font-medium">{course.teacherName}</span>
                  </div>
                  <h3 className="font-bold text-slate-900 text-lg leading-snug line-clamp-2">
                    {course.title}
                  </h3>
                  <p className="mt-2 text-xs text-slate-500 line-clamp-3 leading-relaxed">
                    {course.description}
                  </p>

                  <div className="mt-4 flex items-center gap-4 text-xs text-slate-500">
                    <span className="flex items-center gap-1">
                      <BookOpen className="h-3.5 w-3.5 text-slate-400" />
                      {course.totalLessons} bài học
                    </span>
                    <span className="flex items-center gap-1">
                      <Clock className="h-3.5 w-3.5 text-slate-400" />
                      {course.durationHours} giờ học
                    </span>
                    <span className="flex items-center gap-1">
                      <Users className="h-3.5 w-3.5 text-slate-400" />
                      {course.enrolledStudentsCount}
                    </span>
                  </div>

                  <div className="mt-5 pt-4 border-t border-slate-100 flex items-center justify-between gap-2">
                    <Link href={`/courses/${course.id}`} className="flex-1">
                      <Button size="sm" className="w-full text-xs bg-indigo-600 hover:bg-indigo-700 text-white">
                        Chi tiết khóa học
                      </Button>
                    </Link>
                  </div>
                </div>
              </div>
            ))}
          </div>
          )}
        </div>
      </div>
      <Footer />
    </div>
  );
}

