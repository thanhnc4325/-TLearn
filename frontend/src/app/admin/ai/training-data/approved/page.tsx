"use client";

import { useCallback, useState } from "react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { DataTable, type Column } from "@/components/dashboard/DataTable";
import { AdminTrainingFrame } from "@/components/training-data/AdminTrainingFrame";
import { Gate, Notice, SELECT_CLASS, SOURCE_LABEL, StatusBadge, TASK_LABEL, errMsg, fmtDate, useLoad } from "@/components/training-data/common";
import { trainingDataAdmin } from "@/services/training-data.service";
import type { DatasetRow, SampleRow, TrainingSource, TrainingTask } from "@/types/training-data";

function AddToVersionDialog({ ids, open, onClose, onDone }: { ids: string[]; open: boolean; onClose: () => void; onDone: () => void }) {
  const datasets = useLoad(trainingDataAdmin.listDatasets);
  const [versionId, setVersionId] = useState("");
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<{ kind: "error" | "success"; text: string; refused?: { sample_id: string; message: string }[] } | null>(null);

  const submit = async () => {
    setBusy(true);
    setResult(null);
    try {
      const r = await trainingDataAdmin.addMembers(versionId, ids);
      setResult({ kind: r.added > 0 ? "success" : "error", text: `Đã thêm ${r.added} mẫu, từ chối ${r.refused.length}.`, refused: r.refused });
      if (r.added > 0) onDone();
    } catch (e) {
      setResult({ kind: "error", text: errMsg(e) });
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-w-lg">
        <DialogHeader>
          <DialogTitle>Thêm {ids.length} mẫu vào phiên bản nháp</DialogTitle>
          <DialogDescription>Chỉ phiên bản nháp nhận mẫu. Mẫu sai task, chưa duyệt, thuộc benchmark hoặc đã rút consent sẽ bị từ chối kèm lý do.</DialogDescription>
        </DialogHeader>
        <Gate state={datasets}>
          {(list: DatasetRow[]) => {
            const drafts = list.flatMap((d) => d.versions.filter((v) => v.status === "draft").map((v) => ({ d, v })));
            return drafts.length === 0 ? (
              <Notice kind="info">Chưa có phiên bản nháp. Tạo dataset và phiên bản ở mục &quot;Phiên bản dataset&quot;.</Notice>
            ) : (
              <select aria-label="Phiên bản nháp" className={SELECT_CLASS} value={versionId} onChange={(e) => setVersionId(e.target.value)}>
                <option value="">Chọn phiên bản nháp…</option>
                {drafts.map(({ d, v }) => (
                  <option key={v.id} value={v.id}>
                    {d.name} · v{v.version_no} ({TASK_LABEL[d.task]})
                  </option>
                ))}
              </select>
            );
          }}
        </Gate>
        {result && (
          <div className="space-y-1">
            <Notice kind={result.kind}>{result.text}</Notice>
            {result.refused && result.refused.length > 0 && (
              <ul className="max-h-32 space-y-0.5 overflow-y-auto text-xs text-slate-600">
                {result.refused.map((r) => (
                  <li key={r.sample_id}>{r.sample_id.slice(0, 8)}…: {r.message}</li>
                ))}
              </ul>
            )}
          </div>
        )}
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>Đóng</Button>
          <Button disabled={!versionId || busy} onClick={submit}>{busy ? "Đang thêm..." : "Thêm vào phiên bản"}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

export default function ApprovedDataPage() {
  const [source, setSource] = useState<TrainingSource | "">("");
  const [task, setTask] = useState<TrainingTask | "">("");
  const [page, setPage] = useState(1);
  const [picked, setPicked] = useState<string[]>([]);
  const [adding, setAdding] = useState(false);
  const load = useCallback(() => trainingDataAdmin.approved({ source: source || undefined, task: task || undefined, page }), [source, task, page]);
  const state = useLoad(load);

  const toggle = (id: string, on: boolean) => setPicked((p) => (on ? [...p, id] : p.filter((x) => x !== id)));
  const columns: Column<SampleRow>[] = [
    { key: "pick", header: "", render: (r) => <input type="checkbox" aria-label="Chọn mẫu" checked={picked.includes(r.id)} onChange={(e) => toggle(r.id, e.target.checked)} /> },
    { key: "source", header: "Nguồn", render: (r) => <span className="text-xs font-medium">{SOURCE_LABEL[r.source]}</span> },
    { key: "task", header: "Task", render: (r) => <span className="text-xs">{TASK_LABEL[r.task]}</span>, hideBelow: "md" },
    { key: "lang", header: "Ngôn ngữ", render: (r) => <span className="text-xs">{r.language}</span>, hideBelow: "sm" },
    { key: "created", header: "Tạo lúc", render: (r) => <span className="text-xs">{fmtDate(r.created_at)}</span>, hideBelow: "lg" },
    { key: "status", header: "Trạng thái", render: (r) => <StatusBadge status={r.status} /> },
  ];

  return (
    <AdminTrainingFrame
      title="Dữ liệu đã duyệt"
      subtitle="Kho mẫu đã qua duyệt từ cả ba nguồn. Chọn mẫu để thêm vào một phiên bản dataset nháp."
      actions={
        <Button size="sm" disabled={picked.length === 0} onClick={() => setAdding(true)}>
          Thêm vào dataset ({picked.length})
        </Button>
      }
    >
      <div className="flex flex-wrap gap-3">
        <label className="text-xs font-medium text-slate-600">
          Nguồn
          <select className={`${SELECT_CLASS} w-48`} value={source} onChange={(e) => { setSource(e.target.value as TrainingSource | ""); setPage(1); }}>
            <option value="">Tất cả</option>
            {Object.entries(SOURCE_LABEL).map(([v, l]) => <option key={v} value={v}>{l}</option>)}
          </select>
        </label>
        <label className="text-xs font-medium text-slate-600">
          Task
          <select className={`${SELECT_CLASS} w-56`} value={task} onChange={(e) => { setTask(e.target.value as TrainingTask | ""); setPage(1); }}>
            <option value="">Tất cả</option>
            {Object.entries(TASK_LABEL).map(([v, l]) => <option key={v} value={v}>{l}</option>)}
          </select>
        </label>
      </div>
      <Gate state={state}>
        {(data) => (
          <>
            <div className="rounded-xl border border-slate-200 bg-white">
              <DataTable columns={columns} rows={data.items} rowKey={(r) => r.id} emptyTitle="Chưa có mẫu đã duyệt" emptyDescription="Mẫu xuất hiện ở đây sau khi Admin duyệt từ một trong ba nguồn." />
            </div>
            <div className="flex items-center justify-between text-xs text-slate-500">
              <span>{data.total} mẫu đã duyệt</span>
              <div className="flex gap-2">
                <Button size="sm" variant="outline" disabled={page <= 1} onClick={() => setPage((p) => p - 1)}>Trước</Button>
                <Button size="sm" variant="outline" disabled={page * data.page_size >= data.total} onClick={() => setPage((p) => p + 1)}>Sau</Button>
              </div>
            </div>
          </>
        )}
      </Gate>
      <AddToVersionDialog ids={picked} open={adding} onClose={() => setAdding(false)} onDone={() => setPicked([])} />
    </AdminTrainingFrame>
  );
}
