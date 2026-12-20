"use client";

import { useCallback, useState } from "react";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { DataTable, type Column } from "@/components/dashboard/DataTable";
import {
  AuthorizedAudio,
  Gate,
  Notice,
  SELECT_CLASS,
  SOURCE_LABEL,
  StatusBadge,
  TASK_LABEL,
  errMsg,
  fmtDate,
  useLoad,
} from "@/components/training-data/common";
import { CHECK_LABEL } from "./eligibility-labels";
import { trainingDataAdmin } from "@/services/training-data.service";
import { ScoringVersionBadge, StoredAiScore } from "@/features/speaking/ScoringBreakdownView";
import type { DatasetRow, IngestionEligibility, SampleRow, SampleStatus, SampleView, TrainingSource } from "@/types/training-data";

const STATUSES: SampleStatus[] = ["pending_teacher_review", "pending_admin", "needs_correction", "approved", "rejected", "withdrawn"];

const GOLD_LABEL: Record<string, string> = {
  awaiting_first_review: "chờ giáo viên thứ nhất",
  awaiting_second_review: "chờ giáo viên thứ hai (khác người thứ nhất)",
  awaiting_criteria: "chờ duyệt tiêu chí thống nhất",
  needs_adjudication: "chờ giáo viên thứ ba phân xử",
  complete: "đủ review",
};

/** Admin approval only makes a sample ELIGIBLE. Ingestion re-verifies every condition at this moment; any failure means nothing is added. */
function IngestionPanel({ id, onChanged }: { id: string; onChanged: () => void }) {
  const datasets = useLoad(trainingDataAdmin.listDatasets);
  const [versionId, setVersionId] = useState("");
  const [el, setEl] = useState<IngestionEligibility | null>(null);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ kind: "error" | "success"; text: string } | null>(null);
  const drafts = (datasets.data ?? []).filter((d: DatasetRow) => d.task === "speaking_scoring").flatMap((d) => d.versions.filter((v) => v.status === "draft").map((v) => ({ id: v.id, label: `${d.name} · v${v.version_no}` })));
  const check = async (vid: string) => {
    setVersionId(vid);
    setMsg(null);
    setEl(vid ? await trainingDataAdmin.ingestionEligibility(id, vid).catch(() => null) : null);
  };
  const ingest = async () => {
    setBusy(true);
    setMsg(null);
    try {
      await trainingDataAdmin.ingest(id, versionId);
      setMsg({ kind: "success", text: "Đã đưa mẫu vào phiên bản dataset (ghi nhật ký kiểm toán)." });
      onChanged();
    } catch (e) {
      setMsg({ kind: "error", text: errMsg(e) });
      await check(versionId);
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="space-y-2 rounded-lg border border-emerald-200 bg-emerald-50/40 p-3" data-testid="ingestion-panel">
      <h4 className="text-xs font-bold text-slate-800">Đưa vào dataset (kiểm tra lại toàn bộ điều kiện)</h4>
      <p className="text-[11px] text-slate-600">Duyệt chỉ làm mẫu đủ điều kiện; việc đưa vào dataset là bước riêng và bị từ chối nếu consent, tuổi, thời điểm ghi âm hoặc trạng thái phiên bản đã thay đổi.</p>
      <select aria-label="Phiên bản dataset (nháp)" className={SELECT_CLASS} value={versionId} onChange={(e) => void check(e.target.value)}>
        <option value="">Chọn phiên bản dataset nháp…</option>
        {drafts.map((d) => (
          <option key={d.id} value={d.id}>{d.label}</option>
        ))}
      </select>
      {datasets.data && drafts.length === 0 && <p className="text-xs text-slate-500">Chưa có phiên bản dataset nháp cho task chấm điểm Speaking (tạo ở trang Dataset).</p>}
      {el && (
        <ul className="space-y-0.5 text-xs" data-testid="ingestion-checks">
          {el.checks.map((c) => (
            <li key={c.id} data-ok={c.ok ? "true" : "false"} className={c.ok ? "text-emerald-700" : "text-red-700"}>
              {c.ok ? "✓" : "✗"} {CHECK_LABEL[c.id] ?? c.id}
            </li>
          ))}
        </ul>
      )}
      <Button size="sm" disabled={busy || !versionId || !el?.eligible} onClick={ingest} data-testid="ingest-button">Đưa vào dataset</Button>
      {msg && <Notice kind={msg.kind}>{msg.text}</Notice>}
    </div>
  );
}

