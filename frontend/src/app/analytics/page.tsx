"use client";

import React, { useEffect, useState } from "react";
import Link from "next/link";
import { useAuthStore } from "@/stores/useAuthStore";
import { analyticsService } from "@/services/analytics.service";
import { StudentAnalytics } from "@/types/analytics";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import {
  BarChart,
  Bar,
  XAxis,
  YAxis,
  Tooltip,
  CartesianGrid,
  ResponsiveContainer,
  RadarChart,
  PolarGrid,
  PolarAngleAxis,
  PolarRadiusAxis,
  Radar,
  Legend,
} from "recharts";
import {
  Sparkles,
  AlertTriangle,
  BookOpen,
  ArrowRight,
} from "lucide-react";
import { Footer } from "@/components/layout/Footer";

export default function AnalyticsPage() {
  const { user, hydrate } = useAuthStore();
  const isNonStudentRole = user?.role === "teacher" || user?.role === "admin";

  const [isRoleReady, setIsRoleReady] = useState(false);
  const [data, setData] = useState<StudentAnalytics | null>(null);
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
    if (isNonStudentRole) return;
    let cancelled = false;
    analyticsService
      .getStudentAnalytics()
      .then((result) => {
        if (!cancelled) {
          setError(null);
          setData(result);
        }
      })
      .catch((err) => {
        if (!cancelled) setError(err instanceof Error ? err.message : "Không thể tải dữ liệu phân tích.");
      })
      .finally(() => {
        if (!cancelled) setIsLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [isRoleReady, isNonStudentRole]);

  if (isNonStudentRole) {
    return (
      <div className="flex flex-col min-h-screen">
        <div className="flex-1 bg-slate-50 py-16">
          <div className="mx-auto max-w-lg px-4 sm:px-6 lg:px-8 text-center space-y-4">
            <h1 className="text-2xl font-bold text-slate-900">Trang này dành cho học viên</h1>
            <p className="text-sm text-slate-500">
              Phân tích học tập cá nhân hiện chỉ áp dụng cho tài khoản học viên.
            </p>
            <Link href="/courses" className="inline-block pt-2">
              <Button size="sm" className="bg-indigo-600 hover:bg-indigo-700 text-white">
                Đến danh sách khóa học
              </Button>
            </Link>
          </div>
        </div>
        <Footer />
      </div>
    );
  }

  if (isLoading) {
    return (
      <div className="flex flex-col min-h-screen">
        <div className="flex-1 bg-slate-50 py-16 text-center text-sm text-slate-500">
          Đang tải dữ liệu phân tích...
        </div>
        <Footer />
      </div>
    );
  }

  if (error || !data) {
    return (
      <div className="flex flex-col min-h-screen">
        <div className="flex-1 bg-slate-50 py-16 text-center text-sm text-red-600">
          {error || "Không thể tải dữ liệu phân tích."}
        </div>
        <Footer />
      </div>
    );
  }

  return (
    <div className="flex flex-col min-h-screen">
      <div className="flex-1 bg-slate-50 py-10">
        <div className="mx-auto max-w-7xl px-4 sm:px-6 lg:px-8 space-y-8">
          {/* Page Title */}
          <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4 border-b border-slate-200 pb-5">
            <div>
              <div className="inline-flex items-center gap-1.5 rounded-full bg-indigo-50 px-3 py-0.5 text-xs font-semibold text-indigo-700 mb-2">
                <Sparkles className="h-3.5 w-3.5" />
                <span>AI Learning Analytics Engine</span>
              </div>
              <h1 className="text-3xl sm:text-4xl font-bold tracking-tight text-slate-900">
                Phân Tích Tiến Độ & Điểm Yếu Học Tập
              </h1>
              <p className="text-xs sm:text-sm text-slate-500 mt-1">
                Dữ liệu tổng hợp từ lịch sử làm bài tập và câu hỏi bạn đã đặt cho Trợ giảng AI
              </p>
            </div>

            <div className="flex items-center gap-3">
              <Link href="/courses">
                <Button size="sm" className="bg-indigo-600 hover:bg-indigo-700 text-white text-xs">
                  Vào khóa học để cải thiện
                </Button>
              </Link>
            </div>
          </div>

          {/* Overview Metric Cards */}
          <div className="grid grid-cols-2 lg:grid-cols-4 gap-4">
            <div className="rounded-xl border border-slate-200 bg-white p-5 shadow-2xs">
              <span className="text-xs text-slate-500 font-medium">Điểm đánh giá tổng hợp</span>
              <div className="mt-2 flex items-baseline gap-2">
                <span className="text-3xl font-extrabold text-indigo-600">{data.overallScore}</span>
                <span className="text-xs text-slate-400">/ 100</span>
              </div>
              <span className="mt-1 inline-block text-xs text-slate-400">
                {data.skillBreakdown.length === 0 ? "Chưa có bài chấm điểm nào" : "Trung bình các bài đã chấm"}
              </span>
            </div>

            <div className="rounded-xl border border-slate-200 bg-white p-5 shadow-2xs">
              <span className="text-xs text-slate-500 font-medium">Tổng giờ học tích lũy</span>
              <div className="mt-2 flex items-baseline gap-2">
                <span className="text-3xl font-extrabold text-slate-900">{data.totalStudyHours}</span>
                <span className="text-xs text-slate-400">giờ</span>
              </div>
              <span className="mt-1 inline-block text-xs text-slate-400">
                Tính năng theo dõi thời lượng học chưa khả dụng
              </span>
            </div>

            <div className="rounded-xl border border-slate-200 bg-white p-5 shadow-2xs">
              <span className="text-xs text-slate-500 font-medium">Bài học đã hoàn thành</span>
              <div className="mt-2 flex items-baseline gap-2">
                <span className="text-3xl font-extrabold text-slate-900">{data.completedLessonsCount}</span>
                <span className="text-xs text-slate-400">bài</span>
              </div>
            </div>

            <div className="rounded-xl border border-slate-200 bg-white p-5 shadow-2xs">
              <span className="text-xs text-slate-500 font-medium">Tương tác cùng AI</span>
              <div className="mt-2 flex items-baseline gap-2">
                <span className="text-3xl font-extrabold text-indigo-600">{data.totalQuestionsAskedToAi}</span>
                <span className="text-xs text-slate-400">câu hỏi</span>
              </div>
            </div>
          </div>

          {/* Charts Row: Radar Chart for Skills + Bar Chart for Weekly Study Hours */}
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
            {/* Skill Radar Chart */}
            <div className="rounded-xl border border-slate-200 bg-white p-6 shadow-xs">
              <div className="flex items-center justify-between mb-4">
                <div>
                  <h3 className="font-bold text-slate-900 text-lg">Biểu Đồ Kỹ Năng</h3>
                  <p className="text-xs text-slate-500">So sánh năng lực hiện tại với chuẩn đầu ra theo khóa học</p>
                </div>
                <Badge variant="outline" className="text-xs">{data.skillBreakdown.length} kỹ năng</Badge>
              </div>

              {data.skillBreakdown.length === 0 ? (
                <div className="h-72 flex items-center justify-center text-center">
                  <p className="text-xs text-slate-400 max-w-xs">
                    Chưa có bài tập Viết/Nói nào được chấm điểm. Biểu đồ kỹ năng sẽ xuất hiện sau khi bạn nộp và được AI chấm ít nhất một bài.
                  </p>
                </div>
              ) : (
                <div className="h-72 w-full">
                  <ResponsiveContainer width="100%" height="100%">
                    <RadarChart cx="50%" cy="50%" outerRadius="80%" data={data.skillBreakdown}>
                      <PolarGrid stroke="#e2e8f0" />
                      <PolarAngleAxis dataKey="skill" tick={{ fill: "#475569", fontSize: 12 }} />
                      <PolarRadiusAxis angle={30} domain={[0, 100]} />
                      <Radar
                        name="Điểm của bạn"
                        dataKey="score"
                        stroke="#4f46e5"
                        fill="#6366f1"
                        fillOpacity={0.4}
                      />
                      <Radar
                        name="Mốc chuẩn (Benchmark)"
                        dataKey="benchmark"
                        stroke="#94a3b8"
                        fill="#cbd5e1"
                        fillOpacity={0.2}
                      />
                      <Legend wrapperStyle={{ fontSize: "11px", paddingTop: "10px" }} />
                      <Tooltip />
                    </RadarChart>
                  </ResponsiveContainer>
                </div>
              )}
            </div>

            {/* Study Hours Bar Chart */}
            <div className="rounded-xl border border-slate-200 bg-white p-6 shadow-xs">
              <div className="flex items-center justify-between mb-4">
                <div>
                  <h3 className="font-bold text-slate-900 text-lg">Thời Gian Học Trong Tuần</h3>
                  <p className="text-xs text-slate-500">Phân bổ thời gian tự học và thực hành bài tập</p>
                </div>
              </div>

              {data.weeklyHours.length === 0 ? (
                <div className="h-72 flex items-center justify-center text-center">
                  <p className="text-xs text-slate-400 max-w-xs">
                    Tính năng theo dõi thời lượng học theo ngày chưa khả dụng trong phiên bản hiện tại.
                  </p>
                </div>
              ) : (
                <div className="h-72 w-full">
                  <ResponsiveContainer width="100%" height="100%">
                    <BarChart data={data.weeklyHours}>
                      <CartesianGrid strokeDasharray="3 3" vertical={false} stroke="#f1f5f9" />
                      <XAxis dataKey="day" tick={{ fill: "#64748b", fontSize: 11 }} />
                      <YAxis tick={{ fill: "#64748b", fontSize: 11 }} />
                      <Tooltip
                        formatter={(val) => [`${val} giờ`, "Thời gian học"]}
                        contentStyle={{ borderRadius: "8px", fontSize: "12px" }}
                      />
                      <Bar dataKey="hours" fill="#4f46e5" radius={[4, 4, 0, 0]} />
                    </BarChart>
                  </ResponsiveContainer>
                </div>
              )}
            </div>
          </div>

          {/* Grammar and Vocabulary Weakness Trends */}
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
            {/* Grammar Weaknesses */}
            <div className="rounded-xl border border-slate-200 bg-white p-6 shadow-xs space-y-4">
              <div className="flex items-center gap-2 text-rose-600">
                <AlertTriangle className="h-5 w-5" />
                <h3 className="font-bold text-slate-900 text-lg">Điểm Yếu Ngữ Pháp Thường Gặp</h3>
              </div>
              <p className="text-xs text-slate-500">
                Các lỗi AI phát hiện lặp lại nhiều lần trong bài Writing đã nộp
              </p>

              {data.grammarWeaknesses.length === 0 ? (
                <p className="text-xs text-slate-400 py-4 text-center">
                  Chưa phát hiện lỗi ngữ pháp lặp lại.
                </p>
              ) : (
                <div className="space-y-3">
                  {data.grammarWeaknesses.map((item) => (
                    <div key={item.id} className="rounded-lg border border-slate-100 bg-slate-50 p-3 text-xs space-y-1.5">
                      <div className="flex items-center justify-between">
                        <span className="font-bold text-slate-800">{item.topic}</span>
                        <span className="rounded bg-rose-100 px-2 py-0.5 text-xs font-bold text-rose-700">
                          {item.errorCount} lần sai
                        </span>
                      </div>
                      <div className="rounded bg-white p-2 border border-slate-200 text-xs">
                        <span className="text-rose-600 line-through mr-2">{item.example}</span>
                        <span className="text-emerald-700 font-medium">↳ {item.suggestion}</span>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>

            {/* Vocabulary Weaknesses */}
            <div className="rounded-xl border border-slate-200 bg-white p-6 shadow-xs space-y-4">
              <div className="flex items-center gap-2 text-amber-600">
                <BookOpen className="h-5 w-5" />
                <h3 className="font-bold text-slate-900 text-lg">Điểm Cần Lưu Ý Về Từ Vựng</h3>
              </div>
              <p className="text-xs text-slate-500">
                Các lỗi từ vựng AI phát hiện lặp lại nhiều lần trong bài Writing đã nộp
              </p>

              {data.vocabularyWeaknesses.length === 0 ? (
                <p className="text-xs text-slate-400 py-4 text-center">
                  Chưa phát hiện lỗi từ vựng lặp lại.
                </p>
              ) : (
                <div className="space-y-3">
                  {data.vocabularyWeaknesses.map((item) => (
                    <div key={item.id} className="rounded-lg border border-slate-100 bg-slate-50 p-3 text-xs space-y-1.5">
                      <div className="flex items-center justify-between">
                        <span className="font-bold text-slate-800">{item.topic}</span>
                        <span className="rounded bg-amber-100 px-2 py-0.5 text-xs font-bold text-amber-800">
                          {item.errorCount} lần nhầm
                        </span>
                      </div>
                      <div className="rounded bg-white p-2 border border-slate-200 text-xs">
                        <span className="text-slate-600">{item.example}</span>
                        <p className="text-emerald-700 font-medium mt-0.5">↳ {item.suggestion}</p>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>

          {/* AI Personalized Recommendations */}
          <div className="rounded-xl border border-indigo-200 bg-indigo-50/40 p-6 shadow-xs space-y-4">
            <div className="flex items-center gap-2 text-indigo-700">
              <Sparkles className="h-5 w-5" />
              <h3 className="font-bold text-indigo-950 text-base">
                Đề Xuất Học Tập Cá Nhân Hóa
              </h3>
            </div>

            {data.recommendations.length === 0 ? (
              <p className="text-xs text-slate-500 py-2">
                Bạn đang theo kịp tiến độ — chưa có đề xuất nào vào lúc này.
              </p>
            ) : (
              <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
                {data.recommendations.map((rec) => (
                  <div
                    key={rec.id}
                    className="flex flex-col justify-between rounded-xl border border-indigo-100 bg-white p-4 shadow-xs"
                  >
                    <div className="space-y-2">
                      <Badge variant={rec.priority === "high" ? "destructive" : "default"} className="text-xs">
                        Ưu tiên {rec.priority === "high" ? "Cao" : rec.priority === "medium" ? "Trung bình" : "Thấp"}
                      </Badge>
                      <h4 className="font-bold text-slate-900 text-xs sm:text-sm leading-snug">
                        {rec.title}
                      </h4>
                      <p className="text-xs text-slate-500 leading-relaxed">
                        {rec.reason}
                      </p>
                    </div>

                    <div className="pt-4 mt-auto">
                      <Link href={rec.linkUrl}>
                        <Button size="sm" className="w-full text-xs bg-indigo-600 hover:bg-indigo-700 text-white gap-1">
                          <span>Bắt đầu ôn tập</span>
                          <ArrowRight className="h-3 w-3" />
                        </Button>
                      </Link>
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
