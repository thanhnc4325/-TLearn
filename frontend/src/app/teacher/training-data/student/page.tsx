"use client";

import { useCallback, useState } from "react";
import { useRouter } from "next/navigation";
import Link from "next/link";
import { Button } from "@/components/ui/button";
import { Gate, Notice, StatusBadge, TASK_LABEL, TeacherTrainingShell, errMsg, fmtDate, useLoad } from "@/components/training-data/common";
import { trainingDataTeacher } from "@/services/training-data.service";
import { SpeakingReviewQueue } from "@/features/speaking-review/TeacherQueue";
import { LabelingConsentGate } from "@/features/training-data/LabelingConsentGate";
import type { ProgramState, QueueEmptyReason } from "@/types/training-data";

const SLOT_LABEL: Record<string, string> = { review_1: "Đánh giá độc lập #1", review_2: "Đánh giá độc lập #2", adjudication: "Phân xử bất đồng", review: "Review" };

// Module-level so its identity is stable (useLoad refetches whenever the function identity changes).
const loadQueue = () => trainingDataTeacher.queue(0);
const loadOverview = () => trainingDataTeacher.queueOverview();

/** Consent & labeling workflow (2026-12-14): a DIFFERENT message for each reason the backend gives for an empty queue. */
const EMPTY_QUEUE_MESSAGE: Record<QueueEmptyReason, string> = {
  SCHEMA_NOT_READY: "Chương trình gán nhãn chưa được bật trên máy chủ.",
  NOT_PARTICIPATING: "Bạn chưa tham gia chương trình gán nhãn, nên không có bản ghi nào được hiển thị.",
  RECONSENT_REQUIRED: "Nội dung chương trình đã được cập nhật; vui lòng xác nhận lại để tiếp tục nhận bản ghi.",
  NO_PENDING_SAMPLES: "Hiện chưa có bản ghi học viên nào chờ review (chỉ bản ghi mà chính học viên đã đồng ý mới được đưa vào hàng đợi).",
  ALL_PENDING_CLAIMED: "Các bản ghi đang chờ đều đã được giáo viên khác nhận. Bản ghi bị bỏ dở sẽ tự quay lại hàng đợi sau 48 giờ.",
  NOTHING_ASSIGNABLE_TO_YOU: "Các bản ghi còn lại cần một giáo viên khác review độc lập (bạn đã review chúng) hoặc đang chờ Admin chốt tiêu chí so khớp.",
};
const STATE_LABEL: Record<ProgramState, string> = {
  NOT_DECIDED: "Chưa quyết định", GRANTED: "Đang tham gia", DECLINED: "Không tham gia", WITHDRAWN: "Đã rút khỏi chương trình", RECONSENT_REQUIRED: "Cần xác nhận lại",
};

// Filter values are exactly the states the database has (there is no "disputed" state).
const HISTORY_FILTERS: { value: string; label: string }[] = [
  { value: "", label: "Tất cả" },
  { value: "in_review", label: "Đang review" },
  { value: "pending_admin", label: "Chờ Admin" },
  { value: "needs_correction", label: "Cần sửa" },
  { value: "approved", label: "Đã duyệt" },
  { value: "rejected", label: "Đã từ chối" },
  { value: "withdrawn", label: "Học viên đã rút" },
];

function ReviewHistory() {
  const [filter, setFilter] = useState("");
  const load = useCallback(() => trainingDataTeacher.myReviews(filter || undefined), [filter]);
  const state = useLoad(load);
  return (
    <section className="space-y-2 rounded-xl border border-slate-200 bg-white p-5" data-testid="review-history">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-sm font-bold text-slate-900">Lịch sử review của tôi</h3>
        <label className="flex items-center gap-2 text-xs text-slate-600">
          Trạng thái
          <select aria-label="Lọc theo trạng thái" className="h-8 rounded-md border border-slate-200 bg-white px-2 text-xs" value={filter} onChange={(e) => setFilter(e.target.value)}>
            {HISTORY_FILTERS.map((f) => <option key={f.value} value={f.value}>{f.label}</option>)}
          </select>
        </label>
      </div>
      <Gate state={state}>
        {(list) =>
          list.length === 0 ? (
            <p className="text-xs text-slate-400">Không có bản ghi nào ở trạng thái này.</p>
          ) : (
            <ul className="divide-y divide-slate-100">
              {list.map((m) => (
                <li key={m.sample_id} className="flex flex-wrap items-center justify-between gap-2 py-2 text-xs text-slate-700">
                  <span>{TASK_LABEL[m.task]} · {m.language} · {fmtDate(m.created_at)}</span>
                  <span className="flex items-center gap-3">
                    {m.in_review && <span className="rounded bg-amber-50 px-1.5 py-0.5 text-[10px] font-semibold text-amber-700">đang review</span>}
                    <StatusBadge status={m.status} />
                    <Link href={`/teacher/training-data/review/${m.sample_id}`} className="font-medium text-indigo-700 hover:underline">Mở</Link>
                  </span>
                </li>
              ))}
            </ul>
          )
        }
      </Gate>
    </section>
  );
}

