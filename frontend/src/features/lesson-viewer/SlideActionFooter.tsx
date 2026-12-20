"use client";

// Round 16 (R16-D02): this footer used to link to hard-coded mock ids ("/courses/course-agile-tech",
// "/assignments/assign-writing-01"), kept like/dislike/report in browser memory only and showed
// "sent to the teacher" without sending anything. Every control below now performs its real action:
//   - like / dislike / report -> POST /lessons/{id}/feedback (persisted per user and slide page)
//   - report reason           -> POST /support-requests (lesson + slide page), read by Admin on /admin
//   - previous / next lesson  -> the real lesson order of this course (GET /courses/{id}/lessons)
//   - practice                -> the real assignments of this lesson (GET /assignments?lesson_id=)
//   - mark completed          -> POST /lessons/{id}/complete (students only; updates course progress)
import React, { useEffect, useState } from "react";
import Link from "next/link";
import { ThumbsUp, ThumbsDown, Flag, ArrowLeft, ArrowRight, CheckCircle2, ClipboardList } from "lucide-react";
import { useLessonStore } from "@/stores/useLessonStore";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription, DialogFooter } from "@/components/ui/dialog";
import { lessonsService } from "@/services/lessons.service";
import { coursesService } from "@/services/courses.service";
import { assignmentsService } from "@/services/assignments.service";
import { supportService } from "@/services/support.service";
import type { LessonSummary } from "@/types/lesson";
import type { Assignment } from "@/types/assignment";

interface SlideActionFooterProps {
  courseId: string;
  lessonId: string;
  /** id of the slide page the controls refer to (SlidePage.id) */
  slidePageId?: string;
  initialStatus: "not_started" | "in_progress" | "completed";
  isStudent: boolean;
  /** false for a lesson without a ready slide deck: navigation and completion stay, slide rating/report is hidden */
  hasSlides?: boolean;
}

const errText = (e: unknown, fallback: string) => (e instanceof Error && e.message ? e.message : fallback);

