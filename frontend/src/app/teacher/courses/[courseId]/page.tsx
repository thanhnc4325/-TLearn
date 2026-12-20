"use client";

import React, { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useAuthStore } from "@/stores/useAuthStore";
import { coursesService } from "@/services/courses.service";
import { lessonsService } from "@/services/lessons.service";
import { analyticsService } from "@/services/analytics.service";
import { assignmentsService } from "@/services/assignments.service";
import { Course, CourseLevel, RosterStudent } from "@/types/course";
import { LessonSummary } from "@/types/lesson";
import { CourseAnalytics } from "@/types/analytics";
import { Assignment, AssignmentType, QuizQuestion } from "@/types/assignment";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Input } from "@/components/ui/input";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogDescription,
  DialogFooter,
} from "@/components/ui/dialog";
import { ArrowLeft, Plus, Upload, FileCheck2, Loader2, ClipboardList } from "lucide-react";
import { Footer } from "@/components/layout/Footer";
import { CourseAiQuestionLog } from "@/features/analytics/CourseAiQuestionLog";

const SELECT_CLASS =
  "h-9 w-full rounded-md border border-slate-200 bg-white px-2.5 text-xs shadow-sm focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-indigo-500";

const SLIDE_STATUS_LABEL: Record<string, string> = {
  processing: "Đang xử lý...",
  ready: "Sẵn sàng",
  failed: "Lỗi xử lý",
};

