"use client";

import { useCallback, useState } from "react";
import Link from "next/link";
import { Plus } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { DataTable, type Column } from "@/components/dashboard/DataTable";
import { AdminTrainingFrame } from "@/components/training-data/AdminTrainingFrame";
import { Gate, Notice, SELECT_CLASS, StatusBadge, TASK_LABEL, errMsg, fmtDate, useLoad } from "@/components/training-data/common";
import { trainingDataAdmin } from "@/services/training-data.service";
import type { ImportRow, ImportStatus, TrainingTask } from "@/types/training-data";

const STATUSES: ImportStatus[] = ["uploaded", "validating", "validated", "validation_failed", "approved", "rejected"];

function CreateImportDialog({ open, onClose, onCreated }: { open: boolean; onClose: () => void; onCreated: (id: string) => void }) {
  const [f, setF] = useState({ name: "", provider: "", version: "", language: "en", task: "asr" as TrainingTask, description: "", source: "" });
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const set = <K extends keyof typeof f>(k: K, v: (typeof f)[K]) => setF((p) => ({ ...p, [k]: v }));
  const valid = f.name.trim() && f.provider.trim() && f.version.trim() && f.language.trim().length >= 2;

  const submit = async () => {
    setBusy(true);
    setErr(null);
    try {
      const created = await trainingDataAdmin.createImport({
        name: f.name.trim(),
        provider: f.provider.trim(),
        datasetVersion: f.version.trim(),
        language: f.language.trim(),
        intendedTask: f.task,
        description: f.description.trim() || undefined,
        sourceReference: f.source.trim() || undefined,
      });
      onCreated(created.id);
      onClose();
    } catch (e) {
      setErr(errMsg(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-h-[90vh] max-w-xl overflow-y-auto">
        <DialogHeader>
          <DialogTitle>Tạo import bộ dữ liệu ngoài</DialogTitle>
          <DialogDescription>
            Khai báo nguồn gốc trước. Giấy phép và quyền sử dụng sẽ được xác nhận ở bước sau, sau khi gói dữ liệu được kiểm tra.
          </DialogDescription>
        </DialogHeader>
        <div className="space-y-3">
          <Input aria-label="Tên bộ dữ liệu" placeholder="Tên bộ dữ liệu" value={f.name} onChange={(e) => set("name", e.target.value)} maxLength={255} />
          <Input aria-label="Nhà cung cấp" placeholder="Nguồn / nhà cung cấp" value={f.provider} onChange={(e) => set("provider", e.target.value)} maxLength={255} />
          <div className="grid grid-cols-2 gap-3">
            <label className="text-xs font-medium text-slate-600">
              Phiên bản
              <Input value={f.version} onChange={(e) => set("version", e.target.value)} maxLength={100} />
            </label>
            <label className="text-xs font-medium text-slate-600">
              Ngôn ngữ
              <Input value={f.language} onChange={(e) => set("language", e.target.value)} maxLength={16} />
            </label>
          </div>
          <label className="block text-xs font-medium text-slate-600">
            Task huấn luyện dự kiến
            <select className={SELECT_CLASS} value={f.task} onChange={(e) => set("task", e.target.value as TrainingTask)}>
              {Object.entries(TASK_LABEL).map(([v, l]) => (
                <option key={v} value={v}>
                  {l}
                </option>
              ))}
            </select>
          </label>
          <Input aria-label="Liên kết nguồn" placeholder="Liên kết / tham chiếu nguồn (tùy chọn)" value={f.source} onChange={(e) => set("source", e.target.value)} maxLength={1024} />
          <Textarea aria-label="Mô tả" placeholder="Mô tả (tùy chọn)" value={f.description} onChange={(e) => set("description", e.target.value)} maxLength={4000} />
          {err && <Notice kind="error">{err}</Notice>}
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>Hủy</Button>
          <Button disabled={!valid || busy} onClick={submit}>{busy ? "Đang tạo..." : "Tạo import"}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

export default function ExternalImportsPage() {
  const [status, setStatus] = useState<ImportStatus | "">("");
  const [page, setPage] = useState(1);
  const [creating, setCreating] = useState(false);
  const load = useCallback(() => trainingDataAdmin.listImports({ status: status || undefined, page }), [status, page]);
  const state = useLoad(load);

  const columns: Column<ImportRow>[] = [
    { key: "name", header: "Bộ dữ liệu", render: (r) => <span className="text-xs font-medium text-slate-800">{r.name} <span className="text-slate-400">{r.dataset_version}</span></span> },
    { key: "provider", header: "Nguồn", render: (r) => <span className="text-xs">{r.provider}</span>, hideBelow: "md" },
    { key: "task", header: "Task", render: (r) => <span className="text-xs">{TASK_LABEL[r.task]}</span>, hideBelow: "lg" },
    { key: "records", header: "Bản ghi", render: (r) => <span className="text-xs">{r.stats ? `${r.stats.records.valid}/${r.stats.records.total} hợp lệ` : "—"}</span>, hideBelow: "sm" },
    { key: "created", header: "Tạo lúc", render: (r) => <span className="text-xs">{fmtDate(r.created_at)}</span>, hideBelow: "lg" },
    { key: "status", header: "Trạng thái", render: (r) => <StatusBadge status={r.status} /> },
    { key: "open", header: "", align: "right", render: (r) => <Link href={`/admin/ai/training-data/external/${r.id}`} className="text-xs font-medium text-indigo-700 hover:underline">Mở</Link> },
  ];

  return (
    <AdminTrainingFrame
      title="Import bộ dữ liệu ngoài"
      subtitle="Nguồn độc lập: tải gói → kiểm tra → xem trước → xác nhận giấy phép → duyệt hoặc từ chối. Không có bước nào tự động."
      actions={
        <Button size="sm" onClick={() => setCreating(true)}>
          <Plus className="h-4 w-4" />
          Tạo import
        </Button>
      }
    >
      <div className="w-56">
        <label htmlFor="imp-status" className="mb-1 block text-xs font-medium text-slate-600">Trạng thái</label>
        <select id="imp-status" className={SELECT_CLASS} value={status} onChange={(e) => { setStatus(e.target.value as ImportStatus | ""); setPage(1); }}>
          <option value="">Tất cả</option>
          {STATUSES.map((s) => <option key={s} value={s}>{s}</option>)}
        </select>
      </div>
      <Gate state={state}>
        {(data) => (
          <>
            <div className="rounded-xl border border-slate-200 bg-white">
              <DataTable columns={columns} rows={data.items} rowKey={(r) => r.id} emptyTitle="Chưa có import nào" emptyDescription="Tạo import đầu tiên để tải một bộ dữ liệu ngoài." />
            </div>
            <div className="flex items-center justify-between text-xs text-slate-500">
              <span>{data.total} import</span>
              <div className="flex gap-2">
                <Button size="sm" variant="outline" disabled={page <= 1} onClick={() => setPage((p) => p - 1)}>Trước</Button>
                <Button size="sm" variant="outline" disabled={page * data.page_size >= data.total} onClick={() => setPage((p) => p + 1)}>Sau</Button>
              </div>
            </div>
          </>
        )}
      </Gate>
      <CreateImportDialog open={creating} onClose={() => setCreating(false)} onCreated={() => state.reload()} />
    </AdminTrainingFrame>
  );
}