export function SlideActionFooter({ courseId, lessonId, slidePageId, initialStatus, isStudent, hasSlides = true }: SlideActionFooterProps) {
  const { currentPage, slideFeedback, setSlideRating, reportSlide } = useLessonStore();

  const [isReportModalOpen, setIsReportModalOpen] = useState(false);
  const [reportReason, setReportReason] = useState("");
  const [reportSuccess, setReportSuccess] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [status, setStatus] = useState(initialStatus);
  const [lessons, setLessons] = useState<LessonSummary[] | null>(null);
  const [assignments, setAssignments] = useState<Assignment[] | null>(null);

  useEffect(() => {
    let alive = true;
    coursesService.getCourseLessons(courseId).then((l) => alive && setLessons([...l].sort((a, b) => a.orderIndex - b.orderIndex))).catch(() => alive && setLessons([]));
    assignmentsService.getAssignments({ lessonId }).then((a) => alive && setAssignments(a)).catch(() => alive && setAssignments([]));
    return () => {
      alive = false;
    };
  }, [courseId, lessonId]);

  const currentFeedback = slideFeedback[currentPage] || {};
  const idx = lessons ? lessons.findIndex((l) => l.id === lessonId) : -1;
  const prev = idx > 0 && lessons ? lessons[idx - 1] : null;
  const next = idx >= 0 && lessons && idx < lessons.length - 1 ? lessons[idx + 1] : null;
  const practice = assignments && assignments.length > 0 ? assignments[0] : null;

  const rate = async (rating: "like" | "dislike") => {
    setError(null);
    try {
      await lessonsService.updateSlideFeedback(lessonId, currentPage, rating);
      setSlideRating(currentPage, rating); // the server toggles the same way (same rating again = cleared)
    } catch (e) {
      setError(errText(e, "Không lưu được đánh giá. Vui lòng thử lại."));
    }
  };

  const handleReportSubmit = async () => {
    setBusy(true);
    setError(null);
    try {
      await lessonsService.updateSlideFeedback(lessonId, currentPage, "report");
      await supportService.createSupportRequest({ lessonId, slidePageId, message: `[Báo lỗi slide ${currentPage}] ${reportReason.trim()}` });
      reportSlide(currentPage);
      setReportSuccess(true);
      setTimeout(() => {
        setIsReportModalOpen(false);
        setReportSuccess(false);
        setReportReason("");
      }, 1500);
    } catch (e) {
      setError(errText(e, "Không gửi được báo lỗi. Vui lòng thử lại."));
    } finally {
      setBusy(false);
    }
  };

  const markCompleted = async () => {
    setBusy(true);
    setError(null);
    try {
      const p = await lessonsService.completeLesson(lessonId);
      setStatus(p.status);
    } catch (e) {
      setError(errText(e, "Không đánh dấu hoàn thành được. Vui lòng thử lại."));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="mx-auto w-full max-w-4xl px-4 py-4 flex flex-wrap items-center justify-between gap-4 border-t border-slate-200 mt-4 text-xs text-slate-600" data-testid="slide-action-footer">
      {/* Slide Quality Feedback: Like / Dislike / Report */}
      {hasSlides ? (
      <div className="flex items-center gap-1">
        <span className="text-slate-400 mr-1 text-xs">Đánh giá slide:</span>
        <button
          onClick={() => rate("like")}
          title="Thích nội dung slide này"
          data-testid="slide-like"
          className={`flex items-center gap-1 rounded-md px-2.5 py-1.5 border transition-all cursor-pointer ${
            currentFeedback.rating === "like" ? "border-emerald-300 bg-emerald-50 text-emerald-700 font-semibold" : "border-slate-200 hover:bg-slate-50 text-slate-600"
          }`}
        >
          <ThumbsUp className="h-3.5 w-3.5" />
          <span>Hữu ích</span>
        </button>

        <button
          onClick={() => rate("dislike")}
          title="Chưa rõ ràng / cần cải thiện"
          data-testid="slide-dislike"
          className={`flex items-center gap-1 rounded-md px-2.5 py-1.5 border transition-all cursor-pointer ${
            currentFeedback.rating === "dislike" ? "border-red-300 bg-red-50 text-red-700 font-semibold" : "border-slate-200 hover:bg-slate-50 text-slate-600"
          }`}
        >
          <ThumbsDown className="h-3.5 w-3.5" />
          <span>Khó hiểu</span>
        </button>

        <button
          onClick={() => setIsReportModalOpen(true)}
          title="Báo lỗi nội dung slide"
          data-testid="slide-report"
          className={`flex items-center gap-1 rounded-md px-2 py-1.5 border transition-all cursor-pointer ${
            currentFeedback.reported ? "border-amber-300 bg-amber-50 text-amber-700" : "border-slate-200 hover:bg-slate-50 text-slate-500"
          }`}
        >
          <Flag className="h-3.5 w-3.5" />
          <span className="hidden sm:inline">Báo lỗi slide</span>
        </button>
      </div>
      ) : (
        <span />
      )}

      {/* Lesson progress + navigation (real course order) */}
      <div className="flex flex-wrap items-center gap-2">
        {isStudent &&
          (status === "completed" ? (
            <span className="flex items-center gap-1 rounded-md border border-emerald-200 bg-emerald-50 px-2.5 py-1.5 font-semibold text-emerald-700" data-testid="lesson-completed">
              <CheckCircle2 className="h-3.5 w-3.5" /> Đã hoàn thành
            </span>
          ) : (
            <Button variant="outline" size="sm" className="gap-1 text-xs" onClick={markCompleted} disabled={busy} data-testid="lesson-mark-complete">
              <CheckCircle2 className="h-3.5 w-3.5" /> Đánh dấu đã hoàn thành
            </Button>
          ))}

        {prev ? (
          <Link href={`/courses/${courseId}/learn/${prev.id}`} data-testid="lesson-prev">
            <Button variant="outline" size="sm" className="gap-1 text-xs">
              <ArrowLeft className="h-3.5 w-3.5" />
              <span>Bài trước</span>
            </Button>
          </Link>
        ) : (
          <Link href={`/courses/${courseId}`} data-testid="lesson-back-to-course">
            <Button variant="outline" size="sm" className="gap-1 text-xs">
              <ArrowLeft className="h-3.5 w-3.5" />
              <span>Về khóa học</span>
            </Button>
          </Link>
        )}

        {practice && (
          <Link href={`/assignments/${practice.id}`} data-testid="lesson-practice">
            <Button variant="outline" size="sm" className="gap-1 text-xs">
              <ClipboardList className="h-3.5 w-3.5" />
              <span>Bài tập thực hành{assignments && assignments.length > 1 ? ` (${assignments.length})` : ""}</span>
            </Button>
          </Link>
        )}

        {next && (
          <Link href={`/courses/${courseId}/learn/${next.id}`} data-testid="lesson-next">
            <Button size="sm" className="gap-1 bg-indigo-600 hover:bg-indigo-700 text-white text-xs shadow-xs">
              <span>Bài tiếp theo</span>
              <ArrowRight className="h-3.5 w-3.5" />
            </Button>
          </Link>
        )}
      </div>

      {error && !isReportModalOpen && (
        <p className="w-full text-xs text-red-600" role="alert">
          {error}
        </p>
      )}

      {/* Report Modal */}
      <Dialog open={isReportModalOpen} onOpenChange={setIsReportModalOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Báo lỗi nội dung Slide {currentPage}</DialogTitle>
            <DialogDescription>
              Hãy cho chúng tôi biết vấn đề bạn gặp phải (lỗi chính tả, dịch thuật chưa chuẩn, lỗi hiển thị). Báo lỗi được lưu và gửi tới quản trị viên để xử lý.
            </DialogDescription>
          </DialogHeader>

          {reportSuccess ? (
            <div className="flex flex-col items-center justify-center py-6 text-center text-emerald-600">
              <CheckCircle2 className="h-10 w-10 mb-2" />
              <p className="font-semibold text-sm">Cảm ơn bạn! Báo lỗi đã được ghi nhận.</p>
            </div>
          ) : (
            <div className="space-y-3 py-2">
              <textarea
                value={reportReason}
                onChange={(e) => setReportReason(e.target.value)}
                placeholder="Mô tả chi tiết lỗi trên slide này..."
                maxLength={1900}
                data-testid="slide-report-reason"
                className="w-full rounded-md border border-slate-200 p-3 text-xs focus:border-indigo-500 focus:outline-none min-h-[90px]"
              />
              {error && <p className="text-xs text-red-600" role="alert">{error}</p>}
            </div>
          )}

          {!reportSuccess && (
            <DialogFooter>
              <Button variant="outline" size="sm" onClick={() => setIsReportModalOpen(false)}>
                Hủy
              </Button>
              <Button size="sm" onClick={handleReportSubmit} disabled={!reportReason.trim() || busy} data-testid="slide-report-submit">
                Gửi báo lỗi
              </Button>
            </DialogFooter>
          )}
        </DialogContent>
      </Dialog>
    </div>
  );
}