export default function TeacherCourseManagePage() {
  const params = useParams();
  const courseId = params?.courseId as string;
  const { user, hydrate } = useAuthStore();
  const isTeacherOrAdmin = user?.role === "teacher" || user?.role === "admin";

  const [isRoleReady, setIsRoleReady] = useState(false);
  const [course, setCourse] = useState<Course | null>(null);
  const [lessons, setLessons] = useState<LessonSummary[]>([]);
  const [roster, setRoster] = useState<RosterStudent[]>([]);
  const [assignments, setAssignments] = useState<Assignment[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [classAnalytics, setClassAnalytics] = useState<CourseAnalytics | null>(null);
  const [isLoadingAnalytics, setIsLoadingAnalytics] = useState(true);
  const [analyticsError, setAnalyticsError] = useState<string | null>(null);

  // Course edit
  const [editTitle, setEditTitle] = useState("");
  const [editDescription, setEditDescription] = useState("");
  const [editLevel, setEditLevel] = useState<CourseLevel>("beginner");
  const [isSavingCourse, setIsSavingCourse] = useState(false);
  const [courseSaveError, setCourseSaveError] = useState<string | null>(null);
  const [courseSaved, setCourseSaved] = useState(false);

  // Create lesson
  const [isCreateLessonOpen, setIsCreateLessonOpen] = useState(false);
  const [newLessonTitle, setNewLessonTitle] = useState("");
  const [newLessonDescription, setNewLessonDescription] = useState("");
  const [isCreatingLesson, setIsCreatingLesson] = useState(false);
  const [createLessonError, setCreateLessonError] = useState<string | null>(null);

  // Create assignment
  const [isCreateAssignmentOpen, setIsCreateAssignmentOpen] = useState(false);
  const [newAssignmentLessonId, setNewAssignmentLessonId] = useState("");
  const [newAssignmentType, setNewAssignmentType] = useState<AssignmentType>("writing");
  const [newAssignmentTitle, setNewAssignmentTitle] = useState("");
  const [newAssignmentInstructions, setNewAssignmentInstructions] = useState("");
  const [newAssignmentMaxScore, setNewAssignmentMaxScore] = useState(100);
  const [newAssignmentWordCountMin, setNewAssignmentWordCountMin] = useState<number | "">("");
  const [newQuizQuestions, setNewQuizQuestions] = useState<QuizQuestion[]>([]);
  const [isCreatingAssignment, setIsCreatingAssignment] = useState(false);
  const [createAssignmentError, setCreateAssignmentError] = useState<string | null>(null);

  // Slide upload / status per lesson
  const [uploadingLessonId, setUploadingLessonId] = useState<string | null>(null);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const [slideStatusByLesson, setSlideStatusByLesson] = useState<Record<string, string>>({});
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const pendingUploadLessonId = useRef<string | null>(null);
  const pollIntervalRef = useRef<ReturnType<typeof setInterval> | null>(null);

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

  // fetchData sets state only from async callbacks (safe to call from an
  // effect); loadData is the explicit "reload with spinners" entry point.
  const fetchData = () => {
    Promise.all([
      coursesService.getCourseById(courseId),
      coursesService.getCourseLessons(courseId),
      coursesService.getCourseRoster(courseId),
      assignmentsService.getAssignments({ courseId }),
    ])
      .then(([courseResult, lessonsResult, rosterResult, assignmentsResult]) => {
        setError(null);
        if (courseResult) {
          setCourse(courseResult);
          setEditTitle(courseResult.title);
          setEditDescription(courseResult.description);
          setEditLevel(courseResult.level);
        }
        setLessons(lessonsResult);
        setRoster(rosterResult);
        setAssignments(assignmentsResult);
      })
      .catch((err) => setError(err instanceof Error ? err.message : "Không thể tải khóa học."))
      .finally(() => setIsLoading(false));

    analyticsService
      .getCourseAnalytics(courseId)
      .then((data) => {
        setAnalyticsError(null);
        setClassAnalytics(data);
      })
      .catch((err) =>
        setAnalyticsError(err instanceof Error ? err.message : "Không thể tải phân tích lớp học.")
      )
      .finally(() => setIsLoadingAnalytics(false));
  };

  const loadData = () => {
    setIsLoading(true);
    setIsLoadingAnalytics(true);
    fetchData();
  };

  useEffect(() => {
    if (!isRoleReady || !isTeacherOrAdmin || !courseId) return;
    fetchData();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isRoleReady, isTeacherOrAdmin, courseId]);

  useEffect(() => {
    return () => {
      if (pollIntervalRef.current) clearInterval(pollIntervalRef.current);
    };
  }, []);

  const handleSaveCourse = async (e: React.FormEvent) => {
    e.preventDefault();
    setIsSavingCourse(true);
    setCourseSaveError(null);
    try {
      const updated = await coursesService.updateCourse(courseId, {
        title: editTitle,
        description: editDescription,
        level: editLevel,
      });
      setCourse(updated);
      setCourseSaved(true);
      setTimeout(() => setCourseSaved(false), 2000);
    } catch (err) {
      setCourseSaveError(err instanceof Error ? err.message : "Không thể lưu thay đổi.");
    } finally {
      setIsSavingCourse(false);
    }
  };

  const handleCreateLesson = async (e: React.FormEvent) => {
    e.preventDefault();
    setIsCreatingLesson(true);
    setCreateLessonError(null);
    try {
      const created = await lessonsService.createLesson(courseId, {
        title: newLessonTitle,
        description: newLessonDescription,
        orderIndex: lessons.length,
      });
      setLessons((prev) => [...prev, created]);
      setIsCreateLessonOpen(false);
      setNewLessonTitle("");
      setNewLessonDescription("");
    } catch (err) {
      setCreateLessonError(err instanceof Error ? err.message : "Không thể tạo bài học.");
    } finally {
      setIsCreatingLesson(false);
    }
  };

  const resetAssignmentForm = () => {
    setNewAssignmentLessonId("");
    setNewAssignmentType("writing");
    setNewAssignmentTitle("");
    setNewAssignmentInstructions("");
    setNewAssignmentMaxScore(100);
    setNewAssignmentWordCountMin("");
    setNewQuizQuestions([]);
    setCreateAssignmentError(null);
  };

  const addQuizQuestion = () => {
    const qId = `q${newQuizQuestions.length + 1}-${Date.now()}`;
    const optionIds = [0, 1, 2, 3].map((i) => `${qId}-opt${i}`);
    setNewQuizQuestions((prev) => [
      ...prev,
      {
        id: qId,
        question: "",
        options: optionIds.map((id) => ({ id, text: "" })),
        explanation: "",
        correctOptionId: optionIds[0],
      },
    ]);
  };

  const updateQuizQuestion = (index: number, patch: Partial<QuizQuestion>) => {
    setNewQuizQuestions((prev) => prev.map((q, i) => (i === index ? { ...q, ...patch } : q)));
  };

  const updateQuizOptionText = (qIndex: number, optIndex: number, text: string) => {
    setNewQuizQuestions((prev) =>
      prev.map((q, i) =>
        i !== qIndex
          ? q
          : { ...q, options: q.options.map((o, j) => (j === optIndex ? { ...o, text } : o)) }
      )
    );
  };

  const removeQuizQuestion = (index: number) => {
    setNewQuizQuestions((prev) => prev.filter((_, i) => i !== index));
  };

  const handleCreateAssignment = async (e: React.FormEvent) => {
    e.preventDefault();
    setCreateAssignmentError(null);

    if (!newAssignmentLessonId) {
      setCreateAssignmentError("Vui lòng chọn bài học.");
      return;
    }
    if (newAssignmentType === "quiz") {
      if (newQuizQuestions.length === 0) {
        setCreateAssignmentError("Bài trắc nghiệm cần ít nhất 1 câu hỏi.");
        return;
      }
      for (const q of newQuizQuestions) {
        if (!q.question.trim() || q.options.some((o) => !o.text.trim())) {
          setCreateAssignmentError("Mỗi câu hỏi và tất cả lựa chọn phải có nội dung.");
          return;
        }
      }
    }

    setIsCreatingAssignment(true);
    try {
      const created = await assignmentsService.createAssignment({
        lessonId: newAssignmentLessonId,
        type: newAssignmentType,
        title: newAssignmentTitle,
        instructions: newAssignmentInstructions,
        maxScore: newAssignmentMaxScore,
        wordCountMin: newAssignmentType === "writing" && newAssignmentWordCountMin !== ""
          ? Number(newAssignmentWordCountMin)
          : undefined,
        quizQuestions: newAssignmentType === "quiz" ? newQuizQuestions : undefined,
      });
      setAssignments((prev) => [...prev, created]);
      setIsCreateAssignmentOpen(false);
      resetAssignmentForm();
    } catch (err) {
      setCreateAssignmentError(err instanceof Error ? err.message : "Không thể tạo bài tập.");
    } finally {
      setIsCreatingAssignment(false);
    }
  };

  const startPolling = (lessonId: string) => {
    if (pollIntervalRef.current) clearInterval(pollIntervalRef.current);
    pollIntervalRef.current = setInterval(async () => {
      try {
        const status = await lessonsService.getSlideUploadStatus(lessonId);
        setSlideStatusByLesson((prev) => ({ ...prev, [lessonId]: status.status }));
        if (status.status === "ready" || status.status === "failed") {
          if (pollIntervalRef.current) clearInterval(pollIntervalRef.current);
          if (status.status === "ready") loadData();
        }
      } catch {
        if (pollIntervalRef.current) clearInterval(pollIntervalRef.current);
      }
    }, 3000);
  };

  const handlePickFile = (lessonId: string) => {
    pendingUploadLessonId.current = lessonId;
    fileInputRef.current?.click();
  };

  const handleFileSelected = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    const lessonId = pendingUploadLessonId.current;
    e.target.value = "";
    if (!file || !lessonId) return;

    setUploadingLessonId(lessonId);
    setUploadError(null);
    try {
      const status = await lessonsService.uploadSlides(lessonId, file);
      setSlideStatusByLesson((prev) => ({ ...prev, [lessonId]: status.status }));
      startPolling(lessonId);
    } catch (err) {
      setUploadError(err instanceof Error ? err.message : "Không thể tải lên slide.");
    } finally {
      setUploadingLessonId(null);
    }
  };

  if (!isRoleReady || (isTeacherOrAdmin && isLoading && !error)) {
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

  if (error && !course) {
    return (
      <div className="flex flex-col min-h-screen">
        <div className="flex-1 bg-slate-50 py-16 text-center text-sm text-red-600">{error}</div>
        <Footer />
      </div>
    );
  }

  return (
    <div className="flex flex-col min-h-screen">
      <div className="flex-1 bg-slate-50 py-10">
        <div className="mx-auto max-w-5xl px-4 sm:px-6 lg:px-8 space-y-6">
          <Link href="/teacher/courses" className="inline-flex items-center gap-1.5 text-xs font-medium text-slate-500 hover:text-slate-900">
            <ArrowLeft className="h-3.5 w-3.5" />
            <span>{user?.role === "admin" ? "Quay lại Quản Lý Khóa Học" : "Quay lại Khóa Học Của Tôi"}</span>
          </Link>

          {error && (
            <div className="rounded-xl border border-red-200 bg-red-50 p-4 text-xs text-red-700">{error}</div>
          )}

          {/* Course edit form */}
          <div className="rounded-xl border border-slate-200 bg-white p-6 shadow-xs space-y-4">
            <h2 className="font-bold text-slate-900 text-lg">Thông tin khóa học</h2>
            <form onSubmit={handleSaveCourse} className="space-y-3">
              <div className="space-y-1">
                <label className="text-xs font-semibold text-slate-700">Tên khóa học</label>
                <Input value={editTitle} onChange={(e) => setEditTitle(e.target.value)} required />
              </div>
              <div className="space-y-1">
                <label className="text-xs font-semibold text-slate-700">Mô tả</label>
                <textarea
                  value={editDescription}
                  onChange={(e) => setEditDescription(e.target.value)}
                  className="w-full rounded-md border border-slate-200 p-2.5 text-xs min-h-[80px] focus:border-indigo-500 focus:outline-none"
                />
              </div>
              <div className="space-y-1 max-w-xs">
                <label className="text-xs font-semibold text-slate-700">Cấp độ</label>
                <select className={SELECT_CLASS} value={editLevel} onChange={(e) => setEditLevel(e.target.value as CourseLevel)}>
                  <option value="beginner">Cơ bản</option>
                  <option value="intermediate">Trung cấp</option>
                  <option value="advanced">Nâng cao</option>
                </select>
              </div>
              {courseSaveError && <p className="text-xs text-red-600">{courseSaveError}</p>}
              <div className="flex items-center gap-3">
                <Button type="submit" size="sm" disabled={isSavingCourse} className="bg-indigo-600 hover:bg-indigo-700 text-white text-xs">
                  {isSavingCourse ? "Đang lưu..." : "Lưu thay đổi"}
                </Button>
                {courseSaved && <span className="text-xs text-emerald-600 font-semibold">Đã lưu!</span>}
              </div>
            </form>
          </div>

          {/* Lessons management */}
          <div className="rounded-xl border border-slate-200 bg-white shadow-xs">
            <div className="flex items-center justify-between border-b border-slate-100 px-6 py-4">
              <h2 className="font-bold text-slate-900 text-lg">Bài học ({lessons.length})</h2>
              <Button size="sm" className="bg-indigo-600 hover:bg-indigo-700 text-white text-xs gap-1.5" onClick={() => setIsCreateLessonOpen(true)}>
                <Plus className="h-3.5 w-3.5" />
                Tạo bài học mới
              </Button>
            </div>

            {uploadError && (
              <div className="mx-6 mt-4 rounded-lg border border-red-200 bg-red-50 p-3 text-xs text-red-700">{uploadError}</div>
            )}

            {lessons.length === 0 ? (
              <div className="p-8 text-center text-sm text-slate-400">Chưa có bài học nào.</div>
            ) : (
              <div className="divide-y divide-slate-100">
                {lessons.map((lesson) => {
                  const liveStatus = slideStatusByLesson[lesson.id];
                  const isUploading = uploadingLessonId === lesson.id;
                  return (
                    <div key={lesson.id} className="flex items-center justify-between gap-4 px-6 py-4">
                      <div className="min-w-0">
                        <div className="flex items-center gap-2">
                          <span className="font-semibold text-slate-800 text-sm truncate">{lesson.title}</span>
                          {lesson.totalSlides > 0 && (
                            <Badge variant="success" className="text-xs shrink-0">{lesson.totalSlides} slide</Badge>
                          )}
                          {liveStatus && (
                            <Badge variant={liveStatus === "ready" ? "success" : liveStatus === "failed" ? "destructive" : "warning"} className="text-xs shrink-0">
                              {SLIDE_STATUS_LABEL[liveStatus] || liveStatus}
                            </Badge>
                          )}
                        </div>
                        <p className="text-xs text-slate-400 truncate">{lesson.description}</p>
                      </div>
                      <div className="flex items-center gap-2 shrink-0">
                        <Link href={`/courses/${courseId}/learn/${lesson.id}`}>
                          <Button size="sm" variant="outline" className="text-xs h-8 gap-1.5">
                            <FileCheck2 className="h-3.5 w-3.5" />
                            Xem
                          </Button>
                        </Link>
                        <Button
                          size="sm"
                          variant="outline"
                          disabled={isUploading}
                          onClick={() => handlePickFile(lesson.id)}
                          className="text-xs h-8 gap-1.5"
                        >
                          {isUploading ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Upload className="h-3.5 w-3.5" />}
                          {isUploading ? "Đang tải..." : "Tải slide"}
                        </Button>
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </div>

          {/* Assignments management */}
          <div className="rounded-xl border border-slate-200 bg-white shadow-xs">
            <div className="flex items-center justify-between border-b border-slate-100 px-6 py-4">
              <h2 className="font-bold text-slate-900 text-lg">Bài tập ({assignments.length})</h2>
              <Button
                size="sm"
                className="bg-indigo-600 hover:bg-indigo-700 text-white text-xs gap-1.5"
                disabled={lessons.length === 0}
                onClick={() => {
                  resetAssignmentForm();
                  setNewAssignmentLessonId(lessons[0]?.id ?? "");
                  setIsCreateAssignmentOpen(true);
                }}
              >
                <Plus className="h-3.5 w-3.5" />
                Tạo bài tập mới
              </Button>
            </div>

            {lessons.length === 0 ? (
              <div className="p-8 text-center text-sm text-slate-400">Hãy tạo bài học trước khi tạo bài tập.</div>
            ) : assignments.length === 0 ? (
              <div className="p-8 text-center text-sm text-slate-400">Chưa có bài tập nào.</div>
            ) : (
              <div className="divide-y divide-slate-100">
                {assignments.map((a) => {
                  const lesson = lessons.find((l) => l.id === a.lessonId);
                  return (
                    <div key={a.id} className="flex items-center justify-between gap-4 px-6 py-4">
                      <div className="min-w-0">
                        <div className="flex items-center gap-2">
                          <span className="font-semibold text-slate-800 text-sm truncate">{a.title}</span>
                          <Badge variant="default" className="text-xs shrink-0">
                            {a.type === "writing" ? "Viết" : a.type === "speaking" ? "Nói" : "Trắc nghiệm"}
                          </Badge>
                        </div>
                        <p className="text-xs text-slate-400 truncate">
                          {lesson ? lesson.title : "Bài học không xác định"} · Thang điểm {a.maxScore}
                        </p>
                      </div>
                      <Link href={`/teacher/assignments/${a.id}`} className="shrink-0">
                        <Button size="sm" variant="outline" className="text-xs h-8 gap-1.5">
                          <ClipboardList className="h-3.5 w-3.5" />
                          Bài nộp &amp; Chấm điểm
                        </Button>
                      </Link>
                    </div>
                  );
                })}
              </div>
            )}
          </div>

          {/* Class-level analytics (Teacher) — real data, honest empty state */}
          <div className="rounded-xl border border-slate-200 bg-white shadow-xs p-6 space-y-4">
            <h2 className="font-bold text-slate-900 text-lg">Phân tích lớp học</h2>
            {isLoadingAnalytics && (
              <p className="text-xs text-slate-500">Đang tải phân tích lớp học...</p>
            )}
            {analyticsError && <p className="text-xs text-red-600">{analyticsError}</p>}
            {!isLoadingAnalytics && !analyticsError && classAnalytics && (
              <>
                <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
                  <div className="rounded-lg bg-slate-50 p-3 text-center">
                    <div className="text-xl font-bold text-slate-900">{classAnalytics.totalStudents}</div>
                    <div className="text-xs text-slate-500">Học viên</div>
                  </div>
                  <div className="rounded-lg bg-slate-50 p-3 text-center">
                    <div className="text-xl font-bold text-slate-900">
                      {classAnalytics.averageProgressPercent.toFixed(0)}%
                    </div>
                    <div className="text-xs text-slate-500">Tiến độ TB</div>
                  </div>
                  <div className="rounded-lg bg-slate-50 p-3 text-center">
                    <div className="text-xl font-bold text-slate-900">
                      {classAnalytics.completedLessonsTotal}
                    </div>
                    <div className="text-xs text-slate-500">Lượt hoàn thành bài</div>
                  </div>
                  <div className="rounded-lg bg-slate-50 p-3 text-center">
                    <div className="text-xl font-bold text-slate-900">
                      {classAnalytics.overallScore > 0 ? `${classAnalytics.overallScore.toFixed(0)}%` : "—"}
                    </div>
                    <div className="text-xs text-slate-500">Điểm TB bài chấm</div>
                  </div>
                </div>

                {classAnalytics.skillBreakdown.length > 0 && (
                  <div className="flex flex-wrap gap-2">
                    {classAnalytics.skillBreakdown.map((s) => (
                      <Badge key={s.skill} variant="default" className="text-xs">
                        {s.skill}: {s.score.toFixed(0)}/100 (mục tiêu {s.benchmark})
                      </Badge>
                    ))}
                  </div>
                )}

                {(classAnalytics.grammarWeaknesses.length > 0 ||
                  classAnalytics.vocabularyWeaknesses.length > 0) && (
                  <div className="text-xs text-slate-600 space-y-1">
                    <p className="font-semibold text-slate-700">Lỗi phổ biến của cả lớp:</p>
                    <ul className="space-y-0.5">
                      {[...classAnalytics.grammarWeaknesses, ...classAnalytics.vocabularyWeaknesses]
                        .slice(0, 5)
                        .map((w) => (
                          <li key={w.id}>
                            • {w.topic} ({w.errorCount} lượt mắc lỗi)
                          </li>
                        ))}
                    </ul>
                  </div>
                )}

                {classAnalytics.totalStudents === 0 && (
                  <p className="text-xs text-slate-400 italic">
                    Chưa có học viên đăng ký khóa học này.
                  </p>
                )}
              </>
            )}
          </div>

          {/* Round 16: AI tutor question log (Requirements 2.2 / 7) */}
          <CourseAiQuestionLog courseId={courseId} />

          {/* Student roster */}
          <div className="rounded-xl border border-slate-200 bg-white shadow-xs">
            <div className="border-b border-slate-100 px-6 py-4">
              <h2 className="font-bold text-slate-900 text-lg">Học viên đã đăng ký ({roster.length})</h2>
            </div>
            {roster.length === 0 ? (
              <div className="p-8 text-center text-sm text-slate-400">Chưa có học viên nào đăng ký khóa học này.</div>
            ) : (
              <div className="overflow-x-auto" /* R-05: many columns -- scrolls sideways inside the card on narrow screens instead of crushing the cells */>
                <table className="w-full min-w-[40rem] text-xs">
                  <thead className="bg-slate-50 text-slate-500 border-b border-slate-100">
                    <tr>
                      <th className="text-left font-semibold px-6 py-3">Học viên</th>
                      <th className="text-left font-semibold px-6 py-3">Email</th>
                      <th className="text-left font-semibold px-6 py-3">Ngày đăng ký</th>
                      <th className="text-left font-semibold px-6 py-3">Tiến độ</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {roster.map((s) => (
                      <tr key={s.userId}>
                        <td className="px-6 py-3 font-semibold text-slate-800">{s.fullName}</td>
                        <td className="px-6 py-3 text-slate-500">{s.email ?? "—"}</td>
                        <td className="px-6 py-3 text-slate-400">{new Date(s.enrolledAt).toLocaleDateString("vi-VN")}</td>
                        <td className="px-6 py-3">
                          <div className="flex items-center gap-2">
                            <div className="h-1.5 w-24 rounded-full bg-slate-100 overflow-hidden">
                              <div
                                className="h-full bg-indigo-600"
                                style={{ width: `${Math.min(100, s.progressPercent)}%` }}
                              />
                            </div>
                            <span className="text-slate-600 font-medium">
                              {Math.round(s.progressPercent)}% ({s.completedLessonsCount} bài)
                            </span>
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>

          <input
            ref={fileInputRef}
            type="file"
            accept=".pdf,.pptx,.md"
            className="hidden"
            onChange={handleFileSelected}
          />
        </div>
      </div>
      <Footer />

      <Dialog open={isCreateLessonOpen} onOpenChange={setIsCreateLessonOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Tạo bài học mới</DialogTitle>
            <DialogDescription>Sau khi tạo, bạn có thể tải lên slide (PDF/PPTX/Markdown) cho bài học này.</DialogDescription>
          </DialogHeader>
          <form onSubmit={handleCreateLesson} className="space-y-3 py-2">
            <div className="space-y-1">
              <label className="text-xs font-semibold text-slate-700">Tên bài học</label>
              <Input value={newLessonTitle} onChange={(e) => setNewLessonTitle(e.target.value)} required />
            </div>
            <div className="space-y-1">
              <label className="text-xs font-semibold text-slate-700">Mô tả</label>
              <textarea
                value={newLessonDescription}
                onChange={(e) => setNewLessonDescription(e.target.value)}
                className="w-full rounded-md border border-slate-200 p-2.5 text-xs min-h-[70px] focus:border-indigo-500 focus:outline-none"
              />
            </div>
            {createLessonError && <p className="text-xs text-red-600">{createLessonError}</p>}
            <DialogFooter>
              <Button type="button" variant="outline" size="sm" onClick={() => setIsCreateLessonOpen(false)}>
                Hủy
              </Button>
              <Button type="submit" size="sm" disabled={isCreatingLesson}>
                {isCreatingLesson ? "Đang tạo..." : "Tạo bài học"}
              </Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>

      <Dialog open={isCreateAssignmentOpen} onOpenChange={setIsCreateAssignmentOpen}>
        <DialogContent className="max-w-lg max-h-[85vh] overflow-y-auto">
          <DialogHeader>
            <DialogTitle>Tạo bài tập mới</DialogTitle>
            <DialogDescription>Gắn bài tập vào một bài học cụ thể trong khóa học này.</DialogDescription>
          </DialogHeader>
          <form onSubmit={handleCreateAssignment} className="space-y-3 py-2">
            <div className="space-y-1">
              <label className="text-xs font-semibold text-slate-700">Bài học</label>
              <select
                className={SELECT_CLASS}
                value={newAssignmentLessonId}
                onChange={(e) => setNewAssignmentLessonId(e.target.value)}
                required
              >
                {lessons.map((l) => (
                  <option key={l.id} value={l.id}>{l.title}</option>
                ))}
              </select>
            </div>
            <div className="space-y-1">
              <label className="text-xs font-semibold text-slate-700">Loại bài tập</label>
              <select
                className={SELECT_CLASS}
                value={newAssignmentType}
                onChange={(e) => setNewAssignmentType(e.target.value as AssignmentType)}
              >
                <option value="writing">Viết (Writing)</option>
                <option value="quiz">Trắc nghiệm (Quiz)</option>
              </select>
              <p className="text-xs text-slate-400">
                Bài tập Nói (Speaking) được tạo riêng qua luồng AI Speaking Partner, không tạo ở đây.
              </p>
            </div>
            <div className="space-y-1">
              <label className="text-xs font-semibold text-slate-700">Tên bài tập</label>
              <Input value={newAssignmentTitle} onChange={(e) => setNewAssignmentTitle(e.target.value)} required />
            </div>
            <div className="space-y-1">
              <label className="text-xs font-semibold text-slate-700">Hướng dẫn / Đề bài</label>
              <textarea
                value={newAssignmentInstructions}
                onChange={(e) => setNewAssignmentInstructions(e.target.value)}
                className="w-full rounded-md border border-slate-200 p-2.5 text-xs min-h-[70px] focus:border-indigo-500 focus:outline-none"
                required
              />
            </div>
            <div className="grid grid-cols-2 gap-3">
              <div className="space-y-1">
                <label className="text-xs font-semibold text-slate-700">Thang điểm tối đa</label>
                <Input
                  type="number"
                  min={1}
                  value={newAssignmentMaxScore}
                  onChange={(e) => setNewAssignmentMaxScore(Number(e.target.value))}
                  required
                />
              </div>
              {newAssignmentType === "writing" && (
                <div className="space-y-1">
                  <label className="text-xs font-semibold text-slate-700">Số từ tối thiểu (tùy chọn)</label>
                  <Input
                    type="number"
                    min={0}
                    value={newAssignmentWordCountMin}
                    onChange={(e) =>
                      setNewAssignmentWordCountMin(e.target.value === "" ? "" : Number(e.target.value))
                    }
                  />
                </div>
              )}
            </div>

            {newAssignmentType === "quiz" && (
              <div className="space-y-3 rounded-lg border border-slate-200 p-3">
                <div className="flex items-center justify-between">
                  <span className="text-xs font-semibold text-slate-700">Câu hỏi ({newQuizQuestions.length})</span>
                  <Button type="button" size="sm" variant="outline" className="text-xs h-7 gap-1" onClick={addQuizQuestion}>
                    <Plus className="h-3 w-3" /> Thêm câu hỏi
                  </Button>
                </div>
                {newQuizQuestions.map((q, qIndex) => (
                  <div key={q.id} className="space-y-2 rounded-md bg-slate-50 p-3">
                    <div className="flex items-center justify-between gap-2">
                      <Input
                        value={q.question}
                        placeholder={`Câu hỏi ${qIndex + 1}`}
                        onChange={(e) => updateQuizQuestion(qIndex, { question: e.target.value })}
                        className="text-xs"
                        required
                      />
                      <Button
                        type="button"
                        size="sm"
                        variant="outline"
                        className="h-8 shrink-0 text-xs text-red-600"
                        onClick={() => removeQuizQuestion(qIndex)}
                      >
                        Xóa
                      </Button>
                    </div>
                    {q.options.map((opt, optIndex) => (
                      <div key={opt.id} className="flex items-center gap-2">
                        <input
                          type="radio"
                          name={`correct-${q.id}`}
                          checked={q.correctOptionId === opt.id}
                          onChange={() => updateQuizQuestion(qIndex, { correctOptionId: opt.id })}
                        />
                        <Input
                          value={opt.text}
                          placeholder={`Lựa chọn ${optIndex + 1}`}
                          onChange={(e) => updateQuizOptionText(qIndex, optIndex, e.target.value)}
                          className="text-xs"
                          required
                        />
                      </div>
                    ))}
                    <Input
                      value={q.explanation}
                      placeholder="Giải thích đáp án (tùy chọn)"
                      onChange={(e) => updateQuizQuestion(qIndex, { explanation: e.target.value })}
                      className="text-xs"
                    />
                  </div>
                ))}
              </div>
            )}

            {createAssignmentError && <p className="text-xs text-red-600">{createAssignmentError}</p>}
            <DialogFooter>
              <Button type="button" variant="outline" size="sm" onClick={() => setIsCreateAssignmentOpen(false)}>
                Hủy
              </Button>
              <Button type="submit" size="sm" disabled={isCreatingAssignment}>
                {isCreatingAssignment ? "Đang tạo..." : "Tạo bài tập"}
              </Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>
    </div>
  );
}
