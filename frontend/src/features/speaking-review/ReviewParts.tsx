"use client";

import { useEffect, useRef, useState, type ReactNode } from "react";
import { Badge } from "@/components/ui/badge";
import { ErrorState, LoadingState } from "@/components/dashboard/states";
import { fmtDate } from "@/components/training-data/common";
import { formatScore } from "@/lib/score-format";
import type { AdminDecision, AiResult, TeacherAssessment, ReviewStatus } from "@/types/speaking-review";
import { RUBRIC, signed, statusOf } from "./status";

export function ReviewStatusBadge({ status }: { status: ReviewStatus }) {
  const s = statusOf(status);
  return (
    <Badge variant={s.tone} data-testid="review-status" data-status={status}>
      {s.label}
    </Badge>
  );
}

/** Loads once and, while `poll(data)` is true, again every few seconds without flashing the page. The last good data stays visible if a refresh fails. */
export function useLive<T>(load: () => Promise<T>, poll: (data: T) => boolean, ms = 5000) {
  const [state, setState] = useState<{ load: unknown; data: T | null; error: Error | null } | null>(null);
  const [nonce, setNonce] = useState(0);
  const pollRef = useRef(poll);
  useEffect(() => {
    pollRef.current = poll;
  });
  useEffect(() => {
    let stopped = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const tick = async () => {
      let again = true;
      try {
        const data = await load();
        if (stopped) return;
        setState({ load, data, error: null });
        again = pollRef.current(data);
      } catch (e) {
        if (stopped) return;
        setState((prev) => ({ load, data: prev?.load === load ? prev.data : null, error: e as Error }));
        again = false;
      }
      if (!stopped && again) timer = setTimeout(tick, ms);
    };
    void tick();
    return () => {
      stopped = true;
      if (timer) clearTimeout(timer);
    };
  }, [load, nonce, ms]);
  const current = state?.load === load ? state : null;
  return { data: current?.data ?? null, error: current?.error ?? null, loading: current === null, reload: () => setNonce((n) => n + 1) };
}

export function LiveView<T>({ state, children }: { state: { data: T | null; error: Error | null; loading: boolean; reload: () => void }; children: (data: T) => ReactNode }) {
  if (state.loading) return <LoadingState className="py-12" />;
  if (state.data === null)
    return (
      <ErrorState
        className="py-12"
        message={state.error?.message ?? "Không tải được dữ liệu."}
        action={
          <button onClick={state.reload} className="text-xs font-medium text-indigo-700 hover:underline">
            Thử lại
          </button>
        }
      />
    );
  return <>{children(state.data)}</>;
}

export function Section({ title, aside, tone = "slate", children, testId }: { title: string; aside?: ReactNode; tone?: "slate" | "indigo" | "emerald"; children: ReactNode; testId?: string }) {
  const border = { slate: "border-slate-200", indigo: "border-indigo-200", emerald: "border-emerald-200" }[tone];
  return (
    <section className={`space-y-4 rounded-2xl border ${border} bg-white p-5 shadow-xs`} data-testid={testId}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-base font-bold text-slate-900">{title}</h2>
        {aside}
      </div>
      {children}
    </section>
  );
}

/** What the AI produced: the one stored result, never recomputed. */
export function AiEvaluationView({ ai }: { ai: AiResult }) {
  const ev = ai.evaluation;
  return (
    <Section
      title="AI chấm (bản gốc, không sửa được)"
      tone="indigo"
      testId="review-ai-evaluation"
      aside={
        <span className="text-lg font-extrabold text-indigo-700" data-testid="review-ai-overall">
          {formatScore(ev.overallScore)} / {formatScore(ev.maxScore)}
        </span>
      }
    >
      <dl className="grid gap-3 sm:grid-cols-2">
        {RUBRIC.map((r) => {
          const item = ev.rubricBreakdown.find((i) => i.category === r.key);
          return (
            <div key={r.key} className="rounded-xl bg-indigo-50/60 p-3" data-testid={`review-ai-${r.key}`}>
              <dt className="text-xs text-slate-600">{r.label}</dt>
              <dd className="text-base font-bold text-slate-900">{item ? `${formatScore(item.score)} / ${formatScore(item.maxScore)}` : "—"}</dd>
              {item?.feedback && <p className="mt-1 text-xs leading-relaxed text-slate-600">{item.feedback}</p>}
            </div>
          );
        })}
      </dl>
      {ev.scoring && (
        <p className="text-xs text-slate-600">
          Bài đọc theo câu mẫu: điểm tổng = độ chính xác từ ({formatScore(ev.scoring.wordMatch.score)}/50) + bốn tiêu chí quy đổi ({formatScore(ev.scoring.rubric.score)}/50). Bốn ô trên là điểm gốc của từng tiêu chí.
        </p>
      )}
      <p className="whitespace-pre-wrap text-sm leading-relaxed text-slate-700">{ev.overallFeedback}</p>
      {ev.suggestions.length > 0 && (
        <ul className="list-disc space-y-1 pl-5 text-sm text-slate-700">
          {ev.suggestions.map((s, i) => (
            <li key={i}>{s}</li>
          ))}
        </ul>
      )}
      <ExcludedWords words={ai.excludedWords} />
      <p className="text-xs text-slate-500">
        Mô hình: <span data-testid="review-ai-model">{ai.model?.name ?? "không rõ"}</span> · chấm lúc {fmtDate(ai.evaluatedAt)}
      </p>
    </Section>
  );
}