/** Admin detail of ONE sample: audio, original vs corrected transcript, AI vs teacher scores, history, and the decision. */
function SampleDetail({ id, onChanged }: { id: string; onChanged: () => void }) {
  const load = useCallback(() => trainingDataAdmin.getSample(id), [id]);
  const state = useLoad(load);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ kind: "error" | "success"; text: string } | null>(null);

  const decide = async (decision: "approved" | "rejected" | "needs_correction") => {
    setBusy(true);
    setMsg(null);
    try {
      const r = await trainingDataAdmin.decide(id, decision, reason.trim() || undefined);
      setMsg({ kind: "success", text: `Đã cập nhật trạng thái: ${r.status}` });
      state.reload();
      onChanged();
    } catch (e) {
      setMsg({ kind: "error", text: errMsg(e) });
    } finally {
      setBusy(false);
    }
  };

  return (
    <Gate state={state}>
      {(s: SampleView) => (
        <div className="space-y-4 text-sm">
          <div className="flex flex-wrap items-center gap-2">
            <StatusBadge status={s.status} />
            <span className="text-xs text-slate-500">
              {SOURCE_LABEL[s.source]} · {TASK_LABEL[s.task]} · {s.language}
              {s.student_ref ? <> · học viên <code data-testid="student-ref">{s.student_ref}</code></> : null}
              {s.context && "cefr_level" in s.context && s.context.cefr_level ? <> · CEFR {String(s.context.cefr_level)}</> : null}
            </span>
            <ScoringVersionBadge version={s.ai_scoring_version} />
            {s.ai_model && <span className="text-xs text-slate-500" data-testid="admin-ai-model">Model AI: <code>{s.ai_model}</code></span>}
          </div>
          {s.status === "pending_teacher_review" && s.gold && s.gold.stage !== "not_applicable" && (
            <Notice kind="info">
              Tiến độ review: {s.gold.reviews_done}/{s.gold.reviews_required} — {GOLD_LABEL[s.gold.stage] ?? s.gold.stage}. Chưa phải dữ liệu chuẩn; nút Duyệt chỉ mở khi đã đủ hai giáo viên độc lập.
            </Notice>
          )}
          {s.context && "reference_text" in s.context && (
            <p className="text-xs text-slate-600" data-testid="admin-reference"><b>Câu tham chiếu:</b> {String(s.context.reference_text)}</p>
          )}
          {s.status === "withdrawn" ? (
            <Notice kind="info">Người dùng đã rút sự đồng ý: âm thanh không còn được phát cho bất kỳ ai.</Notice>
          ) : (
            <AuthorizedAudio load={() => trainingDataAdmin.audio(s.audio_url)} />
          )}
          {s.consent && (
            <p className="text-xs text-slate-600">
              Consent: <b>{s.consent.status}</b> lúc {fmtDate(s.consent.at)} (chính sách {s.consent.policy_version})
            </p>
          )}
          <div className="grid gap-3 md:grid-cols-2">
            <div className="rounded-lg border border-slate-200 p-3">
              <h4 className="mb-1 text-xs font-bold text-slate-800">Transcript gốc (không sửa được)</h4>
              <p className="whitespace-pre-wrap text-xs text-slate-700">{s.original_transcript ?? "— (chưa có transcript tự động)"}</p>
            </div>
            <div className="rounded-lg border border-slate-200 p-3">
              <h4 className="mb-1 text-xs font-bold text-slate-800">Transcript đã chỉnh bởi giáo viên</h4>
              {s.revisions.filter((r) => r.corrected_transcript).length === 0 ? (
                <p className="text-xs text-slate-400">Chưa có.</p>
              ) : (
                s.revisions
                  .filter((r) => r.corrected_transcript)
                  .map((r) => (
                    <p key={r.revision_no} className="whitespace-pre-wrap text-xs text-slate-700">
                      #{r.revision_no}: {r.corrected_transcript}
                    </p>
                  ))
              )}
            </div>
          </div>
          <div className="grid gap-3 md:grid-cols-2">
            <div className="rounded-lg border border-slate-200 p-3">
              <h4 className="mb-1 text-xs font-bold text-slate-800">Điểm do AI (bản gốc, không bị ghi đè)</h4>
              {s.ai_evaluation ? (
                <>
                  <StoredAiScore evaluation={s.ai_evaluation} />
                  <details className="mt-1 text-[11px] text-slate-500">
                    <summary className="cursor-pointer">JSON đầy đủ</summary>
                    <pre className="max-h-40 overflow-auto whitespace-pre-wrap text-slate-600">{JSON.stringify(s.ai_evaluation, null, 2)}</pre>
                  </details>
                </>
              ) : (
                <p className="text-xs text-slate-400">Không có đánh giá AI cho mẫu này.</p>
              )}
            </div>
            <div className="rounded-lg border border-slate-200 p-3">
              <h4 className="mb-1 text-xs font-bold text-slate-800">Điểm tham chiếu của giáo viên</h4>
              {s.revisions.filter((r) => Object.keys(r.scores).length).length === 0 ? (
                <p className="text-xs text-slate-400">Chưa có.</p>
              ) : (
                s.revisions
                  .filter((r) => Object.keys(r.scores).length)
                  .map((r) => (
                    <p key={r.revision_no} className="text-xs text-slate-700">
                      #{r.revision_no} {r.independent ? "(độc lập)" : "(sau khi xem AI)"}:{" "}
                      {Object.entries(r.scores)
                        .map(([k, v]) => `${k} ${v}`)
                        .join(" · ")}
                    </p>
                  ))
              )}
            </div>
          </div>
          {(s.revisions.some((r) => r.comment) || s.annotations.length > 0) && (
            <div className="rounded-lg border border-slate-200 p-3" data-testid="admin-teacher-comments">
              <h4 className="mb-1 text-xs font-bold text-slate-800">Nhận xét và nhãn của giáo viên</h4>
              <ul className="space-y-0.5 text-xs text-slate-700">
                {s.revisions.filter((r) => r.comment).map((r) => <li key={`c${r.revision_no}`} className="whitespace-pre-wrap">#{r.revision_no}: {r.comment}</li>)}
                {s.annotations.map((a, i) => <li key={`a${i}`}><b>{String(a.payload.category ?? a.kind)}:</b> {String(a.payload.text ?? a.payload.reason ?? "—")}</li>)}
              </ul>
            </div>
          )}
          {s.source === "student" && (
            <div className="grid gap-2 rounded-lg border border-slate-200 p-3 text-xs text-slate-700 md:grid-cols-2" data-testid="admin-provenance">
              <div>
                <h4 className="mb-1 font-bold text-slate-800">Consent và chính sách</h4>
                {s.consent_reference ? (
                  <p>
                    Consent #{s.consent_reference.seq}: <b>{s.consent_reference.status}</b> · chính sách {s.consent_reference.policy_version}
                    <br />
                    <code className="break-all text-[10px]">{s.consent_reference.policy_sha256}</code>
                    <br />
                    Hiệu lực hiện tại: <b data-testid="consent-effective">{s.consent_reference.effective ? "có" : "không"}</b>
                  </p>
                ) : <p className="text-slate-400">Không có.</p>}
                {s.participation_reference && <p className="mt-1">Tham gia (#{s.participation_reference.seq}): {s.participation_reference.decision} · {s.participation_reference.source} · {fmtDate(s.participation_reference.at)}</p>}
                <p className="mt-1">Người trưởng thành (xác nhận gần nhất): <b>{s.adult_status}</b></p>
                {s.capture && <p className="mt-1" data-testid="admin-capture-status">Thu âm: <b>{s.capture.capture_status}</b> (toàn vẹn: {s.capture.capture_integrity}) · Người nói: <b>{s.capture.speaker_verification}</b></p>}
                {s.gold && s.gold.stage !== "not_applicable" && (
                  <div className="mt-1" data-testid="admin-gold">
                    Review độc lập: <b data-testid="admin-gold-stage">{s.gold.stage}</b> ({s.gold.reviews_done}/{s.gold.reviews_required})
                    {s.gold.evaluation && <> · kết quả: <b>{s.gold.evaluation.outcome}</b></>}
                    {s.gold.adjudicated && <> · đã phân xử</>}
                    {s.gold.reviews && s.gold.reviews.length > 0 && (
                      <ul className="list-disc pl-5">
                        {s.gold.reviews.map((r, i) => (
                          <li key={r.reviewer_user_id}>Giáo viên {i + 1}: {Object.entries(r.scores).map(([k, v]) => `${k} ${v}`).join(", ") || "—"}</li>
                        ))}
                      </ul>
                    )}
                  </div>
                )}
              </div>
              <div>
                <h4 className="mb-1 font-bold text-slate-800">Thời điểm ghi âm</h4>
                {s.capture_verification && (
                  <p data-testid="capture-verification">
                    {s.capture_verification.status === "recorded_after_policy_approval" ? "✓ Ghi âm sau khi chính sách được duyệt (thời điểm ghi âm đáng tin cậy)" : "✗ Chưa xác minh được thời điểm ghi âm — không đủ điều kiện đưa vào tập dữ liệu"}
                    {s.capture_verification.captured_at ? ` — ghi âm lúc ${fmtDate(s.capture_verification.captured_at)}` : ""}, chính sách được duyệt lúc {fmtDate(s.capture_verification.policy_approved_at)}.
                    <br />
                    <span className="text-slate-500">Hệ thống nhận bản ghi lúc {fmtDate(s.capture_verification.server_received_at)}, nhưng đó chỉ là giờ máy chủ nhận, không phải bằng chứng giờ ghi âm và không được dùng thay thế.</span>
                  </p>
                )}
                {s.dataset_memberships && s.dataset_memberships.length > 0 && <p className="mt-1">Đã nằm trong {s.dataset_memberships.length} phiên bản dataset.</p>}
              </div>
              {s.submission_events && s.submission_events.length > 0 && (
                <div className="md:col-span-2" data-testid="admin-events">
                  <h4 className="mb-1 font-bold text-slate-800">Nhật ký hệ thống</h4>
                  <ul className="space-y-0.5 text-slate-600">
                    {s.submission_events.map((e, i) => (
                      <li key={i}>{fmtDate(e.at)} — <b>{e.event}</b> ({e.actor_kind})</li>
                    ))}
                  </ul>
                </div>
              )}
            </div>
          )}
          {s.reviews.length > 0 && (
            <div className="rounded-lg border border-slate-200 p-3">
              <h4 className="mb-1 text-xs font-bold text-slate-800">Lịch sử review</h4>
              <ul className="space-y-0.5 text-xs text-slate-600">
                {s.reviews.map((r, i) => (
                  <li key={i}>
                    {fmtDate(r.created_at)} — {r.stage}: <b>{r.decision}</b>
                    {r.reason ? ` (${r.reason})` : ""}
                    {r.reviewer_user_id && <span className="text-slate-400"> · người review {r.reviewer_user_id.slice(0, 8)}</span>}
                  </li>
                ))}
              </ul>
            </div>
          )}
          {s.status === "pending_admin" && (
            <div className="space-y-2 rounded-lg border border-indigo-200 bg-indigo-50/40 p-3">
              <label htmlFor="decision-reason" className="text-xs font-semibold text-slate-800">
                Lý do (bắt buộc cho mọi quyết định)
              </label>
              <Textarea id="decision-reason" value={reason} onChange={(e) => setReason(e.target.value)} maxLength={2000} className="min-h-16" />
              <div className="flex flex-wrap gap-2">
                <Button size="sm" disabled={busy || !reason.trim()} onClick={() => decide("approved")} data-testid="approve-button">
                  Duyệt
                </Button>
                <Button size="sm" variant="outline" disabled={busy || !reason.trim()} onClick={() => decide("needs_correction")}>
                  Yêu cầu sửa
                </Button>
                <Button size="sm" variant="destructive" disabled={busy || !reason.trim()} onClick={() => decide("rejected")}>
                  Từ chối
                </Button>
              </div>
            </div>
          )}
          {s.status === "approved" && s.source === "student" && (s.dataset_memberships?.length ?? 0) === 0 && <IngestionPanel id={id} onChanged={() => { state.reload(); onChanged(); }} />}
          {msg && <Notice kind={msg.kind}>{msg.text}</Notice>}
        </div>
      )}
    </Gate>
  );
}

/** Admin inbox for one source (student / teacher): list + filters + detail dialog. */
export function SampleInbox({ source }: { source: TrainingSource }) {
  const [status, setStatus] = useState<SampleStatus | "">(source === "student" ? "" : "pending_admin") // student: show records still waiting for a Teacher (0/2, 1/2) too;
  const [page, setPage] = useState(1);
  const [open, setOpen] = useState<string | null>(null);
  const load = useCallback(
    () => trainingDataAdmin.listSamples({ source, status: status || undefined, page }),
    [source, status, page]
  );
  const state = useLoad(load);

  const columns: Column<SampleRow>[] = [
    { key: "created", header: "Tạo lúc", render: (r) => <span className="text-xs">{fmtDate(r.created_at)}</span> },
    { key: "task", header: "Task", render: (r) => <span className="text-xs">{TASK_LABEL[r.task]}</span>, hideBelow: "md" },
    { key: "ref", header: "Học viên", render: (r) => <code className="text-[11px]">{r.student_ref ?? "—"}</code>, hideBelow: "md" },
    { key: "ver", header: "Thang điểm", render: (r) => <ScoringVersionBadge version={r.ai_scoring_version} />, hideBelow: "lg" },
    { key: "lang", header: "Ngôn ngữ", render: (r) => <span className="text-xs">{r.language}</span>, hideBelow: "sm" },
    ...(source === "student"
      ? [{ key: "gold", header: "Review", render: (r: SampleRow) => <span className="text-xs" data-testid="gold-progress">{r.gold_progress && r.gold_progress.stage !== "not_applicable" ? `${r.gold_progress.done}/${r.gold_progress.required} · ${GOLD_LABEL[r.gold_progress.stage] ?? r.gold_progress.stage}` : "—"}</span> }]
      : []),
    { key: "status", header: "Trạng thái", render: (r) => <StatusBadge status={r.status} /> },
    {
      key: "open",
      header: "",
      align: "right",
      render: (r) => (
        <Button size="sm" variant="outline" onClick={() => setOpen(r.id)}>
          Xem
        </Button>
      ),
    },
  ];

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-end gap-3">
        <div className="w-56">
          <label htmlFor="status-filter" className="mb-1 block text-xs font-medium text-slate-600">
            Trạng thái
          </label>
          <select
            id="status-filter"
            className={SELECT_CLASS}
            value={status}
            onChange={(e) => {
              setStatus(e.target.value as SampleStatus | "");
              setPage(1);
            }}
          >
            <option value="">Tất cả</option>
            {STATUSES.map((s) => (
              <option key={s} value={s}>
                {s}
              </option>
            ))}
          </select>
        </div>
        <Button size="sm" variant="outline" onClick={state.reload}>
          Làm mới
        </Button>
      </div>
      <Gate state={state}>
        {(data) => (
          <>
            <div className="rounded-xl border border-slate-200 bg-white">
              <DataTable
                columns={columns}
                rows={data.items}
                rowKey={(r) => r.id}
                emptyTitle="Chưa có mẫu nào"
                emptyDescription={
                  source === "student"
                    ? "Mẫu của học viên chỉ xuất hiện khi chính học viên đồng ý cho bản ghi đó."
                    : "Mẫu xuất hiện khi giáo viên ghi âm nhiệm vụ được giao."
                }
              />
            </div>
            <div className="flex items-center justify-between text-xs text-slate-500">
              <span>
                {data.total} mẫu · trang {data.page}
              </span>
              <div className="flex gap-2">
                <Button size="sm" variant="outline" disabled={page <= 1} onClick={() => setPage((p) => p - 1)}>
                  Trước
                </Button>
                <Button size="sm" variant="outline" disabled={page * data.page_size >= data.total} onClick={() => setPage((p) => p + 1)}>
                  Sau
                </Button>
              </div>
            </div>
          </>
        )}
      </Gate>
      <Dialog open={open !== null} onOpenChange={(o) => !o && setOpen(null)}>
        <DialogContent className="max-h-[90vh] max-w-3xl overflow-y-auto">
          <DialogHeader>
            <DialogTitle>Chi tiết mẫu</DialogTitle>
            <DialogDescription>Âm thanh gốc, transcript, điểm và lịch sử review.</DialogDescription>
          </DialogHeader>
          {open && <SampleDetail id={open} onChanged={state.reload} />}
        </DialogContent>
      </Dialog>
    </div>
  );
}
