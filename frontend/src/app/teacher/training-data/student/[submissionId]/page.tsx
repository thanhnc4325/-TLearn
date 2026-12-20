"use client";

import { use, useCallback, useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { AuthorizedAudio, Notice, TeacherTrainingShell, errMsg, fmtDate } from "@/components/training-data/common";
import { AiEvaluationView, DecisionView, ReviewStatusBadge, LiveView, Section, TeacherReviewView, TranscriptView, useLive } from "@/features/speaking-review/ReviewParts";
import { RUBRIC, reviewProblem, toggleLabel } from "@/features/speaking-review/status";
import { speakingReviewTeacher } from "@/services/speaking-review.service";
import type { TeacherReviewData, RubricKey } from "@/types/speaking-review";

const EMPTY: Record<RubricKey, string> = { content: "", grammar: "", vocabulary: "", fluency: "" };
const num = (v: string) => Number(v.trim().replace(",", "."));

function ReviewForm({ detail, onSent }: { detail: TeacherReviewData; onSent: () => void }) {
  const [scores, setScores] = useState(EMPTY);
  const [labels, setLabels] = useState<string[]>([]);
  const [explanation, setExplanation] = useState("");
  const [feedback, setFeedback] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const total = RUBRIC.reduce((s, r) => s + (Number.isFinite(num(scores[r.key])) ? num(scores[r.key]) : 0), 0);
  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (busy) return;
    const problem = reviewProblem(scores, labels, explanation, feedback);
    setError(problem);
    if (problem) return;
    setBusy(true);
    try {
      await speakingReviewTeacher.assess(detail.submissionId, {
        content: num(scores.content),
        grammar: num(scores.grammar),
        vocabulary: num(scores.vocabulary),
        fluency: num(scores.fluency),
        labels,
        explanation,
        feedback,
      });
      onSent();
    } catch (err) {
      setError(errMsg(err));
      setBusy(false);
    }
  };

  return (
    <Section title="Giáo viên chấm" tone="emerald" aside={<span className="text-lg font-extrabold text-emerald-700">{Math.round(total * 100) / 100} / 100</span>}>
      <form onSubmit={submit} className="space-y-4" data-testid="review-review-form" noValidate>
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
          {RUBRIC.map((r) => (
            <label key={r.key} className="space-y-1 text-xs font-medium text-slate-700">
              {r.label} (0–{r.max})
              <Input inputMode="decimal" name={r.key} value={scores[r.key]} onChange={(e) => setScores({ ...scores, [r.key]: e.target.value })} />
            </label>
          ))}
        </div>
        <fieldset>
          <legend className="mb-1.5 text-xs font-medium text-slate-700">Nhãn</legend>
          <div className="flex flex-wrap gap-2">
            {detail.labels.map((l) => (
              <label key={l.key} className={`cursor-pointer rounded-full border px-3 py-1.5 text-xs ${labels.includes(l.key) ? "border-emerald-500 bg-emerald-50 text-emerald-900" : "border-slate-200 text-slate-700"}`}>
                <input type="checkbox" className="mr-1.5 accent-emerald-600" checked={labels.includes(l.key)} onChange={() => setLabels(toggleLabel(labels, l.key))} />
                {l.text}
              </label>
            ))}
          </div>
        </fieldset>
        <label className="block space-y-1 text-xs font-medium text-slate-700">
          Giải thích điểm (chỉ Admin xem)
          <Textarea name="explanation" value={explanation} onChange={(e) => setExplanation(e.target.value)} maxLength={4000} />
        </label>
        <label className="block space-y-1 text-xs font-medium text-slate-700">
          Nhận xét cho học viên
          <Textarea name="feedback" value={feedback} onChange={(e) => setFeedback(e.target.value)} maxLength={4000} />
        </label>
        {error && <Notice kind="error">{error}</Notice>}
        <Button type="submit" disabled={busy}>
          {busy ? "Đang gửi..." : "Gửi đánh giá cho Admin"}
        </Button>
      </form>
    </Section>
  );
}

function Detail({ id }: { id: string }) {
  const load = useCallback(() => speakingReviewTeacher.detail(id), [id]);
  const audio = useCallback(() => speakingReviewTeacher.audio(id), [id]);
  const state = useLive(load, () => false);
  const [error, setError] = useState<string | null>(null);
  const start = async () => {
    setError(null);
    try {
      await speakingReviewTeacher.start(id);
      state.reload();
    } catch (e) {
      setError(errMsg(e));
    }
  };
  return (
    <LiveView state={state}>
      {(d) => (
        <div className="space-y-5">
          <Section title={d.topic} aside={<ReviewStatusBadge status={d.status} />}>
            <p className="text-xs text-slate-500">
              {d.studentRef} · nộp {fmtDate(d.submittedAt)} · phân công {fmtDate(d.assignedAt)}
            </p>
            <AuthorizedAudio load={audio} label="Bản ghi âm gốc của học viên" />
            <TranscriptView text={d.transcript} duration={d.durationSeconds} />
          </Section>
          {d.decisions.map((x, i) => (
            <DecisionView key={i} decision={x} />
          ))}
          {d.status !== "TEACHER_REVIEWING" && d.canReview && (
            <div className="space-y-2">
              <Button onClick={start} data-testid="review-start-review">
                {d.status === "REVISION_REQUESTED" ? "Chấm lại" : "Bắt đầu chấm"}
              </Button>
              {error && <Notice kind="error">{error}</Notice>}
            </div>
          )}
          {d.status === "TEACHER_REVIEWING" && <ReviewForm key={d.round} detail={d} onSent={state.reload} />}
          {d.status === "WAITING_FOR_ADMIN" && <Notice kind="success">Đánh giá đã được lưu và tự động chuyển cho Admin.</Notice>}
          {d.status === "ADMIN_ASSIGNMENT_FAILED" && <Notice kind="error">Đánh giá đã được lưu, nhưng chưa chuyển được cho Admin. Hệ thống sẽ tự thử lại.</Notice>}
          {[...d.reviews].reverse().map((r) => (
            <TeacherReviewView key={r.round} review={r} title={`Giáo viên chấm (vòng ${r.round})`} />
          ))}
          {d.ai && <AiEvaluationView ai={d.ai} />}
        </div>
      )}
    </LiveView>
  );
}

export default function SpeakingReviewPage({ params }: { params: Promise<{ submissionId: string }> }) {
  const { submissionId } = use(params);
  return (
    <TeacherTrainingShell title="Chấm bài Speaking" back={{ href: "/teacher/training-data/student", label: "Review bản ghi học viên" }}>
      <Detail id={submissionId} />
    </TeacherTrainingShell>
  );
}