/** The verification words stay in the recording and the transcript, but the AI does not grade them. */
export function ExcludedWords({ words }: { words: string[] | undefined }) {
  if (!words?.length) return null;
  return (
    <p className="text-xs text-slate-600" data-testid="review-excluded-words">
      AI không chấm phần đọc từ xác nhận phiên thu âm (Vosk nghe thành: “{words.join(" ")}”).
    </p>
  );
}

/** What a Student sees of the Teacher's work after a rejection: the written feedback only. */
export function TeacherFeedbackView({ feedback }: { feedback: { feedback: string; submittedAt: string | null } }) {
  return (
    <Section title="Nhận xét của Giáo viên" tone="emerald" testId="review-teacher-feedback">
      <p className="whitespace-pre-wrap text-sm text-slate-700">{feedback.feedback}</p>
      <p className="text-xs text-slate-500">Gửi lúc {fmtDate(feedback.submittedAt)}</p>
    </Section>
  );
}

export function TeacherReviewView({ review, title = "Giáo viên chấm" }: { review: TeacherAssessment; title?: string }) {
  return (
    <Section
      title={title}
      tone="emerald"
      testId="review-teacher-evaluation"
      aside={<span className="text-lg font-extrabold text-emerald-700">{formatScore(review.overall)} / 100</span>}
    >
      <dl className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        {RUBRIC.map((r) => (
          <div key={r.key} className="rounded-xl bg-emerald-50/60 p-3">
            <dt className="text-xs text-slate-600">{r.label}</dt>
            <dd className="text-base font-bold text-slate-900">
              {formatScore(review.scores[r.key])} / {r.max}
            </dd>
            {review.difference && <p className="mt-1 text-xs text-slate-500">So với AI: {signed(review.difference[r.key])}</p>}
          </div>
        ))}
      </dl>
      {review.difference && <p className="text-xs text-slate-600">Chênh lệch tổng bốn tiêu chí so với AI: {signed(review.difference.total)}</p>}
      <div className="flex flex-wrap gap-1.5">
        {review.labels.map((l) => (
          <Badge key={l.key} variant="outline">
            {l.text}
          </Badge>
        ))}
      </div>
      {review.explanation && (
        <div>
          <h3 className="text-xs font-semibold text-slate-700">Giải thích điểm (nội bộ)</h3>
          <p className="whitespace-pre-wrap text-sm text-slate-700">{review.explanation}</p>
        </div>
      )}
      <div>
        <h3 className="text-xs font-semibold text-slate-700">Nhận xét cho học viên</h3>
        <p className="whitespace-pre-wrap text-sm text-slate-700">{review.feedback}</p>
      </div>
      <p className="text-xs text-slate-500">
        Gửi lúc {fmtDate(review.submittedAt)} · đánh giá của một giáo viên, không phải nhãn chuẩn
      </p>
    </Section>
  );
}

const DECISION_TEXT: Record<AdminDecision["decision"], string> = { APPROVE: "Duyệt", REJECT: "Từ chối", REQUEST_REVISION: "Yêu cầu chấm lại" };

export function DecisionView({ decision }: { decision: AdminDecision }) {
  return (
    <div className="rounded-xl border border-slate-200 bg-slate-50 p-3 text-sm" data-testid="review-admin-decision">
      <p className="font-semibold text-slate-900">
        Quyết định của Admin{decision.round ? ` (vòng ${decision.round})` : ""}: {DECISION_TEXT[decision.decision]}
      </p>
      {decision.explanation && <p className="mt-1 whitespace-pre-wrap text-slate-700">{decision.explanation}</p>}
      <p className="mt-1 text-xs text-slate-500">{fmtDate(decision.decidedAt)}</p>
    </div>
  );
}

export function TranscriptView({ text, duration }: { text: string | null; duration: number | null }) {
  return (
    <div>
      <h3 className="text-xs font-semibold text-slate-700">Transcript (Vosk){duration ? ` · ${Math.round(duration)} giây` : ""}</h3>
      <p className="whitespace-pre-wrap text-sm leading-relaxed text-slate-800" data-testid="review-transcript">
        {text || "Chưa có transcript."}
      </p>
    </div>
  );
}
