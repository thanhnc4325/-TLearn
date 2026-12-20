"use client";

import Link from "next/link";
import { fmtDate } from "@/components/training-data/common";
import { LiveView, ReviewStatusBadge, useLive } from "@/features/speaking-review/ReviewParts";
import { formatScore } from "@/lib/score-format";
import { speakingReviewTeacher } from "@/services/speaking-review.service";
import { ApiError } from "@/services/api-client";
import type { StaffItem } from "@/types/speaking-review";

function List({ items, testId }: { items: StaffItem[]; testId: string }) {
  return (
    <ul className="space-y-2" data-testid={testId}>
      {items.map((i) => (
        <li key={i.submissionId}>
          <Link href={`/teacher/training-data/student/${i.submissionId}`} className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-200 bg-white p-4 shadow-xs transition-colors hover:border-indigo-300">
            <span className="min-w-0 flex-1">
              <span className="block truncate text-sm font-semibold text-slate-900">{i.topic}</span>
              <span className="text-xs text-slate-500">
                {i.studentRef} · nộp {fmtDate(i.submittedAt)}
                {i.round > 1 ? ` · vòng ${i.round}` : ""}
              </span>
            </span>
            {i.aiOverall !== null && (
              <span className="text-sm font-bold text-indigo-700">
                AI {formatScore(i.aiOverall)}/{formatScore(i.aiMax ?? 100)}
              </span>
            )}
            <ReviewStatusBadge status={i.status} />
          </Link>
        </li>
      ))}
    </ul>
  );
}

/** Speaking submissions routed to this Teacher. They arrive by themselves after the AI result; the blind gold-label queue below it on the page is a separate step with its own consent. */
export function SpeakingReviewQueue() {
  const state = useLive(speakingReviewTeacher.queue, () => true, 8000);
  // another Teacher than the designated one has no such queue: the page keeps its other sections
  if (state.error instanceof ApiError && (state.error.status === 403 || state.error.status === 404)) return null;
  return (
    <section className="space-y-3 rounded-xl border border-slate-200 bg-white p-5" data-testid="speaking-review-queue">
      <div>
        <h3 className="text-sm font-bold text-slate-900">Bài mới từ Speaking</h3>
        <p className="mt-0.5 text-xs text-slate-500">Tự động chuyển tới bạn sau khi AI chấm xong. Đây là đánh giá của một giáo viên cho học viên, không phải nhãn chuẩn để huấn luyện AI.</p>
      </div>
      <LiveView state={state}>
        {(d) => {
          const open = d.items.filter((i) => i.open);
          const done = d.items.filter((i) => !i.open);
          return (
            <div className="space-y-4">
              <h4 className="text-xs font-semibold text-slate-700">Cần chấm ({d.openCount})</h4>
              {open.length ? <List items={open} testId="review-teacher-open" /> : <p className="text-xs text-slate-500">Không có bài nào đang chờ. Bài mới tự xuất hiện sau khi AI chấm xong.</p>}
              {done.length > 0 && (
                <details>
                  <summary className="cursor-pointer text-xs font-semibold text-slate-700">Đã gửi cho Admin ({done.length})</summary>
                  <div className="mt-2">
                    <List items={done} testId="review-teacher-done" />
                  </div>
                </details>
              )}
            </div>
          );
        }}
      </LiveView>
    </section>
  );
}