export default function StudentReviewQueuePage() {
  return (
    <TeacherTrainingShell
      title="Review bản ghi học viên"
      subtitle="Bài Speaking được tự động chuyển tới để chấm; bên dưới là hàng đợi gán nhãn độc lập. Mọi thông tin học viên đều ẩn danh."
      back={{ href: "/teacher/training-data", label: "Dữ liệu huấn luyện" }}
    >
      <SpeakingReviewQueue />
      <h2 className="pt-2 text-sm font-bold text-slate-900">Gán nhãn độc lập cho dữ liệu huấn luyện AI</h2>
      <LabelingConsentGate>{() => <StudentReviewQueue />}</LabelingConsentGate>
    </TeacherTrainingShell>
  );
}

/** Mounted ONLY when the Teacher's participation consent is effective (the backend enforces the same rule on every request). */
function StudentReviewQueue() {
  const router = useRouter();
  const queue = useLoad(loadQueue);
  const claims = useLoad(trainingDataTeacher.claims);
  const overview = useLoad(loadOverview);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const claim = async (id: string) => {
    setBusy(id);
    setError(null);
    try {
      await trainingDataTeacher.claim(id);
      router.push(`/teacher/training-data/review/${id}`);
    } catch (e) {
      setError(errMsg(e));
      queue.reload();
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="space-y-4">
      <Notice kind="info">
        Chỉ bản ghi mà chính học viên đã đồng ý cho huấn luyện AI mới có trong hàng đợi. Bạn không thấy danh tính học viên và chỉ nghe được bản ghi bạn đã nhận.
      </Notice>
      {error && <Notice kind="error">{error}</Notice>}

      {overview.data && (
        <section className="flex flex-wrap items-center gap-x-4 gap-y-1 rounded-xl border border-slate-200 bg-white px-5 py-3 text-xs text-slate-600" data-testid="participation-status">
          <span>Trạng thái tham gia: <b data-state={overview.data.participation.state}>{STATE_LABEL[overview.data.participation.state]}</b></span>
          <span>Đang nhận: <b>{overview.data.my_active_claims}</b></span>
          <span>Có thể nhận: <b>{overview.data.available_to_claim}</b></span>
          <span>Đã review: <b>{overview.data.my_reviews}</b></span>
          <span className="text-slate-400">Không có phân công tự động: bạn tự nhận bản ghi.</span>
        </section>
      )}

      <section className="space-y-2 rounded-xl border border-slate-200 bg-white p-5">
        <h3 className="text-sm font-bold text-slate-900">Bản ghi tôi đang nhận</h3>
        <Gate state={claims}>
          {(list) =>
            list.length === 0 ? (
              <p className="text-xs text-slate-400">Bạn chưa nhận bản ghi nào.</p>
            ) : (
              <ul className="divide-y divide-slate-100">
                {list.map((c) => (
                  <li key={c.sample_id} className="flex flex-wrap items-center justify-between gap-2 py-2 text-xs text-slate-700">
                    <span>{TASK_LABEL[c.task]} · {c.language} · nhận {fmtDate(c.claimed_at)}</span>
                    <span className="flex items-center gap-3">
                      <StatusBadge status={c.status} />
                      <Link href={`/teacher/training-data/review/${c.sample_id}`} className="font-medium text-indigo-700 hover:underline">Review</Link>
                    </span>
                  </li>
                ))}
              </ul>
            )
          }
        </Gate>
      </section>

      <ReviewHistory />

      <section className="space-y-2 rounded-xl border border-slate-200 bg-white p-5">
        <div className="flex items-center justify-between">
          <h3 className="text-sm font-bold text-slate-900">Hàng đợi chờ review</h3>
          <Button size="sm" variant="outline" onClick={() => { queue.reload(); overview.reload(); }}>Làm mới</Button>
        </div>
        <Gate state={queue}>
          {(list) =>
            list.length === 0 ? (
              <p className="text-xs text-slate-400" data-testid="queue-empty" data-reason={overview.data?.empty_reason ?? ""}>
                {overview.data?.empty_reason ? EMPTY_QUEUE_MESSAGE[overview.data.empty_reason] : "Hiện không có bản ghi nào chờ review."}
              </p>
            ) : (
              <ul className="divide-y divide-slate-100">
                {list.map((q) => (
                  <li key={q.sample_id} className="flex flex-wrap items-center justify-between gap-2 py-2 text-xs text-slate-700">
                    <span>{q.student_ref && <><code data-testid="queue-student-ref">{q.student_ref}</code> · </>}{q.topic && <>{q.topic} · </>}{TASK_LABEL[q.task]} · {q.language} · {fmtDate(q.created_at)}{q.capture_status && <> · <span data-testid="queue-capture-status">{q.capture_status}</span> · <span data-testid="queue-speaker-status">{q.speaker_verification}</span></>}</span>
                    {q.gold_slot && <span className="rounded bg-indigo-50 px-1.5 py-0.5 text-[11px] text-indigo-800" data-testid="queue-gold-slot" data-slot={q.gold_slot}>{SLOT_LABEL[q.gold_slot] ?? q.gold_slot}</span>}
                    <Button size="sm" disabled={busy !== null} onClick={() => claim(q.sample_id)}>
                      {busy === q.sample_id ? "Đang nhận..." : q.gold_slot === "adjudication" ? "Nhận để phân xử" : "Nhận để review"}
                    </Button>
                  </li>
                ))}
              </ul>
            )
          }
        </Gate>
      </section>
    </div>
  );
}
