"use client";

import React, { useCallback, useState } from "react";
import { useAsyncLoad } from "@/hooks/useAsyncLoad";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { assignmentsService } from "@/services/assignments.service";
import { Assignment, TeacherSubmissionListItem } from "@/types/assignment";
import { useAuthStore } from "@/stores/useAuthStore";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import {
  Mic,
  ArrowLeft,
  Send,
  Users,
} from "lucide-react";
import { Footer } from "@/components/layout/Footer";

export default function AssignmentRunnerPage() {
  const params = useParams();
  const router = useRouter();
  const assignmentId = params?.assignmentId as string;

  const { user } = useAuthStore();
  const isTeacherOrAdmin = user?.role === "teacher" || user?.role === "admin";

  const fetchAssignment = useCallback(
    () => assignmentsService.getAssignmentById(assignmentId),
    [assignmentId]
  );
  const {
    data: assignment,
    error: loadError,
    loading: isLoading,
  } = useAsyncLoad<Assignment>(fetchAssignment, "Không thể tải bài tập.", !!assignmentId);

  const fetchSubmissions = useCallback(
    () => assignmentsService.listSubmissions(assignmentId),
    [assignmentId]
  );
  const {
    data: submissionsData,
    error: submissionsError,
    loading: isLoadingSubmissions,
  } = useAsyncLoad<TeacherSubmissionListItem[]>(
    fetchSubmissions,
    "Không thể tải danh sách bài nộp.",
    !!assignmentId && isTeacherOrAdmin
  );
  const submissions: TeacherSubmissionListItem[] = submissionsData ?? [];

  // Writing State
  const [essayText, setEssayText] = useState("");

  // Quiz State
  const [quizAnswers, setQuizAnswers] = useState<Record<string, string>>({});
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState<string | null>(null);

  // Word count helper
  const wordCount = essayText.trim() ? essayText.trim().split(/\s+/).length : 0;

  const handleSubmitWriting = async () => {
    if (!assignment) return;
    setIsSubmitting(true);
    setSubmitError(null);
    try {
      const submission = await assignmentsService.submitWriting(assignment.id, essayText);
      router.push(`/assignments/${assignment.id}/result?submissionId=${submission.id}`);
    } catch (err) {
      setSubmitError(err instanceof Error ? err.message : "Không thể nộp bài. Vui lòng thử lại.");
      setIsSubmitting(false);
    }
  };

  const handleSubmitQuiz = async () => {
    if (!assignment) return;
    setIsSubmitting(true);
    setSubmitError(null);
    try {
      const submission = await assignmentsService.submitQuiz(assignment.id, quizAnswers);
      router.push(`/assignments/${assignment.id}/result?submissionId=${submission.id}`);
    } catch (err) {
      setSubmitError(err instanceof Error ? err.message : "Không thể nộp bài. Vui lòng thử lại.");
      setIsSubmitting(false);
    }
  };

  if (isLoading) {
    return (
      <div className="flex flex-col min-h-screen">
        <div className="flex-1 bg-slate-50 py-16 text-center text-sm text-slate-500">Đang tải bài tập...</div>
        <Footer />
      </div>
    );
  }

  if (loadError || !assignment) {
    return (
      <div className="flex flex-col min-h-screen">
        <div className="flex-1 bg-slate-50 py-16 text-center space-y-3">
          <p className="text-sm text-red-600">{loadError || "Không tìm thấy bài tập."}</p>
          <Link href="/assignments" className="text-xs font-semibold text-indigo-600 hover:underline">
            Quay lại danh sách bài tập
          </Link>
        </div>
        <Footer />
      </div>
    );
  }

  return (
    <div className="flex flex-col min-h-screen">
      <div className="flex-1 bg-slate-50 py-8">
        <div className="mx-auto max-w-4xl px-4 sm:px-6 lg:px-8 space-y-6">
          {/* Back Navigation */}
          <Link
            href="/assignments"
            className="inline-flex items-center gap-1.5 text-xs font-medium text-slate-500 hover:text-slate-900"
          >
            <ArrowLeft className="h-3.5 w-3.5" />
            <span>Quay lại danh sách bài tập</span>
          </Link>

          {/* Header Card */}
          <div className="rounded-2xl border border-slate-200 bg-white p-6 shadow-xs space-y-3">
            <div className="flex items-center justify-between">
              <Badge
                variant={
                  assignment.type === "writing"
                    ? "default"
                    : assignment.type === "speaking"
                    ? "destructive"
                    : "success"
                }
                className="capitalize text-xs"
              >
                {assignment.type === "writing"
                  ? "Bài tập Viết (Writing)"
                  : assignment.type === "speaking"
                  ? "Bài tập Nói (Speaking)"
                  : "Trắc nghiệm (Quiz)"}
              </Badge>
              <span className="text-xs font-bold text-slate-600">
                Thang điểm: {assignment.maxScore}
              </span>
            </div>

            <h1 className="text-xl sm:text-2xl font-bold tracking-tight text-slate-900">
              {assignment.title}
            </h1>

            <div className="rounded-xl border border-slate-100 bg-slate-50 p-4 text-xs text-slate-700 leading-relaxed">
              <p className="font-semibold text-slate-900 mb-1">Yêu cầu đề bài:</p>
              <p>{assignment.instructions}</p>
            </div>
          </div>

          {submitError && (
            <div className="rounded-xl border border-red-200 bg-red-50 p-4 text-xs text-red-700">
              {submitError}
            </div>
          )}

          {/* 1. WRITING ASSIGNMENT UI */}
          {assignment.type === "writing" && (
            <div className="rounded-2xl border border-slate-200 bg-white p-6 shadow-xs space-y-4">
              <div className="flex items-center justify-between text-xs text-slate-500">
                <span>Soạn thảo bài viết của bạn:</span>
                <span className={`font-semibold ${wordCount < 120 ? "text-amber-600" : "text-emerald-600"}`}>
                  {wordCount} / 120-150 từ
                </span>
              </div>

              <textarea
                value={essayText}
                onChange={(e) => setEssayText(e.target.value)}
                rows={8}
                placeholder="Nhập nội dung bài luận của bạn tại đây..."
                className="w-full rounded-xl border border-slate-200 p-4 text-xs sm:text-sm text-slate-800 leading-relaxed focus:border-indigo-500 focus:outline-none"
              />

              <div className="flex items-center justify-between pt-2">
                <span className="text-xs text-slate-400">
                  AI sẽ chấm theo 4 tiêu chí: Ngữ pháp, Từ vựng, Bố cục & Nội dung
                </span>
                <Button
                  onClick={handleSubmitWriting}
                  disabled={isSubmitting || wordCount === 0}
                  className="bg-indigo-600 hover:bg-indigo-700 text-white gap-1.5 shadow-xs"
                >
                  <Send className="h-4 w-4" />
                  <span>{isSubmitting ? "Đang chấm điểm..." : "Nộp bài cho AI chấm"}</span>
                </Button>
              </div>
            </div>
          )}

          {/* 2. SPEAKING ASSIGNMENT — not submittable through this module.
              Real Speaking submissions (recording -> Vosk -> AI evaluation)
              only run through the dedicated /speaking/practice pipeline.
              Rather than duplicate a second, separately-wired recording ->
              grading path here, this type is routed to that real pipeline
              instead of presenting a form the backend cannot actually grade. */}
          {assignment.type === "speaking" && (
            <div className="rounded-2xl border border-slate-200 bg-white p-6 sm:p-8 shadow-xs text-center space-y-4">
              <Mic className="h-10 w-10 text-indigo-400 mx-auto" />
              <h3 className="font-bold text-slate-900 text-base">Bài nói được chấm qua module Luyện Nói</h3>
              <p className="text-xs text-slate-500 max-w-md mx-auto leading-relaxed">
                Bài tập Nói sử dụng cùng pipeline ghi âm → Vosk → AI đánh giá với mục Luyện Nói. Hãy thực hành và nộp bài nói tại đó.
              </p>
              <Link href="/speaking/practice" className="inline-block pt-2">
                <Button size="sm" className="bg-indigo-600 hover:bg-indigo-700 text-white">
                  Đến trang Luyện Nói
                </Button>
              </Link>
            </div>
          )}

          {/* 3. QUIZ ASSIGNMENT UI */}
          {assignment.type === "quiz" && assignment.quizQuestions && (
            <div className="space-y-4">
              {assignment.quizQuestions.map((q, qIndex) => (
                <div
                  key={q.id}
                  className="rounded-2xl border border-slate-200 bg-white p-6 shadow-xs space-y-4"
                >
                  <div className="flex items-start gap-3">
                    <span className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-indigo-100 font-bold text-xs text-indigo-700">
                      {qIndex + 1}
                    </span>
                    <h3 className="font-bold text-slate-900 text-sm sm:text-base leading-snug">
                      {q.question}
                    </h3>
                  </div>

                  <div className="grid grid-cols-1 gap-2 pl-9">
                    {q.options.map((opt) => {
                      const isSelected = quizAnswers[q.id] === opt.id;
                      return (
                        <label
                          key={opt.id}
                          className={`flex items-center gap-3 rounded-xl border p-3 text-xs sm:text-sm font-medium transition-all cursor-pointer ${
                            isSelected
                              ? "border-indigo-600 bg-indigo-50/70 text-indigo-950 font-semibold"
                              : "border-slate-200 hover:bg-slate-50 text-slate-700"
                          }`}
                        >
                          <input
                            type="radio"
                            name={q.id}
                            value={opt.id}
                            checked={isSelected}
                            onChange={() =>
                              setQuizAnswers((prev) => ({ ...prev, [q.id]: opt.id }))
                            }
                            className="text-indigo-600 focus:ring-indigo-500"
                          />
                          <span>{opt.text}</span>
                        </label>
                      );
                    })}
                  </div>
                </div>
              ))}

              <div className="flex justify-end pt-2">
                <Button
                  onClick={handleSubmitQuiz}
                  disabled={isSubmitting || Object.keys(quizAnswers).length < assignment.quizQuestions.length}
                  size="lg"
                  className="bg-indigo-600 hover:bg-indigo-700 text-white gap-2 shadow-xs"
                >
                  <Send className="h-4 w-4" />
                  <span>{isSubmitting ? "Đang chấm..." : "Nộp bài kiểm tra trắc nghiệm"}</span>
                </Button>
              </div>
            </div>
          )}

          {/* 4. TEACHER/ADMIN: submissions list for this assignment */}
          {isTeacherOrAdmin && (
            <div className="rounded-2xl border border-slate-200 bg-white p-6 shadow-xs space-y-4">
              <div className="flex items-center gap-2">
                <Users className="h-5 w-5 text-indigo-600" />
                <h3 className="font-bold text-slate-900 text-base">Bài nộp của học viên</h3>
              </div>

              {isLoadingSubmissions && (
                <p className="text-xs text-slate-500">Đang tải danh sách bài nộp...</p>
              )}
              {submissionsError && <p className="text-xs text-red-600">{submissionsError}</p>}
              {!isLoadingSubmissions && !submissionsError && submissions.length === 0 && (
                <p className="text-xs text-slate-400 italic">Chưa có học viên nào nộp bài này.</p>
              )}

              {submissions.length > 0 && (
                <div className="overflow-x-auto">
                  <table className="w-full text-xs">
                    <thead>
                      <tr className="border-b border-slate-200 text-left text-slate-500">
                        <th className="pb-2 font-semibold">Học viên</th>
                        <th className="pb-2 font-semibold">Trạng thái</th>
                        <th className="pb-2 font-semibold">Điểm AI</th>
                        <th className="pb-2 font-semibold">Điểm ghi đè</th>
                        <th className="pb-2 font-semibold">Nộp lúc</th>
                        <th className="pb-2"></th>
                      </tr>
                    </thead>
                    <tbody>
                      {submissions.map((s) => (
                        <tr key={s.id} className="border-b border-slate-100 last:border-0">
                          <td className="py-2">
                            <div className="font-medium text-slate-800">{s.studentName}</div>
                            <div className="text-slate-400">{s.studentEmail ?? "—"}</div>
                          </td>
                          <td className="py-2 capitalize">{s.status}</td>
                          <td className="py-2">
                            {s.overallScore !== undefined ? `${s.overallScore}/${s.maxScore}` : "—"}
                          </td>
                          <td className="py-2">
                            {s.teacherOverrideScore !== undefined ? s.teacherOverrideScore : "—"}
                          </td>
                          <td className="py-2 text-slate-500">
                            {new Date(s.submittedAt).toLocaleString("vi-VN")}
                          </td>
                          <td className="py-2 text-right">
                            <Link
                              href={`/assignments/${assignmentId}/result?submissionId=${s.id}`}
                              className="text-indigo-600 font-semibold hover:underline"
                            >
                              Xem / Chấm
                            </Link>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          )}
        </div>
      </div>
      <Footer />
    </div>
  );
}

