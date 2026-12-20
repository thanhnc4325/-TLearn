"use client";

import { use, useCallback, useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { DataTable, type Column } from "@/components/dashboard/DataTable";
import { AdminTrainingFrame } from "@/components/training-data/AdminTrainingFrame";
import { Gate, Notice, SELECT_CLASS, StatusBadge, TASK_LABEL, errMsg, fmtDate, useLoad } from "@/components/training-data/common";
import { trainingDataAdmin } from "@/services/training-data.service";
import type { ImportRecord, RecordStatus } from "@/types/training-data";

function Field({ label, value }: { label: string; value: React.ReactNode }) {
  return (
    <div>
      <dt className="text-[11px] font-medium uppercase tracking-wide text-slate-400">{label}</dt>
      <dd className="mt-0.5 break-words text-sm text-slate-800">{value || "—"}</dd>
    </div>
  );
}

export default function ExternalImportDetailPage({ params }: { params: Promise<{ importId: string }> }) {
  const { importId } = use(params);
  const load = useCallback(() => trainingDataAdmin.getImport(importId), [importId]);
  const state = useLoad(load);
  const [recStatus, setRecStatus] = useState<RecordStatus | "">("");
  const [recPage, setRecPage] = useState(1);
  const loadRecords = useCallback(
    () => trainingDataAdmin.importRecords(importId, { status: recStatus || undefined, page: recPage }),
    [importId, recStatus, recPage]
  );
  const records = useLoad(loadRecords);

  const [file, setFile] = useState<File | null>(null);
  const [lic, setLic] = useState({ name: "", rights: "", basis: "", confirmed: false });
  const [rejectReason, setRejectReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ kind: "error" | "success"; text: string } | null>(null);

  const run = async (fn: () => Promise<unknown>, ok: string) => {
    setBusy(true);
    setMsg(null);
    try {
      await fn();
      setMsg({ kind: "success", text: ok });
      state.reload();
      records.reload();
    } catch (e) {
      setMsg({ kind: "error", text: errMsg(e) });
    } finally {
      setBusy(false);
    }
  };

  const columns: Column<ImportRecord>[] = [
    { key: "i", header: "#", render: (r) => <span className="text-xs">{r.index}</span> },
    { key: "audio", header: "Âm thanh", render: (r) => <span className="break-all text-xs">{r.audio ?? "—"}</span> },
    { key: "tr", header: "Transcript", render: (r) => <span className="line-clamp-2 text-xs">{r.transcript ?? "—"}</span>, hideBelow: "md" },
    { key: "spk", header: "Người nói", render: (r) => <span className="text-xs">{r.speaker_id ?? "—"}</span>, hideBelow: "lg" },
    { key: "st", header: "Kết quả", render: (r) => <StatusBadge status={r.status} /> },
    { key: "err", header: "Lỗi", render: (r) => <span className="text-xs text-red-700">{r.errors?.join("; ") ?? ""}</span>, hideBelow: "sm" },
  ];

  return (
    <AdminTrainingFrame title="Chi tiết import" subtitle="Nguồn gốc, giấy phép, kết quả kiểm tra và quyết định duyệt.">
      <Gate state={state}>
        {(d) => {
          const finalState = d.status === "approved" || d.status === "rejected";
          return (
            <>
              <section className="space-y-4 rounded-xl border border-slate-200 bg-white p-5">
                <div className="flex flex-wrap items-center gap-2">
                  <h2 className="text-base font-bold text-slate-900">{d.name}</h2>
                  <StatusBadge status={d.status} />
                  {d.license_reviewed && <span className="text-xs font-medium text-emerald-700">Giấy phép đã được Admin xác nhận</span>}
                </div>
                <dl className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
                  <Field label="Nhà cung cấp" value={d.provider} />
                  <Field label="Phiên bản" value={d.dataset_version} />
                  <Field label="Ngôn ngữ" value={d.language} />
                  <Field label="Task huấn luyện" value={TASK_LABEL[d.task]} />
                  <Field label="Nguồn tham chiếu" value={d.source_reference} />
                  <Field label="SHA-256 gói" value={d.package_sha256 ? <span className="font-mono text-xs">{d.package_sha256}</span> : null} />
                  <Field label="Giấy phép" value={d.license_name} />
                  <Field label="Quyền sử dụng" value={d.usage_rights} />
                  <Field label="Cơ sở pháp lý" value={d.legal_basis} />
                  <Field label="Mẫu đã được duyệt" value={d.approved_samples} />
                </dl>
                {d.description && <p className="text-xs text-slate-600">{d.description}</p>}
                {d.validation_error && <Notice kind="error">Kiểm tra thất bại: {d.validation_error}</Notice>}
                {d.review_notes && <Notice kind="info">Ghi chú: {d.review_notes}</Notice>}
                <ol className="space-y-0.5 text-xs text-slate-500">
                  {d.timeline.map((t, i) => (
                    <li key={i}>{fmtDate(t.at)} — {t.event} ({t.by.slice(0, 8)}…)</li>
                  ))}
                </ol>
              </section>

              {d.status === "uploaded" && (
                <section className="space-y-3 rounded-xl border border-slate-200 bg-white p-5">
                  <h3 className="text-sm font-bold text-slate-900">Tải gói dữ liệu (.zip)</h3>
                  <p className="text-xs text-slate-500">
                    Gói chứa âm thanh (WAV, FLAC, MP3) và tệp chú thích (CSV, JSON, JSONL, TXT). Kích thước tối đa do máy chủ quy định (hiện cùng
                    giới hạn upload chung); gói lớn hơn cần change request CR-09. Gói được kiểm tra an toàn (zip-slip, symlink, nén lồng, zip-bomb)
                    và <b>không</b> tự động được duyệt.
                  </p>
                  <input
                    type="file"
                    accept=".zip,application/zip"
                    aria-label="Chọn gói zip"
                    onChange={(e) => setFile(e.target.files?.[0] ?? null)}
                    className="block w-full text-xs text-slate-600 file:mr-3 file:rounded-md file:border-0 file:bg-indigo-50 file:px-3 file:py-1.5 file:text-xs file:font-semibold file:text-indigo-700"
                  />
                  <Button size="sm" disabled={!file || busy} onClick={() => file && run(() => trainingDataAdmin.uploadPackage(importId, file), "Đã tải và kiểm tra gói dữ liệu.")}>
                    {busy ? "Đang kiểm tra..." : "Tải lên và kiểm tra"}
                  </Button>
                </section>
              )}

              {d.stats && (
                <section className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
                  {[
                    ["Tệp", d.stats.files.total],
                    ["Âm thanh hỏng", d.stats.files.invalid_audio],
                    ["Bản ghi hợp lệ", `${d.stats.records.valid}/${d.stats.records.total}`],
                    ["Không hợp lệ / trùng", `${d.stats.records.invalid} / ${d.stats.records.duplicate}`],
                  ].map(([k, v]) => (
                    <div key={String(k)} className="rounded-xl border border-slate-200 bg-white p-3">
                      <p className="text-xs text-slate-500">{k}</p>
                      <p className="text-xl font-bold tabular-nums text-slate-900">{v}</p>
                    </div>
                  ))}
                  {d.stats.unreferenced_audio.length > 0 && (
                    <div className="sm:col-span-2 lg:col-span-4">
                      <Notice kind="info">{d.stats.unreferenced_audio.length} tệp âm thanh không có bản ghi chú thích (sẽ không được dùng).</Notice>
                    </div>
                  )}
                </section>
              )}

              {d.status !== "uploaded" && (
                <section className="space-y-3 rounded-xl border border-slate-200 bg-white p-5">
                  <div className="flex flex-wrap items-end justify-between gap-3">
                    <h3 className="text-sm font-bold text-slate-900">Xem trước bản ghi</h3>
                    <select aria-label="Lọc kết quả" className={`${SELECT_CLASS} w-44`} value={recStatus} onChange={(e) => { setRecStatus(e.target.value as RecordStatus | ""); setRecPage(1); }}>
                      <option value="">Tất cả</option>
                      <option value="valid">Hợp lệ</option>
                      <option value="invalid">Không hợp lệ</option>
                      <option value="duplicate">Trùng lặp</option>
                    </select>
                  </div>
                  <Gate state={records}>
                    {(p) => (
                      <>
                        <DataTable columns={columns} rows={p.records} rowKey={(r) => String(r.index)} emptyTitle="Không có bản ghi" />
                        <div className="flex justify-end gap-2">
                          <Button size="sm" variant="outline" disabled={recPage <= 1} onClick={() => setRecPage((n) => n - 1)}>Trước</Button>
                          <Button size="sm" variant="outline" disabled={p.records.length < 25} onClick={() => setRecPage((n) => n + 1)}>Sau</Button>
                        </div>
                      </>
                    )}
                  </Gate>
                </section>
              )}

              {d.status === "validated" && (
                <section className="space-y-3 rounded-xl border border-indigo-200 bg-indigo-50/30 p-5">
                  <h3 className="text-sm font-bold text-slate-900">Xác nhận giấy phép và quyền sử dụng</h3>
                  <p className="text-xs text-slate-600">Đây là hành động xác nhận có chủ đích của Admin. Chưa xác nhận thì không thể duyệt.</p>
                  <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                    <Input aria-label="Tên giấy phép" placeholder="Tên giấy phép (ví dụ CC-BY-4.0)" value={lic.name} onChange={(e) => setLic((p) => ({ ...p, name: e.target.value }))} maxLength={255} disabled={d.license_reviewed} />
                    <Input aria-label="Cơ sở pháp lý" placeholder="Cơ sở pháp lý / consent (nếu có)" value={lic.basis} onChange={(e) => setLic((p) => ({ ...p, basis: e.target.value }))} maxLength={4000} disabled={d.license_reviewed} />
                  </div>
                  <Textarea aria-label="Quyền sử dụng" placeholder="Quyền sử dụng được phép (huấn luyện mô hình? thương mại?)" value={lic.rights} onChange={(e) => setLic((p) => ({ ...p, rights: e.target.value }))} maxLength={4000} disabled={d.license_reviewed} />
                  {!d.license_reviewed && (
                    <label className="flex items-start gap-2 text-xs text-slate-700">
                      <input type="checkbox" checked={lic.confirmed} onChange={(e) => setLic((p) => ({ ...p, confirmed: e.target.checked }))} className="mt-0.5" />
                      Tôi đã đọc giấy phép và xác nhận bộ dữ liệu này được phép dùng để huấn luyện theo các quyền ghi ở trên.
                    </label>
                  )}
                  {!d.license_reviewed && (
                    <Button size="sm" disabled={busy || !lic.confirmed || !lic.name.trim() || !lic.rights.trim()} onClick={() => run(() => trainingDataAdmin.reviewLicense(importId, { licenseName: lic.name.trim(), usageRights: lic.rights.trim(), legalBasis: lic.basis.trim() || undefined, confirmed: true }), "Đã xác nhận giấy phép.")}>
                      Xác nhận giấy phép
                    </Button>
                  )}
                </section>
              )}

              {!finalState && (
                <section className="space-y-3 rounded-xl border border-slate-200 bg-white p-5">
                  <h3 className="text-sm font-bold text-slate-900">Quyết định</h3>
                  <p className="text-xs text-slate-500">
                    Duyệt sẽ biến các bản ghi hợp lệ thành mẫu đã duyệt (tất cả hoặc không gì). Duyệt không tự tạo dataset và không bắt đầu huấn luyện.
                  </p>
                  <div className="flex flex-wrap items-center gap-2">
                    <Button size="sm" disabled={busy || d.status !== "validated" || !d.license_reviewed} onClick={() => run(() => trainingDataAdmin.approveImport(importId), "Đã duyệt import.")}>
                      Duyệt import
                    </Button>
                    <Input aria-label="Lý do từ chối" placeholder="Lý do từ chối (bắt buộc)" value={rejectReason} onChange={(e) => setRejectReason(e.target.value)} maxLength={2000} className="max-w-xs" />
                    <Button size="sm" variant="destructive" disabled={busy || !rejectReason.trim()} onClick={() => run(() => trainingDataAdmin.rejectImport(importId, rejectReason.trim()), "Đã từ chối import.")}>
                      Từ chối
                    </Button>
                  </div>
                </section>
              )}
              {msg && <Notice kind={msg.kind}>{msg.text}</Notice>}
            </>
          );
        }}
      </Gate>
    </AdminTrainingFrame>
  );
}
