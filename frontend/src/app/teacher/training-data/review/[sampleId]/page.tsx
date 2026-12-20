"use client";

import { use, useCallback, useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { AuthorizedAudio, Gate, Notice, SOURCE_LABEL, StatusBadge, TASK_LABEL, TeacherTrainingShell, errMsg, fmtDate, useLoad } from "@/components/training-data/common";
import { trainingDataTeacher } from "@/services/training-data.service";
import { ScoringVersionBadge, StoredAiScore } from "@/features/speaking/ScoringBreakdownView";
import type { AssessmentPayload, AssessmentVerdict, GoldView, SampleView } from "@/types/training-data";

// Rubric speaking_eval_v1 (weights are fixed by the backend; shown here only to guide input).
const DIMENSIONS: { key: string; label: string; max: number }[] = [
  { key: "content", label: "Nội dung", max: 40 },
  { key: "grammar", label: "Ngữ pháp", max: 25 },
  { key: "vocabulary", label: "Từ vựng", max: 20 },
  { key: "fluency", label: "Mạch lạc (chỉ dựa trên văn bản)", max: 15 },
];

type Flash = { kind: "error" | "success"; text: string } | null;

/** `msg` lives in the page: a reload after saving rebuilds this form, and the Teacher must still see that the save worked. */
function ReviewForm({ sample, onChanged, msg, setMsg }: { sample: SampleView; onChanged: () => void; msg: Flash; setMsg: (m: Flash) => void }) {
  const locked = sample.ai_evaluation_locked;
  const needsScores = sample.task === "speaking_scoring";
  const [transcript, setTranscript] = useState(
    [...sample.revisions].reverse().find((r) => r.corrected_transcript)?.corrected_transcript ?? sample.original_transcript ?? ""
  );
  // a draft is an append-only revision: reopening the page continues from the Teacher's own latest saved values
  const latestFirst = [...sample.revisions].reverse();
  const [scores, setScores] = useState<Record<string, string>>(() =>
    Object.fromEntries(Object.entries(latestFirst.find((r) => Object.keys(r.scores).length)?.scores ?? {}).map(([k, v]) => [k, String(v)])));
  const [comment, setComment] = useState(latestFirst.find((r) => r.comment)?.comment ?? "");
  const [note, setNote] = useState("");
  const [labelCat, setLabelCat] = useState("grammar");
  const [labelText, setLabelText] = useState("");
  const [rejectReason, setRejectReason] = useState("");
  const [assess, setAssess] = useState<AssessmentPayload>({
    aiCorrect: true, asrCorrect: true, errorSource: "none", gold: false, reason: "",
    criteria: { content: "agree", grammar: "agree", vocabulary: "agree", fluency: "agree" },
  });
  const [busy, setBusy] = useState(false);

  const numeric = DIMENSIONS.map((d) => ({ ...d, value: Number(scores[d.key]) }));
  const noScores = DIMENSIONS.every((d) => !scores[d.key]);
  const scoresValid = numeric.every((d) => scores[d.key] !== undefined && scores[d.key] !== "" && d.value >= 0 && d.value <= d.max && Math.abs(d.value * 2 - Math.round(d.value * 2)) < 1e-9);
  // Round 14 (decision B): after submitting your independent review you cannot change it; a different Teacher does the second review
  const editable = sample.status === "pending_teacher_review" && !sample.gold?.i_reviewed && !["awaiting_criteria", "needs_adjudication", "complete"].includes(sample.gold?.stage ?? "");

  const run = async (fn: () => Promise<unknown>, ok: string) => {
    setBusy(true);
    setMsg(null);
    try {
      await fn();
      setMsg({ kind: "success", text: ok });
      onChanged();
    } catch (e) {
      setMsg({ kind: "error", text: errMsg(e) });
    } finally {
      setBusy(false);
    }
  };

  const save = () =>
    run(
      () =>
        trainingDataTeacher.saveRevision(sample.id, {
          correctedTranscript: transcript.trim() || undefined,
          scores: noScores ? undefined : Object.fromEntries(numeric.map((d) => [d.key, d.value])),
          comment: comment.trim() || undefined,
          independent: locked, // "independent" is only honest while the AI result is still hidden
        }),
      noScores ? "Đã lưu nháp (chưa có điểm)." : locked ? "Đã lưu chấm điểm độc lập." : "Đã lưu (sau khi xem AI nên không còn là điểm độc lập)."
    );

  return (
    <div className="space-y-5">
      {sample.status === "needs_correction" && (
        <div className="space-y-2">
          <Notice kind="info">Admin yêu cầu sửa lại mẫu này{sample.reviews.length ? `: ${sample.reviews[sample.reviews.length - 1].reason ?? ""}` : ""}. Mở lại để chỉnh sửa và nộp lần nữa.</Notice>
          <Button size="sm" disabled={busy} onClick={() => run(() => trainingDataTeacher.resume(sample.id), "Đã mở lại để chỉnh sửa.")}>
            Mở lại để sửa
          </Button>
        </div>
      )}
      {!editable && sample.status !== "needs_correction" && <Notice kind="info">Mẫu đang ở trạng thái “{sample.status}” nên không thể chỉnh sửa thêm.</Notice>}
      <section className="space-y-2 rounded-xl border border-slate-200 bg-white p-5">
        <h3 className="text-sm font-bold text-slate-900">1. Nghe bản ghi và kiểm tra transcript</h3>
        {sample.student_ref && <p className="text-xs text-slate-600">Học viên (ẩn danh): <code data-testid="review-student-ref">{sample.student_ref}</code></p>}
        <AuthorizedAudio load={() => trainingDataTeacher.audio(sample.audio_url)} />
        <p className="text-xs font-semibold text-slate-700">Transcript gốc (không sửa được)</p>
        <p className="whitespace-pre-wrap rounded-lg bg-slate-50 p-3 text-xs text-slate-700">{sample.original_transcript ?? "— (hệ thống chưa tạo transcript tự động)"}</p>
        {sample.context && "topic" in sample.context && <p className="text-xs text-slate-600" data-testid="review-topic"><b>Chủ đề:</b> {String(sample.context.topic)}{sample.context.cefr_level ? <> · <b>CEFR:</b> {String(sample.context.cefr_level)}</> : null}</p>}
        {sample.context && "reference_text" in sample.context && <p className="text-xs text-slate-600" data-testid="review-reference"><b>Câu tham chiếu:</b> {String(sample.context.reference_text)}</p>}
        <label htmlFor="corrected" className="block text-xs font-semibold text-slate-700">Transcript đã xác minh / sửa</label>
        <Textarea id="corrected" value={transcript} onChange={(e) => setTranscript(e.target.value)} disabled={!editable} maxLength={8000} className="min-h-24" />
      </section>

      <section className="space-y-3 rounded-xl border border-slate-200 bg-white p-5">
        <h3 className="text-sm font-bold text-slate-900">2. Chấm điểm {locked ? "độc lập (bạn chưa xem điểm AI)" : ""}</h3>
        {locked ? (
          <Notice kind="info">Điểm AI đang được ẩn. Hãy chấm xong và lưu trước — sau đó bạn có thể xem điểm AI. Điểm đã lưu và thời điểm lưu không bị sửa về sau.</Notice>
        ) : (
          <Notice kind="info">Bạn đã xem kết quả AI nên điểm lưu thêm sẽ không được đánh dấu là độc lập.</Notice>
        )}
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          {DIMENSIONS.map((d) => (
            <label key={d.key} className="text-xs font-medium text-slate-600">
              {d.label} (0–{d.max}, bước 0,5)
              <Input type="number" min={0} max={d.max} step={0.5} value={scores[d.key] ?? ""} disabled={!editable} onChange={(e) => setScores((p) => ({ ...p, [d.key]: e.target.value }))} />
            </label>
          ))}
        </div>
        <Textarea aria-label="Nhận xét" placeholder="Nhận xét / ghi chú của giáo viên (tùy chọn)" value={comment} onChange={(e) => setComment(e.target.value)} disabled={!editable} maxLength={4000} />
        <Button size="sm" disabled={!editable || busy || (!noScores && !scoresValid)} onClick={save} data-testid="save-draft">
          {busy ? "Đang lưu..." : needsScores && noScores ? "Lưu nháp" : "Lưu"}
        </Button>
        {needsScores && !scoresValid && <p className="text-xs text-slate-500">Có thể lưu nháp transcript và nhận xét khi chưa chấm điểm. Khi chấm, nhập đủ bốn điểm hợp lệ (cần có trước khi nộp).</p>}
      </section>

      <section className="space-y-2 rounded-xl border border-slate-200 bg-white p-5">
        <div className="flex flex-wrap items-center gap-2">
          <h3 className="text-sm font-bold text-slate-900">3. Kết quả AI</h3>
          <ScoringVersionBadge version={sample.ai_scoring_version} />
        </div>
        {locked ? (
          <>
            <p className="text-xs text-slate-600">Chỉ xem được sau khi bạn đã lưu điểm độc lập đủ bốn tiêu chí.</p>
            <Button size="sm" variant="outline" disabled={busy || !editable} onClick={() => run(() => trainingDataTeacher.revealAi(sample.id), "Đã mở kết quả AI.")}>
              Xem kết quả AI
            </Button>
          </>
        ) : sample.ai_evaluation ? (
          <>
            {sample.ai_model && <p className="text-xs text-slate-600" data-testid="ai-model">Model AI: <code>{sample.ai_model}</code></p>}
            <StoredAiScore evaluation={sample.ai_evaluation} />
            <details className="text-[11px] text-slate-500">
              <summary className="cursor-pointer">Dữ liệu đánh giá AI đầy đủ (JSON)</summary>
              <pre className="mt-1 max-h-48 overflow-auto whitespace-pre-wrap rounded-lg bg-slate-50 p-3 text-slate-700">{JSON.stringify(sample.ai_evaluation, null, 2)}</pre>
            </details>
          </>
        ) : (
          <p className="text-xs text-slate-400">Mẫu này không có đánh giá AI.</p>
        )}
        {!locked && sample.ai_evaluation && (
          <div className="flex gap-2">
            <Input aria-label="Ghi chú AI sai" placeholder="AI chấm sai ở đâu? (ghi chú, không tự đưa vào huấn luyện)" value={note} onChange={(e) => setNote(e.target.value)} maxLength={500} />
            <Button size="sm" variant="outline" disabled={busy || !note.trim()} onClick={() => run(async () => { await trainingDataTeacher.annotate(sample.id, "ai_wrong", { text: note.trim() }); setNote(""); }, "Đã ghi chú.")}>
              Ghi chú
            </Button>
          </div>
        )}
      </section>

      {!locked && sample.ai_evaluation && (
        <section className="space-y-3 rounded-xl border border-slate-200 bg-white p-5" data-testid="assessment-section">
          <h3 className="text-sm font-bold text-slate-900">Đánh giá kết quả AI (nhãn có cấu trúc)</h3>
          <p className="text-xs text-slate-500">Bản đánh giá được lưu thêm cạnh kết quả AI gốc, không thay thế nó. &quot;Đề xuất nhãn chuẩn&quot; chỉ là đề xuất: không tự duyệt mẫu.</p>
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
            <label className="flex items-center gap-2 text-xs"><input type="checkbox" checked={assess.aiCorrect} onChange={(e) => setAssess({ ...assess, aiCorrect: e.target.checked })} /> AI đánh giá đúng</label>
            <label className="flex items-center gap-2 text-xs"><input type="checkbox" checked={assess.asrCorrect} onChange={(e) => setAssess({ ...assess, asrCorrect: e.target.checked })} /> Transcript (Vosk) chính xác</label>
            <label className="flex items-center gap-2 text-xs sm:col-span-2">Nguồn lỗi
              <select aria-label="Nguồn lỗi" className="h-8 rounded-md border border-slate-200 bg-white px-2 text-xs" value={assess.errorSource} onChange={(e) => setAssess({ ...assess, errorSource: e.target.value as AssessmentPayload["errorSource"] })}>
                <option value="none">Không có lỗi</option><option value="asr">Nhận dạng giọng nói (Vosk)</option><option value="model">Mô hình đánh giá</option><option value="both">Cả hai</option>
              </select>
            </label>
            {(["content", "grammar", "vocabulary", "fluency"] as const).map((k) => (
              <label key={k} className="flex items-center justify-between gap-2 text-xs">{{ content: "Nội dung", grammar: "Ngữ pháp", vocabulary: "Từ vựng", fluency: "Mạch lạc" }[k]}
                <select aria-label={`Đánh giá ${k}`} className="h-8 rounded-md border border-slate-200 bg-white px-2 text-xs" value={assess.criteria[k]} onChange={(e) => setAssess({ ...assess, criteria: { ...assess.criteria, [k]: e.target.value as AssessmentVerdict } })}>
                  <option value="agree">Hợp lý</option><option value="too_high">Quá cao</option><option value="too_low">Quá thấp</option><option value="wrong">Sai</option>
                </select>
              </label>
            ))}
            <label className="flex items-center gap-2 text-xs sm:col-span-2"><input type="checkbox" checked={assess.gold} onChange={(e) => setAssess({ ...assess, gold: e.target.checked })} /> Đề xuất làm nhãn chuẩn (gold)</label>
          </div>
          <Textarea aria-label="Lý do đánh giá" placeholder="Lý do (bắt buộc nếu không đồng ý với AI hoặc có lỗi)" value={assess.reason ?? ""} onChange={(e) => setAssess({ ...assess, reason: e.target.value })} maxLength={1000} className="min-h-16" />
          <Button size="sm" variant="outline" disabled={busy} data-testid="assessment-save" onClick={() => run(async () => { await trainingDataTeacher.annotate(sample.id, "assessment", assess); }, "Đã lưu đánh giá.")}>Lưu đánh giá</Button>
        </section>
      )}

      <section className="space-y-2 rounded-xl border border-slate-200 bg-white p-5" data-testid="labels-section">
        <h3 className="text-sm font-bold text-slate-900">Nhãn của giáo viên (ngữ pháp, từ vựng, nội dung, mạch lạc)</h3>
        <p className="text-xs text-slate-500">Ghi lại lỗi hoặc nhận xét theo tiêu chí. Nhãn được lưu cùng bản ghi (chỉ thêm, không sửa) và chỉ dùng khi Admin duyệt.</p>
        <div className="flex flex-wrap gap-2">
          <select aria-label="Loại nhãn" className="h-9 rounded-md border border-slate-200 bg-white px-2 text-xs" value={labelCat} onChange={(e) => setLabelCat(e.target.value)} disabled={!editable}>
            <option value="grammar">Ngữ pháp</option>
            <option value="vocabulary">Từ vựng</option>
            <option value="content">Nội dung</option>
            <option value="fluency">Mạch lạc</option>
            <option value="asr_error">Lỗi nhận dạng giọng nói (Vosk)</option>
          </select>
          <Input aria-label="Nội dung nhãn" placeholder="Ví dụ: 'I studied english' — thiếu viết hoa 'English'" value={labelText} onChange={(e) => setLabelText(e.target.value)} disabled={!editable} maxLength={500} className="min-w-64 flex-1" />
          <Button size="sm" variant="outline" disabled={!editable || busy || !labelText.trim()} onClick={() => run(async () => { await trainingDataTeacher.annotate(sample.id, "note", { category: labelCat, text: labelText.trim() }); setLabelText(""); }, "Đã lưu nhãn.")}>
            Thêm nhãn
          </Button>
        </div>
        {sample.annotations.filter((a) => a.kind === "note").length > 0 && (
          <ul className="space-y-0.5 text-xs text-slate-600" data-testid="labels-list">
            {sample.annotations.filter((a) => a.kind === "note").map((a, i) => (
              <li key={i}><b>{String(a.payload.category ?? "ghi chú")}:</b> {String(a.payload.text ?? "")}</li>
            ))}
          </ul>
        )}
      </section>

      <section className="space-y-2 rounded-xl border border-slate-200 bg-white p-5">
        <h3 className="text-sm font-bold text-slate-900">4. Nộp đánh giá độc lập của bạn</h3>
        <p className="text-xs text-slate-500">
          Cần transcript đã xác minh{needsScores ? " và điểm độc lập đủ bốn tiêu chí" : ""}.
          {sample.source === "student"
            ? " Dữ liệu dùng cho huấn luyện cần HAI giáo viên khác nhau đánh giá độc lập; bản ghi chỉ đến Admin khi hai đánh giá thống nhất (hoặc đã được phân xử). Admin quyết định cuối cùng."
            : " Admin quyết định có duyệt hay không."}
        </p>
        <Button size="sm" disabled={!editable || busy} data-testid="submit-review" onClick={() => run(() => trainingDataTeacher.submit(sample.id), sample.source === "student" ? "Đã ghi nhận đánh giá độc lập của bạn." : "Đã nộp cho Admin.")}>
          {sample.source === "student" ? "Nộp đánh giá độc lập" : "Nộp cho Admin"}
        </Button>
        {sample.source === "student" && (
          <Button size="sm" variant="ghost" disabled={busy || !editable} onClick={() => run(() => trainingDataTeacher.release(sample.id), "Đã trả bản ghi về hàng đợi để giáo viên khác review lại.")} data-testid="release-button">
            Trả về hàng đợi (cần review lại)
          </Button>
        )}
        {sample.source === "student" && editable && (
          <div className="space-y-2 border-t border-slate-100 pt-3" data-testid="reject-section">
            <p className="text-xs font-semibold text-slate-700">Từ chối bản ghi (không phù hợp để huấn luyện)</p>
            <Textarea aria-label="Lý do từ chối" placeholder="Lý do bắt buộc: âm thanh hỏng, không nghe rõ, sai yêu cầu bài tập..." value={rejectReason} onChange={(e) => setRejectReason(e.target.value)} maxLength={2000} className="min-h-16" />
            <Button size="sm" variant="destructive" disabled={busy || !rejectReason.trim()} onClick={() => run(() => trainingDataTeacher.reject(sample.id, rejectReason.trim()), "Đã từ chối bản ghi. Bản ghi không được đưa vào dữ liệu huấn luyện.")} data-testid="reject-button">
              Từ chối bản ghi
            </Button>
          </div>
        )}
      </section>
      {msg && <Notice kind={msg.kind}>{msg.text}</Notice>}
    </div>
  );
}

const GOLD_STAGE: Record<string, string> = {
  awaiting_first_review: "Chờ đánh giá độc lập thứ nhất",
  awaiting_second_review: "Đã có 1/2 đánh giá độc lập — cần một giáo viên KHÁC đánh giá",
  awaiting_criteria: "Đã đủ 2 đánh giá — chờ chủ dự án phê duyệt tiêu chí thống nhất (chưa thể đến Admin)",
  needs_adjudication: "Hai đánh giá khác nhau quá mức cho phép — cần giáo viên thứ ba phân xử",
  complete: "Hai đánh giá thống nhất / đã phân xử — chờ Admin quyết định",
};

/** Round 14 (decision B): where the two-Teacher gold review stands. No reviewer identity is ever shown to a Teacher. */
function GoldPanel({ gold }: { gold: GoldView }) {
  return (
    <section className="space-y-1 rounded-xl border border-indigo-200 bg-indigo-50 p-4 text-xs text-indigo-900" data-testid="gold-panel">
      <h3 className="text-sm font-bold">Review độc lập bởi hai giáo viên</h3>
      <p data-testid="gold-stage" data-stage={gold.stage}>{GOLD_STAGE[gold.stage] ?? gold.stage} ({gold.reviews_done}/{gold.reviews_required})</p>
      {gold.i_reviewed && <p data-testid="gold-i-reviewed">Bạn đã nộp đánh giá độc lập cho bản ghi này; bạn không thể là người đánh giá thứ hai hay người phân xử.</p>}
      <p>Bạn không thấy đánh giá của giáo viên khác trước khi tự đánh giá. Kết quả review của giáo viên không phải là phê duyệt dữ liệu.</p>
    </section>
  );
}

/** Round 14 (decision B): a THIRD Teacher resolves a disagreement. Both labels are shown anonymised (A / B); the AI result is not shown. */
function AdjudicationForm({ sample, onChanged }: { sample: SampleView; onChanged: () => void }) {
  const adj = sample.gold?.adjudication;
  const [scores, setScores] = useState<Record<string, string>>({});
  const [transcript, setTranscript] = useState(adj?.reviews[0]?.transcript ?? "");
  const [rationale, setRationale] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ kind: "error" | "success"; text: string } | null>(null);
  if (!adj) return null;
  const numeric = DIMENSIONS.map((d) => ({ ...d, value: Number(scores[d.key]) }));
  const valid = numeric.every((d) => scores[d.key] !== undefined && scores[d.key] !== "" && d.value >= 0 && d.value <= d.max && Math.abs(d.value * 2 - Math.round(d.value * 2)) < 1e-9) && rationale.trim().length > 0;
  const submit = async () => {
    setBusy(true);
    setMsg(null);
    try {
      await trainingDataTeacher.adjudicate(sample.id, { scores: Object.fromEntries(numeric.map((d) => [d.key, d.value])), correctedTranscript: transcript.trim() || undefined, rationale: rationale.trim() });
      setMsg({ kind: "success", text: "Đã ghi nhận phân xử. Bản ghi được chuyển cho Admin quyết định." });
      onChanged();
    } catch (e) {
      setMsg({ kind: "error", text: errMsg(e) });
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="space-y-4" data-testid="adjudication-form">
      <section className="space-y-2 rounded-xl border border-slate-200 bg-white p-5">
        <h3 className="text-sm font-bold text-slate-900">Nghe bản ghi</h3>
        <AuthorizedAudio load={() => trainingDataTeacher.audio(sample.audio_url)} />
      </section>
      <section className="space-y-2 rounded-xl border border-slate-200 bg-white p-5">
        <h3 className="text-sm font-bold text-slate-900">Hai đánh giá độc lập (ẩn danh)</h3>
        <div className="overflow-x-auto" /* R-05: many columns -- scrolls sideways inside the card on narrow screens instead of crushing the cells */>
          <table className="w-full min-w-[44rem] text-xs" data-testid="adjudication-reviews">
            <thead><tr className="text-left text-slate-500"><th>Người đánh giá</th>{DIMENSIONS.map((d) => <th key={d.key}>{d.label}</th>)}<th>Transcript</th></tr></thead>
            <tbody>
              {adj.reviews.map((r) => (
                <tr key={r.reviewer} className="align-top"><td className="font-semibold">{r.reviewer}</td>{DIMENSIONS.map((d) => <td key={d.key}>{r.scores[d.key] ?? "—"}</td>)}<td className="whitespace-pre-wrap">{r.transcript ?? "—"}</td></tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
      <section className="space-y-2 rounded-xl border border-slate-200 bg-white p-5">
        <h3 className="text-sm font-bold text-slate-900">Kết luận phân xử của bạn</h3>
        <Textarea aria-label="Transcript cuối cùng" value={transcript} onChange={(e) => setTranscript(e.target.value)} />
        <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
          {DIMENSIONS.map((d) => (
            <label key={d.key} className="text-xs text-slate-700">{d.label} (0–{d.max})
              <Input type="number" step="0.5" min={0} max={d.max} value={scores[d.key] ?? ""} onChange={(e) => setScores({ ...scores, [d.key]: e.target.value })} data-testid={`adjudicate-${d.key}`} />
            </label>
          ))}
        </div>
        <Textarea aria-label="Lý do phân xử" placeholder="Lý do bắt buộc: vì sao chọn kết quả này" value={rationale} onChange={(e) => setRationale(e.target.value)} data-testid="adjudicate-rationale" />
        <Button size="sm" disabled={!valid || busy} onClick={submit} data-testid="adjudicate-submit">Ghi nhận phân xử</Button>
      </section>
      {msg && <Notice kind={msg.kind}>{msg.text}</Notice>}
    </div>
  );
}

const INTEGRITY_LABEL: Record<string, string> = { passed: "đạt", failed: "không đạt", not_checked: "chưa kiểm tra" };

/** How the recording was captured. Capture integrity and speaker identity are shown as two separate facts; the second is never "verified". */
function CapturePanel({ capture }: { capture: NonNullable<SampleView["capture"]> }) {
  return (
    <section className="space-y-1 rounded-xl border border-amber-200 bg-amber-50 p-4 text-xs text-amber-900" data-testid="capture-panel">
      <h3 className="text-sm font-bold">Nguồn gốc bản ghi</h3>
      <p>
        Trạng thái thu âm: <b data-testid="capture-status">{capture.capture_status}</b> (kiểm tra tính toàn vẹn khi thu: {INTEGRITY_LABEL[capture.capture_integrity] ?? capture.capture_integrity})
      </p>
      <p>
        Người nói: <b data-testid="speaker-status">{capture.speaker_verification}</b> — danh tính chưa được xác minh.
      </p>
      <ul className="list-disc pl-5">
        {capture.speaker_limits.map((l) => (
          <li key={l}>{l}</li>
        ))}
      </ul>
      <p>Bạn vẫn nghe và đánh giá bản ghi như bình thường; hãy từ chối nếu nghe thấy dấu hiệu bất thường (nhiều giọng, đọc lại từ nguồn khác).</p>
    </section>
  );
}

export default function ReviewPage({ params }: { params: Promise<{ sampleId: string }> }) {
  const { sampleId } = use(params);
  const load = useCallback(() => trainingDataTeacher.getSample(sampleId), [sampleId]);
  const state = useLoad(load);
  const [msg, setMsg] = useState<Flash>(null);
  return (
    <TeacherTrainingShell title="Review mẫu" back={{ href: "/teacher/training-data", label: "Dữ liệu huấn luyện" }}>
      <Gate state={state}>
        {(s) => (
          <>
            <div className="flex flex-wrap items-center gap-2 text-xs text-slate-500">
              <StatusBadge status={s.status} /> {SOURCE_LABEL[s.source]} · {TASK_LABEL[s.task]} · {s.language} · {fmtDate(s.created_at)}
              {s.consent && <span>· consent: {s.consent.status}</span>}
            </div>
            {s.capture && <CapturePanel capture={s.capture} />}
            {s.gold && s.gold.stage !== "not_applicable" && <GoldPanel gold={s.gold} />}
            {s.gold?.adjudication ? (
              <AdjudicationForm key={`${s.id}-adj-${s.status}`} sample={s} onChanged={state.reload} />
            ) : (
              <ReviewForm key={`${s.id}-${s.revisions.length}-${s.ai_evaluation_locked}-${s.status}-${s.gold?.stage ?? ""}`} sample={s} onChanged={state.reload} msg={msg} setMsg={setMsg} />
            )}
          </>
        )}
      </Gate>
    </TeacherTrainingShell>
  );
}
