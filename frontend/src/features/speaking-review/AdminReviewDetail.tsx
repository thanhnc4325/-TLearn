"use client";

import { useCallback, useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { AuthorizedAudio, Notice, errMsg, fmtDate } from "@/components/training-data/common";
import { AiEvaluationView, DecisionView, ReviewStatusBadge, LiveView, Section, TeacherReviewView, TranscriptView, useLive } from "@/features/speaking-review/ReviewParts";
import { blockedReason } from "@/features/training-data/eligibility-labels";
import { STAGES, isWaiting, statusOf } from "@/features/speaking-review/status";
import { speakingReviewAdmin } from "@/services/speaking-review.service";
import type { AdminReviewData, ReviewDecision } from "@/types/speaking-review";

const ACTOR: Record<string, string> = { student: "Học viên", teacher: "Giáo viên", admin: "Admin", system: "Hệ thống" };
const WORKER: Record<AdminReviewData["job"]["worker"], string> = { idle: "không có việc cho bài này", running: "đang xử lý", waiting: "chưa nhận việc", unknown: "không đọc được" };
const SPEAKING: Record<string, string> = { processing: "đang chấm", completed: "hoàn thành", failed: "thất bại" };

function DecisionForm({ id, onDone }: { id: string; onDone: () => void }) {
  const [why, setWhy] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const decide = async (decision: ReviewDecision) => {
    if (busy) return;
    if (decision !== "APPROVE" && why.trim().length < 10) {
      setError("Hãy ghi rõ lý do (ít nhất 10 ký tự) khi từ chối hoặc yêu cầu chấm lại.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await speakingReviewAdmin.decide(id, decision, why);
      onDone();
    } catch (e) {
      setError(errMsg(e));
      setBusy(false);
    }
  };
  return (
    <Section title="Quyết định của Admin" testId="review-decision-form">
      <label className="block space-y-1 text-xs font-medium text-slate-700">
        Lý do (bắt buộc khi từ chối hoặc yêu cầu chấm lại; học viên xem được lý do của quyết định cuối)
        <Textarea name="decision-reason" value={why} onChange={(e) => setWhy(e.target.value)} maxLength={4000} />
      </label>
      {error && <Notice kind="error">{error}</Notice>}
      <div className="flex flex-wrap gap-2">
        <Button onClick={() => decide("APPROVE")} disabled={busy}>
          Duyệt
        </Button>
        <Button variant="destructive" onClick={() => decide("REJECT")} disabled={busy}>
          Từ chối
        </Button>
        <Button variant="outline" onClick={() => decide("REQUEST_REVISION")} disabled={busy}>
          Yêu cầu chấm lại
        </Button>
      </div>
    </Section>
  );
}

/** Opened in a dialog of Training Data > Dữ liệu học viên. */
export function AdminReviewDetail({ id }: { id: string }) {
  const load = useCallback(() => speakingReviewAdmin.detail(id), [id]);
  const audio = useCallback(() => speakingReviewAdmin.audio(id), [id]);
  const state = useLive(load, (d) => isWaiting(d.status));
  const [error, setError] = useState<string | null>(null);
  const act = async (fn: (id: string) => Promise<unknown>) => {
    setError(null);
    try {
      await fn(id);
    } catch (e) {
      setError(errMsg(e));
    }
    state.reload();
  };
  return (
    <LiveView state={state}>
      {(d) => {
        const facts: [string, string][] = [
          ["Mã bài nộp", d.submissionId],
          ["Mã học viên", d.studentRef],
          ["Trạng thái chấm AI", `${SPEAKING[d.job.speakingStatus] ?? d.job.speakingStatus} · lần ${d.job.attempts}`],
          ["Worker", WORKER[d.job.worker]],
          ["Phân công Giáo viên", d.teacherAssignment.assigned ? fmtDate(d.teacherAssignment.at) : "chưa"],
          ["Giáo viên đã chấm", d.reviews.length ? `${d.reviews.length} vòng` : "chưa"],
          ["Phân công Admin", d.adminAssignment.assigned ? fmtDate(d.adminAssignment.at) : "chưa"],
          ["Bước thành công gần nhất", d.lastSuccess ? `${statusOf(d.lastSuccess.status).label} · ${fmtDate(d.lastSuccess.at)}` : "—"],
        ];
        return (
          <div className="space-y-5">
            <Section title={d.topic} aside={<ReviewStatusBadge status={d.status} />}>
              <p className="text-xs text-slate-500">Nộp lúc {fmtDate(d.submittedAt)}</p>
              <dl className="grid gap-x-6 gap-y-1.5 text-sm sm:grid-cols-2" data-testid="review-facts">
                {facts.map(([k, v]) => (
                  <div key={k} className="flex flex-wrap gap-x-2">
                    <dt className="text-slate-500">{k}:</dt>
                    <dd className="break-all font-medium text-slate-900">{v}</dd>
                  </div>
                ))}
              </dl>
              {d.failure && (
                <Notice kind="error">
                  {d.failure.message ?? d.failure.code} <span className="text-slate-500">({d.failure.code})</span>
                </Notice>
              )}
              {d.canRecover && (
                <Button size="sm" variant="outline" onClick={() => act(speakingReviewAdmin.recover)}>
                  {d.status === "AI_FAILED" ? "Chấm AI lại" : "Thử phân công lại"}
                </Button>
              )}
              <AuthorizedAudio load={audio} label="Bản ghi âm gốc" />
              <TranscriptView text={d.transcript} duration={d.durationSeconds} />
            </Section>
            {d.status === "WAITING_FOR_ADMIN" && (
              <Button onClick={() => act(speakingReviewAdmin.start)} data-testid="review-start-admin">
                Bắt đầu xét duyệt
              </Button>
            )}
            {error && <Notice kind="error">{error}</Notice>}
            {d.status === "ADMIN_REVIEWING" && <DecisionForm key={d.round} id={id} onDone={state.reload} />}
            {[...d.decisions].reverse().map((x, i) => (
              <DecisionView key={i} decision={x} />
            ))}
            <div className="grid items-start gap-5 lg:grid-cols-2">
              {d.ai && <AiEvaluationView ai={d.ai} />}
              <div className="space-y-5">
                {[...d.reviews].reverse().map((r) => (
                  <TeacherReviewView key={r.round} review={r} title={`Giáo viên chấm (vòng ${r.round})`} />
                ))}
              </div>
            </div>
            <Section
              title="Điều kiện đưa vào dataset"
              testId="review-dataset"
              aside={<Badge variant={d.dataset.state === "eligible" ? "success" : "warning"}>{d.dataset.state === "eligible" ? "Đủ điều kiện" : "Chưa đủ điều kiện"}</Badge>}
            >
              <p className="text-xs text-slate-600">
                Duyệt bài ở đây là kết luận việc chấm bài cho học viên, không biến bản ghi thành dữ liệu huấn luyện. Muốn vào dataset, bản ghi phải qua đủ các điều kiện riêng bên dưới.
              </p>
              <ol className="grid gap-2 text-xs sm:grid-cols-2 lg:grid-cols-4" data-testid="review-stages">
                {STAGES.map((s) => (
                  <li key={s.key} data-stage={s.key} data-done={d.stages[s.key]} className={`rounded-lg border px-3 py-2 ${d.stages[s.key] ? "border-emerald-200 bg-emerald-50 text-emerald-800" : "border-slate-200 text-slate-600"}`}>
                    <span className="block font-medium">{s.label}</span>
                    {d.stages[s.key] ? "Có" : "Chưa"}
                  </li>
                ))}
              </ol>
              {d.dataset.reasons.length > 0 && (
                <ul className="list-disc space-y-1 pl-5 text-sm text-slate-700">
                  {d.dataset.reasons.map((r) => (
                    <li key={r.code} data-code={r.code}>
                      {blockedReason(r)}
                    </li>
                  ))}
                </ul>
              )}
              {d.dataset.sampleId && <p className="text-xs text-slate-600">Mẫu huấn luyện {d.dataset.sampleId.slice(0, 8)} · có trong {d.dataset.versions} phiên bản dataset. Xem ở tab “Mẫu huấn luyện”.</p>}
            </Section>
            <Section title="Nhật ký đầy đủ">
              <ol className="space-y-2 text-sm" data-testid="review-events">
                {d.events.map((e, i) => (
                  <li key={i} className="flex flex-wrap items-baseline justify-between gap-x-3 border-b border-slate-100 pb-2 last:border-0">
                    <span>
                      <span className="font-medium text-slate-900">{statusOf(e.to).label}</span> <span className="text-slate-500">· {ACTOR[e.actor] ?? e.actor}</span>
                      {e.note && !e.note.startsWith("DEMO_") && <span className="block text-xs text-slate-600">{e.note}</span>}
                      {e.failureCode && <span className="block text-xs text-rose-700">Mã lỗi: {e.failureCode}</span>}
                    </span>
                    <span className="text-xs text-slate-500">{fmtDate(e.at)}</span>
                  </li>
                ))}
              </ol>
              {d.job.runs.length > 0 && (
                <details className="text-xs text-slate-600">
                  <summary className="cursor-pointer font-medium">Các lần chạy mô hình ({d.job.runs.length})</summary>
                  <ul className="mt-2 space-y-1">
                    {d.job.runs.map((r, i) => (
                      <li key={i}>
                        {fmtDate(r.startedAt)} · {r.status}
                        {r.latencyMs !== null ? ` · ${(r.latencyMs / 1000).toFixed(1)} giây` : ""}
                        {r.error ? ` · ${r.error}` : ""}
                      </li>
                    ))}
                  </ul>
                </details>
              )}
            </Section>
          </div>
        );
      }}
    </LiveView>
  );
}
