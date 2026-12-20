"use client";

import React, { useCallback, useEffect, useState } from "react";
import { useAsyncLoad } from "@/hooks/useAsyncLoad";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useAuthStore } from "@/stores/useAuthStore";
import { assignmentsService } from "@/services/assignments.service";
import { Assignment, TeacherSubmissionListItem } from "@/types/assignment";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { ArrowLeft, ClipboardCheck } from "lucide-react";
import { Footer } from "@/components/layout/Footer";

const TYPE_LABEL: Record<string, string> = {
  writing: "Viết",
  speaking: "Nói",
  quiz: "Trắc nghiệm",
};

export default function TeacherAssignmentSubmissionsPage() {
  const params = useParams();
  const assignmentId = params?.assignmentId as string;
  const { user, hydrate } = useAuthStore();
  const isTeacherOrAdmin = user?.role === "teacher" || user?.role === "admin";

  const [isRoleReady, setIsRoleReady] = useState(false);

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

  const fetchAssignment = useCallback(
    () =>
      Promise.all([
        assignmentsService.getAssignmentById(assignmentId),
        assignmentsService.listSubmissions(assignmentId),
      ]),
    [assignmentId]
  );
  const { data, error, loading: isLoading } = useAsyncLoad(
    fetchAssignment,
    "Không thể tải danh sách bài nộp.",
    isRoleReady && isTeacherOrAdmin && !!assignmentId
  );
  const assignment: Assignment | null = data ? data[0] : null;
  const submissions: TeacherSubmissionListItem[] = data ? data[1] : [];


  if (!isRoleReady || (isLoading && !error)) {
    return (
      <div className="flex flex-col min-h-screen">
        <div className="flex-1 bg-slate-50 py-16 text-center text-sm text-slate-500">Đang tải...</div>
        <Footer />
      </div>
    );
  }

  if (!isTeacherOrAdmin) {
    return (
      <div className="flex flex-col min-h-screen">
        <div className="flex-1 bg-slate-50 py-16">
          <div className="mx-auto max-w-lg px-4 text-center space-y-4">
            <h1 className="text-2xl font-bold text-slate-900">Trang này dành cho giảng viên</h1>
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

  if (error && !assignment) {
    return (
      <div className="flex flex-col min-h-screen">
        <div className="flex-1 bg-slate-50 py-16 text-center space-y-3">
          <p className="text-sm text-red-600">{error}</p>
          <Link href="/teacher/courses" className="text-xs font-semibold text-indigo-600 hover:underline">
            Quay lại Khóa Học Của Tôi
          </Link>
        </div>
        <Footer />
      </div>
    );
  }

  return (
    <div className="flex flex-col min-h-screen">
      <div className="flex-1 bg-slate-50 py-10">
        <div className="mx-auto max-w-5xl px-4 sm:px-6 lg:px-8 space-y-6">
          <Link
            href={assignment ? `/teacher/courses/${assignment.courseId}` : "/teacher/courses"}
            className="inline-flex items-center gap-1.5 text-xs font-medium text-slate-500 hover:text-slate-900"
          >
            <ArrowLeft className="h-3.5 w-3.5" />
            <span>Quay lại khóa học</span>
          </Link>

          <div className="rounded-xl border border-slate-200 bg-white p-6 shadow-xs space-y-1">
            <div className="flex items-center gap-2">
              <h1 className="text-xl font-bold text-slate-900">{assignment?.title}</h1>
              {assignment && (
                <Badge variant="default" className="text-xs">
                  {TYPE_LABEL[assignment.type] || assignment.type}
                </Badge>
              )}
            </div>
            <p className="text-xs text-slate-500">{assignment?.instructions}</p>
            {assignment && (
              <p className="text-xs text-slate-400">Thang điểm tối đa: {assignment.maxScore}</p>
            )}
          </div>

          <div className="rounded-xl border border-slate-200 bg-white shadow-xs">
            <div className="border-b border-slate-100 px-6 py-4">
              <h2 className="font-bold text-slate-900 text-lg">Bài nộp ({submissions.length})</h2>
            </div>

            {error && (
              <div className="mx-6 mt-4 rounded-lg border border-red-200 bg-red-50 p-3 text-xs text-red-700">{error}</div>
            )}

            {submissions.length === 0 ? (
              <div className="p-8 text-center text-sm text-slate-400">Chưa có học viên nộp bài tập này.</div>
            ) : (
              <div className="overflow-x-auto" /* R-05: many columns -- scrolls sideways inside the card on narrow screens instead of crushing the cells */>
                <table className="w-full min-w-[40rem] text-xs">
                  <thead className="bg-slate-50 text-slate-500 border-b border-slate-100">
                    <tr>
                      <th className="text-left font-semibold px-6 py-3">Học viên</th>
                      <th className="text-left font-semibold px-6 py-3">Email</th>
                      <th className="text-left font-semibold px-6 py-3">Trạng thái</th>
                      <th className="text-left font-semibold px-6 py-3">Điểm AI</th>
                      <th className="text-left font-semibold px-6 py-3">Điểm ghi đè</th>
                      <th className="text-left font-semibold px-6 py-3">Nộp lúc</th>
                      <th className="text-right font-semibold px-6 py-3">Hành động</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {submissions.map((s) => (
                      <tr key={s.id}>
                        <td className="px-6 py-3 font-semibold text-slate-800">{s.studentName}</td>
                        <td className="px-6 py-3 text-slate-500">{s.studentEmail ?? "—"}</td>
                        <td className="px-6 py-3">
                          <Badge variant={s.status === "graded" ? "success" : "warning"} className="text-xs">
                            {s.status === "graded" ? "Đã chấm" : "Đang chờ"}
                          </Badge>
                        </td>
                        <td className="px-6 py-3 text-slate-600">
                          {s.overallScore !== undefined && s.maxScore !== undefined
                            ? `${s.overallScore}/${s.maxScore}`
                            : "—"}
                        </td>
                        <td className="px-6 py-3 text-slate-600">
                          {s.teacherOverrideScore !== undefined ? (
                            <Badge variant="warning" className="text-xs">{s.teacherOverrideScore}</Badge>
                          ) : (
                            "—"
                          )}
                        </td>
                        <td className="px-6 py-3 text-slate-400">
                          {new Date(s.submittedAt).toLocaleString("vi-VN")}
                        </td>
                        <td className="px-6 py-3 text-right">
                          <Link href={`/assignments/${assignmentId}/result?submissionId=${s.id}`}>
                            <Button size="sm" variant="outline" className="text-xs h-8 gap-1.5" disabled={s.status !== "graded"}>
                              <ClipboardCheck className="h-3.5 w-3.5" />
                              {s.status === "graded" ? "Xem & Chấm điểm" : "Đang chờ AI chấm"}
                            </Button>
                          </Link>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </div>
      </div>
      <Footer />
    </div>
  );
}
