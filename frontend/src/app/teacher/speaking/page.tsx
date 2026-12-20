"use client";

import { useEffect, useRef, useState } from "react";
import { TeacherTrainingShell, Gate, useLoad } from "@/components/training-data/common";
import { Button } from "@/components/ui/button";
import { ModelSelector } from "@/features/speaking/ModelSelector";
import { submitBlocked, type SelectorStatus } from "@/lib/model-selector-state";
import { SpeakingResultPanel } from "@/features/speaking/SpeakingResultPanel";
import { speakingAiService, isFeatureDisabled } from "@/services/speaking-ai.service";
import { speakingService } from "@/services/speaking.service";
import type { RescoreResult } from "@/types/speaking-ai";
import { StoredAiScore } from "@/features/speaking/ScoringBreakdownView";
import type { SpeakingSubmission } from "@/types/speaking";

const POLL_MS = 3000;
const MAX_POLLS = 100;

function SelfScoring() {
  const [topic, setTopic] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [option, setOption] = useState<string | null>(null);
  const [selStatus, setSelStatus] = useState<SelectorStatus>("off");
  const [phase, setPhase] = useState<"idle" | "uploading" | "processing" | "done" | "error">("idle");
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<SpeakingSubmission | null>(null);
  const cancelled = useRef(false);
  useEffect(() => {
    cancelled.current = false;
    return () => {
      cancelled.current = true;
    };
  }, []);

  async function waitForResult(id: string) {
    for (let n = 0; n < MAX_POLLS && !cancelled.current; n++) {
      await new Promise((r) => setTimeout(r, POLL_MS));
      if (cancelled.current) return;
      const s = await speakingService.getSubmission(id);
      if (s.status === "completed") { setResult(s); setPhase("done"); return; }
      if (s.status === "failed") { setError(s.processingError || "Chấm điểm không thành công."); setPhase("error"); return; }
    }
    if (!cancelled.current) { setError("Quá thời gian chờ. Hãy kiểm tra lại sau."); setPhase("error"); }
  }

  async function submit() {
    if (!topic.trim() || !file || phase === "uploading" || phase === "processing") return;
    setPhase("uploading"); setError(null); setResult(null);
    try {
      const r = await speakingAiService.createTeacherSelfSubmission(topic.trim(), file, file.name, option);
      setPhase("processing");
      await waitForResult(r.submissionId);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Gửi bài thất bại.");
      setPhase("error");
    }
  }

  return (
    <section className="space-y-3 rounded-xl border border-slate-200 bg-white p-4">
      <h2 className="text-sm font-semibold text-slate-900">Tự chấm bài nói của tôi</h2>
      <p className="text-xs text-slate-500">Bản ghi chỉ dành cho bạn; không tạo điểm khóa học hay tiến độ. Dùng chung hạn mức 50 lượt/ngày với chấm lại.</p>
      <input aria-label="Chủ đề" className="w-full rounded-md border border-slate-300 px-3 py-2 text-sm" placeholder="Chủ đề" value={topic} onChange={(e) => setTopic(e.target.value)} />
      <input aria-label="File âm thanh" className="block w-full max-w-full text-sm" type="file" accept=".webm,.wav,.ogg,audio/webm,audio/wav,audio/ogg" onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
      <ModelSelector value={option} onChange={setOption} onStatus={setSelStatus} disabled={phase === "uploading" || phase === "processing"} />
      <Button onClick={submit} disabled={!topic.trim() || !file || phase === "uploading" || phase === "processing" || submitBlocked(selStatus, option)}>
        {phase === "uploading" ? "Đang gửi..." : phase === "processing" ? "Đang chấm..." : "Chấm bài"}
      </Button>
      {error && <p role="alert" className="text-sm text-red-600">{error}</p>}
      {result && <SpeakingResultPanel submission={result} />}
    </section>
  );
}

function Rescore() {
  const shared = useLoad(speakingAiService.sharedWithMe);
  const [submissionId, setSubmissionId] = useState("");
  const [option, setOption] = useState<string | null>(null);
  const [selStatus, setSelStatus] = useState<SelectorStatus>("off");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<RescoreResult | null>(null);
  // One key per intentional attempt; the server releases it after a failure, so a retry may reuse it.
  const key = useRef<string>(crypto.randomUUID());

  async function run(id: string) {
    if (busy || !id.trim()) return;
    setBusy(true); setError(null); setResult(null);
    try {
      setResult(await speakingAiService.rescore(id.trim(), option, key.current));
      key.current = crypto.randomUUID();
    } catch (e) {
      setError(isFeatureDisabled(e) ? "Tính năng chấm lại chưa được bật." : e instanceof Error ? e.message : "Chấm lại thất bại.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="space-y-3 rounded-xl border border-slate-200 bg-white p-4">
      <h2 className="text-sm font-semibold text-slate-900">Chấm lại bài của học viên</h2>
      <p className="text-xs text-slate-500">Kết quả chấm lại là bản ghi riêng: không thay đổi bài nộp gốc, điểm chính thức hay tiến độ của học viên.</p>
      <ModelSelector value={option} onChange={setOption} onStatus={setSelStatus} disabled={busy} />
      <div className="flex gap-2">
        <input aria-label="Mã bài nộp" className="min-w-0 flex-1 rounded-md border border-slate-300 px-3 py-2 text-sm" placeholder="Mã bài nộp" value={submissionId} onChange={(e) => setSubmissionId(e.target.value)} />
        <Button onClick={() => run(submissionId)} disabled={busy || !submissionId.trim() || submitBlocked(selStatus, option)}>{busy ? "Đang chấm..." : "Chấm lại"}</Button>
      </div>
      {error && <p role="alert" className="text-sm text-red-600">{error}</p>}
      {result && (
        <div className="rounded-md bg-slate-50 p-3 text-sm">
          <p className="font-medium">Kết quả chấm lại</p>
          <StoredAiScore evaluation={result.evaluation} />
          {typeof result.evaluation.overall_feedback === "string" && <p className="mt-1 text-xs text-slate-600">{result.evaluation.overall_feedback}</p>}
          <p className="break-all text-xs text-slate-500">Mô hình {result.versionLabel} ({result.optionId}) · {result.latencyMs} ms · mã vết {result.correlationId}</p>
        </div>
      )}
      <h3 className="pt-2 text-xs font-semibold uppercase text-slate-500">Học viên đã chia sẻ cho tôi</h3>
      <Gate state={shared}>
        {(items) =>
          items.length === 0 ? (
            <p className="text-xs text-slate-500">Chưa có bài nào được chia sẻ.</p>
          ) : (
            <ul className="space-y-1">
              {items.map((s) => (
                <li key={s.shareId} className="flex items-center justify-between text-sm">
                  <span>{s.topic} · hết hạn {new Date(s.expiresAt).toLocaleDateString("vi-VN")}</span>
                  <Button size="sm" variant="outline" onClick={() => { setSubmissionId(s.submissionId); void run(s.submissionId); }} disabled={busy || submitBlocked(selStatus, option)}>Chấm lại</Button>
                </li>
              ))}
            </ul>
          )
        }
      </Gate>
    </section>
  );
}

export default function TeacherSpeakingPage() {
  return (
    <TeacherTrainingShell title="Chấm bài nói bằng AI" subtitle="Tự chấm bài của bạn và chấm lại bài học viên được phép.">
      <SelfScoring />
      <Rescore />
    </TeacherTrainingShell>
  );
}
