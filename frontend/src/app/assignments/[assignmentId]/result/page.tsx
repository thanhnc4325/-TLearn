"use client";

import React, { useCallback, useState } from "react";
import { useAsyncLoad } from "@/hooks/useAsyncLoad";
import Link from "next/link";
import { useParams, useSearchParams } from "next/navigation";
import { assignmentsService } from "@/services/assignments.service";
import { Assignment, Submission } from "@/types/assignment";
import { useAuthStore } from "@/stores/useAuthStore";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Input } from "@/components/ui/input";
import { Progress } from "@/components/ui/progress";
import {
  Sparkles,
  CheckCircle2,
  AlertCircle,
  ArrowLeft,
  RotateCcw,
  UserCheck,
  TrendingUp,
  BookOpen,
} from "lucide-react";
import { Footer } from "@/components/layout/Footer";

export default function GradingResultPage() {
  const params = useParams();
  const searchParams = useSearchParams();
  const assignmentId = params?.assignmentId as string;
  const submissionId = searchParams?.get("submissionId");

  const fetchResult = useCallback(
    () =>
      Promise.all([
        assignmentsService.getSubmissionResult(submissionId as string),
        assignmentsService.getAssignmentById(assignmentId),
      ]),
    [submissionId, assignmentId]
  );
  const { data: loaded, error, loading: isLoading } = useAsyncLoad(
    fetchResult,
    "Không thể tải kết quả chấm điểm.",
    !!submissionId
  );
  // The teacher's override replaces `result` locally without a refetch.
  const [overridden, setOverridden] = useState<{
    submissionId: string;
    result: NonNullable<Submission["result"]>;
  } | null>(null);
  const assignment: Assignment | null = loaded ? loaded[1] : null;
  const loadedSubmission: Submission | null = loaded ? loaded[0] : null;
  const submission: Submission | null =
    loadedSubmission && overridden && overridden.submissionId === loadedSubmission.id
      ? { ...loadedSubmission, result: overridden.result }
      : loadedSubmission;

  const { user } = useAuthStore();
  const canOverride = user?.role === "teacher" || user?.role === "admin";
  const [isOverrideOpen, setIsOverrideOpen] = useState(false);
  const [overrideScoreInput, setOverrideScoreInput] = useState("");
  const [overrideCommentInput, setOverrideCommentInput] = useState("");
  const [isSavingOverride, setIsSavingOverride] = useState(false);
  const [overrideError, setOverrideError] = useState<string | null>(null);

  const startOverride = () => {
    setOverrideScoreInput(
      String(submission?.result?.teacherOverrideScore ?? submission?.result?.overallScore ?? "")
    );
    setOverrideCommentInput(submission?.result?.teacherComment || "");
    setOverrideError(null);
    setIsOverrideOpen(true);
  };

  const handleSaveOverride = async () => {
    if (!submission) return;
    const scoreNum = Number(overrideScoreInput);
    if (Number.isNaN(scoreNum)) {
      setOverrideError("Điểm phải là một số hợp lệ.");
      return;
    }
    setIsSavingOverride(true);
    setOverrideError(null);
    try {
      const updatedResult = await assignmentsService.overrideScore(submission.id, {
        teacherOverrideScore: scoreNum,
        teacherComment: overrideCommentInput || undefined,
      });
      setOverridden({ submissionId: submission.id, result: updatedResult });
      setIsOverrideOpen(false);
    } catch (err) {
      setOverrideError(err instanceof Error ? err.message : "Không thể lưu điểm ghi đè.");
    } finally {
      setIsSavingOverride(false);
    }
  };

  if (!submissionId) {
    return (
      <div className="flex flex-col min-h-screen">
        <div className="flex-1 bg-slate-50 py-16 text-center space-y-3">
          <p className="text-sm text-slate-500">Chưa có bài nộp nào để hiển thị kết quả.</p>
          <Link href={`/assignments/${assignmentId}`} className="text-xs font-semibold text-indigo-600 hover:underline">
            Quay lại làm bài tập
          </Link>
        </div>
        <Footer />
      </div>
    );
  }

  if (isLoading) {
    return (
      <div className="flex flex-col min-h-screen">
        <div className="flex-1 bg-slate-50 py-16 text-center text-sm text-slate-500">Đang tải kết quả chấm điểm...</div>
        <Footer />
      </div>
    );
  }

  if (error || !submission) {
    return (
      <div className="flex flex-col min-h-screen">
        <div className="flex-1 bg-slate-50 py-16 text-center space-y-3">
          <p className="text-sm text-red-600">{error || "Không tìm thấy bài nộp."}</p>
          <Link href="/assignments" className="text-xs font-semibold text-indigo-600 hover:underline">
            Quay lại danh sách bài tập
          </Link>
        </div>
        <Footer />
      </div>
    );
  }

  if (submission.status === "pending" || !submission.result) {
    return (
      <div className="flex flex-col min-h-screen">
        <div className="flex-1 bg-slate-50 py-16 text-center space-y-3">
          <p className="text-sm text-slate-500">Bài nộp đang được AI chấm điểm, vui lòng quay lại sau ít phút.</p>
          <Link href="/assignments" className="text-xs font-semibold text-indigo-600 hover:underline">
            Quay lại danh sách bài tập
          </Link>
        </div>
        <Footer />
      </div>
    );
  }

  const result = submission.result;

  return (
    <div className="flex flex-col min-h-screen">
      <div className="flex-1 bg-slate-50 py-10">
        <div className="mx-auto max-w-4xl px-4 sm:px-6 lg:px-8 space-y-6">
          {/* Back Nav */}
          <Link
            href="/assignments"
            className="inline-flex items-center gap-1.5 text-xs font-medium text-slate-500 hover:text-slate-900"
          >
            <ArrowLeft className="h-3.5 w-3.5" />
            <span>Quay lại danh sách bài tập</span>
          </Link>

          {/* Top Score Banner */}
          <div className="rounded-2xl border border-indigo-200 bg-gradient-to-r from-indigo-900 via-indigo-800 to-indigo-900 p-6 sm:p-8 text-white shadow-md">
            <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-6">
              <div className="space-y-2">
                <div className="inline-flex items-center gap-1.5 rounded-full bg-indigo-700/60 px-3 py-0.5 text-xs font-semibold text-indigo-200">
                  <Sparkles className="h-3.5 w-3.5" />
                  <span>Kết quả chấm điểm tự động từ AI</span>
                </div>
                <h1 className="text-xl sm:text-2xl font-bold tracking-tight">
                  {assignment?.title || "Bài tập"}
                </h1>
                <p className="text-xs text-indigo-200 leading-relaxed max-w-xl">
                  {result.summaryFeedback}
                </p>
              </div>

              {/* Score Badge */}
              <div className="flex flex-col items-center justify-center rounded-2xl bg-white/10 p-5 backdrop-blur-xs border border-white/20 shrink-0 text-center min-w-[140px]">
                <span className="text-xs uppercase tracking-wider font-semibold text-indigo-200">
                  Điểm tổng kết
                </span>
                <div className="text-4xl font-extrabold text-amber-300 my-1">
                  {result.teacherOverrideScore || result.overallScore}
                </div>
                <span className="text-xs text-indigo-200">/ 100 điểm</span>
              </div>
            </div>
          </div>

          {/* Teacher Override Card — read-only display, or editable form for Teacher/Admin */}
          {(result.teacherOverrideScore !== undefined || canOverride) && (
            <div className="rounded-xl border border-amber-200 bg-amber-50/80 p-4 shadow-xs space-y-3">
              {isOverrideOpen ? (
                <div className="space-y-2.5">
                  <p className="text-xs font-bold text-amber-950">Ghi đè điểm (Giảng viên)</p>
                  <div className="flex flex-col sm:flex-row gap-2">
                    <Input
                      type="number"
                      value={overrideScoreInput}
                      onChange={(e) => setOverrideScoreInput(e.target.value)}
                      placeholder="Điểm"
                      className="sm:w-28 bg-white"
                    />
                    <Input
                      value={overrideCommentInput}
                      onChange={(e) => setOverrideCommentInput(e.target.value)}
                      placeholder="Nhận xét của giảng viên (tùy chọn)"
                      className="flex-1 bg-white"
                    />
                  </div>
                  {overrideError && <p className="text-xs text-red-600">{overrideError}</p>}
                  <div className="flex items-center gap-2">
                    <Button
                      size="sm"
                      onClick={handleSaveOverride}
                      disabled={isSavingOverride}
                      className="h-7 bg-amber-700 hover:bg-amber-800 text-white text-xs"
                    >
                      {isSavingOverride ? "Đang lưu..." : "Lưu điểm ghi đè"}
                    </Button>
                    <Button
                      size="sm"
                      variant="outline"
                      disabled={isSavingOverride}
                      onClick={() => setIsOverrideOpen(false)}
                      className="h-7 text-xs"
                    >
                      Hủy
                    </Button>
                  </div>
                </div>
              ) : (
                <div className="flex items-start justify-between gap-3">
                  <div className="flex items-start gap-3">
                    <UserCheck className="h-5 w-5 text-amber-600 shrink-0 mt-0.5" />
                    <div className="text-xs space-y-1 text-amber-950">
                      {result.teacherOverrideScore !== undefined ? (
                        <>
                          <div className="flex items-center gap-2">
                            <span className="font-bold">Điểm điều chỉnh của Giảng viên:</span>
                            <Badge variant="warning" className="text-xs font-bold">
                              {result.teacherOverrideScore}/100 (Ghi đè điểm AI)
                            </Badge>
                          </div>
                          <p className="text-amber-900">{result.teacherComment}</p>
                        </>
                      ) : (
                        <p className="text-amber-800/80 italic">Chưa có điều chỉnh điểm từ giảng viên.</p>
                      )}
                    </div>
                  </div>
                  {canOverride && (
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={startOverride}
                      className="h-7 text-xs shrink-0 border-amber-300 text-amber-800 hover:bg-amber-100"
                    >
                      {result.teacherOverrideScore !== undefined ? "Sửa điểm" : "Ghi đè điểm"}
                    </Button>
                  )}
                </div>
              )}
            </div>
          )}

          {/* Rubric Breakdown Grid */}
          <div className="rounded-2xl border border-slate-200 bg-white p-6 shadow-xs space-y-4">
            <h3 className="font-bold text-slate-900 text-lg">
              Đánh giá chi tiết theo tiêu chí (Rubric Breakdown)
            </h3>

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
              {result.rubricBreakdown.map((r, i) => (
                <div key={i} className="rounded-xl border border-slate-100 bg-slate-50 p-4 space-y-2">
                  <div className="flex items-center justify-between text-xs">
                    <span className="font-bold text-slate-800">{r.category}</span>
                    <span className="font-extrabold text-indigo-600">
                      {r.score} / {r.maxScore}
                    </span>
                  </div>
                  <Progress value={(r.score / r.maxScore) * 100} className="h-2" />
                  <p className="text-xs text-slate-500 leading-relaxed pt-1">
                    {r.feedback}
                  </p>
                </div>
              ))}
            </div>
          </div>

          {/* Error Annotations (Original vs Corrected) */}
          <div className="rounded-2xl border border-slate-200 bg-white p-6 shadow-xs space-y-4">
            <div className="flex items-center gap-2 text-rose-600">
              <AlertCircle className="h-5 w-5" />
              <h3 className="font-bold text-slate-900 text-lg">
                Chi tiết các lỗi sai được AI phát hiện & Gợi ý sửa
              </h3>
            </div>

            <div className="space-y-3">
              {result.errorAnnotations.map((err, idx) => (
                <div
                  key={idx}
                  className="rounded-xl border border-slate-100 bg-slate-50 p-4 space-y-2 text-xs"
                >
                  <div className="flex items-center justify-between">
                    <Badge variant="destructive" className="capitalize text-xs">
                      Lỗi {err.errorType}
                    </Badge>
                  </div>

                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 pt-1 text-xs">
                    <div className="rounded-lg bg-rose-50 border border-rose-200 p-2.5">
                      <span className="text-xs font-bold text-rose-500 uppercase block mb-0.5">
                        Câu học viên viết (Chưa chuẩn):
                      </span>
                      <span className="text-rose-800 line-through font-medium">
                        &quot;{err.originalText}&quot;
                      </span>
                    </div>

                    <div className="rounded-lg bg-emerald-50 border border-emerald-200 p-2.5">
                      <span className="text-xs font-bold text-emerald-600 uppercase block mb-0.5">
                        Gợi ý sửa đổi tự nhiên:
                      </span>
                      <span className="text-emerald-800 font-bold">
                        &quot;{err.correctedText}&quot;
                      </span>
                    </div>
                  </div>

                  <p className="text-xs text-slate-600 italic pt-1">
                    Giải thích: {err.explanation}
                  </p>
                </div>
              ))}
            </div>
          </div>

          {/* Strengths and Areas for Improvement */}
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-6">
            <div className="rounded-2xl border border-emerald-200 bg-emerald-50/40 p-5 space-y-3">
              <div className="flex items-center gap-2 text-emerald-700">
                <CheckCircle2 className="h-5 w-5" />
                <h4 className="font-bold text-sm">Điểm mạnh của bạn</h4>
              </div>
              <ul className="space-y-2 text-xs text-slate-700">
                {result.strengths.map((s, i) => (
                  <li key={i} className="flex items-start gap-2">
                    <span className="text-emerald-600 font-bold">•</span>
                    <span>{s}</span>
                  </li>
                ))}
              </ul>
            </div>

            <div className="rounded-2xl border border-amber-200 bg-amber-50/40 p-5 space-y-3">
              <div className="flex items-center gap-2 text-amber-700">
                <TrendingUp className="h-5 w-5" />
                <h4 className="font-bold text-sm">Điểm cần cải thiện</h4>
              </div>
              <ul className="space-y-2 text-xs text-slate-700">
                {result.areasForImprovement.map((a, i) => (
                  <li key={i} className="flex items-start gap-2">
                    <span className="text-amber-600 font-bold">•</span>
                    <span>{a}</span>
                  </li>
                ))}
              </ul>
            </div>
          </div>

          {/* Bottom Action Buttons */}
          <div className="flex flex-wrap items-center justify-between gap-3 pt-4 border-t border-slate-200">
            <Link href={`/assignments/${assignmentId}`}>
              <Button variant="outline" size="sm" className="text-xs gap-1.5">
                <RotateCcw className="h-3.5 w-3.5" />
                <span>Làm lại bài tập</span>
              </Button>
            </Link>

            <div className="flex items-center gap-2">
              <Link href="/analytics">
                <Button variant="subtle" size="sm" className="text-xs">
                  Xem Dashboard phân tích
                </Button>
              </Link>
              {assignment && (
                <Link href={`/courses/${assignment.courseId}/learn/${assignment.lessonId}`}>
                  <Button size="sm" className="bg-indigo-600 hover:bg-indigo-700 text-white text-xs gap-1.5 shadow-xs">
                    <BookOpen className="h-3.5 w-3.5" />
                    <span>Quay lại bài giảng</span>
                  </Button>
                </Link>
              )}
            </div>
          </div>
        </div>
      </div>
      <Footer />
    </div>
  );
}

