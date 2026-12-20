"use client";

import { useCallback, useState } from "react";
import Link from "next/link";
import { Check, RotateCcw, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { AuthorizedAudio, Notice, errMsg } from "@/components/training-data/common";
import { ApiError } from "@/services/api-client";
import { speakingReviewStudent } from "@/services/speaking-review.service";
import type { ReviewStatus, StudentReview } from "@/types/speaking-review";
import { DecisionView, ExcludedWords, ReviewStatusBadge, TeacherFeedbackView, TeacherReviewView, useLive } from "./ReviewParts";
import { STUDENT_STEPS, finishedSteps, isWaiting } from "./status";

export function StepTracker({ status }: { status: ReviewStatus }) {
  const done = finishedSteps(status);
  const bad = status === "AI_FAILED" || status === "ADMIN_REJECTED";
  return (
    <ol className="grid grid-cols-2 gap-2 sm:grid-cols-4" aria-label="Tiến độ bài nộp">
      {STUDENT_STEPS.map((label, i) => {
        const problem = bad && i === (status === "AI_FAILED" ? 1 : 3);
        const complete = i < done && !problem;
        const current = i === done && !problem;
        return (
          <li
            key={label}
            aria-current={current ? "step" : undefined}
            className={`flex items-center gap-2 rounded-lg border px-3 py-2 text-xs font-medium ${
              problem
                ? "border-rose-200 bg-rose-50 text-rose-800"
                : complete
                  ? "border-emerald-200 bg-emerald-50 text-emerald-800"
                  : current
                    ? "border-indigo-300 bg-indigo-50 text-indigo-800"
                    : "border-slate-200 bg-white text-slate-500"
            }`}
          >
            {problem ? <X className="h-3.5 w-3.5 shrink-0" /> : complete ? <Check className="h-3.5 w-3.5 shrink-0" /> : <span className="w-3.5 shrink-0 text-center">{i + 1}</span>}
            {label}
          </li>
        );
      })}
    </ol>
  );
}

/** The failure reason and, when the recording itself is fine, one safe retry (the backend ignores a repeated click). */
export function FailureBox({ detail, onRetried }: { detail: StudentReview; onRetried: () => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  if (!detail.failure) return null;
  const retry = async () => {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await speakingReviewStudent.retryScoring(detail.submissionId);
      onRetried();
    } catch (e) {
      setError(errMsg(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="space-y-3 rounded-xl border border-rose-200 bg-rose-50 p-4" role="alert" data-testid="review-failure">
      <p className="text-sm text-rose-900">{detail.failure.message ?? "AI chưa chấm được bài này."}</p>
      {detail.failure.canRetry ? (
        <Button size="sm" onClick={retry} disabled={busy} className="gap-1.5">
          <RotateCcw className="h-3.5 w-3.5" />
          {busy ? "Đang gửi lại..." : "Thử chấm lại bản ghi này"}
        </Button>
      ) : (
        <Link href="/speaking" className="text-sm font-semibold text-indigo-700 underline">
          Ghi âm bài mới
        </Link>
      )}
      {error && <Notice kind="error">{error}</Notice>}
    </div>
  );
}

/** Progress of ONE submission: under a fresh result and, with `full`, inside the Speaking history (recording, Admin decision, released Teacher review). Renders nothing for a submission made
 *  before reviews existed. */
export function ReviewProgressCard({ submissionId, full = false }: { submissionId: string; full?: boolean }) {
  const load = useCallback(() => speakingReviewStudent.review(submissionId), [submissionId]);
  const audio = useCallback(() => speakingReviewStudent.audio(submissionId), [submissionId]);
  const state = useLive(load, (d) => isWaiting(d.status));
  if (state.loading || (state.error instanceof ApiError && state.error.status === 404)) return null;
  const d = state.data;
  if (!d) return <Notice kind="error">Không tải được tiến độ bài nộp. Xem lại trong mục “Lịch sử”.</Notice>;
  return (
    <section className="space-y-3 rounded-2xl border border-indigo-200 bg-white p-5 shadow-xs" data-testid="review-progress">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-sm font-bold text-slate-900">Tiến độ chấm bài</h3>
        <ReviewStatusBadge status={d.status} />
      </div>
      <StepTracker status={d.status} />
      <FailureBox detail={d} onRetried={state.reload} />
      <ExcludedWords words={d.ai?.excludedWords} />
      {full ? (
        <>
          <AuthorizedAudio load={audio} label="Bản ghi âm của bạn" />
          {d.adminDecision && <DecisionView decision={d.adminDecision} />}
          {d.teacherFeedback && <TeacherFeedbackView feedback={d.teacherFeedback} />}
          {d.teacherReview && <TeacherReviewView review={d.teacherReview} title="Đánh giá của Giáo viên" />}
        </>
      ) : (
        <p className="text-xs text-slate-600">
          Bài được tự động chuyển cho Giáo viên rồi Admin.{" "}
          <Link href="/speaking/history" className="font-semibold text-indigo-700 underline">
            Xem trong Lịch sử
          </Link>
        </p>
      )}
    </section>
  );
}
