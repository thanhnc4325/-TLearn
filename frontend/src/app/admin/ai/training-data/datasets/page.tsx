"use client";

import { useCallback, useState } from "react";
import { Plus } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { AdminTrainingFrame } from "@/components/training-data/AdminTrainingFrame";
import { Gate, Notice, SELECT_CLASS, SOURCE_LABEL, StatusBadge, TASK_LABEL, errMsg, fmtDate, useLoad } from "@/components/training-data/common";
import { trainingDataAdmin } from "@/services/training-data.service";
import type { DatasetRow, TrainingTask, VersionDetail } from "@/types/training-data";

function VersionPanel({ id, onChanged }: { id: string; onChanged: () => void }) {
  const load = useCallback(() => trainingDataAdmin.getVersion(id), [id]);
  const state = useLoad(load);
  const [seed, setSeed] = useState(42);
  const [ratios, setRatios] = useState({ train: 0.8, validation: 0.1, test: 0.1 });
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ kind: "error" | "success"; text: string } | null>(null);
  const total = Math.round((ratios.train + ratios.validation + ratios.test) * 1000) / 1000;

  const lock = async () => {
    setBusy(true);
    setMsg(null);
    try {
      const r = await trainingDataAdmin.lockVersion(id, { seed, ...ratios });
      setMsg({ kind: "success", text: `Đã khóa phiên bản (${r.member_count} mẫu). Hash nội dung: ${r.content_sha256.slice(0, 16)}…` });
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
      {(v: VersionDetail) => (
        <div className="space-y-4 text-sm">
          <div className="flex flex-wrap items-center gap-2">
            <StatusBadge status={v.status} />
            <span className="text-xs text-slate-500">
              {v.dataset.name} · v{v.version_no} · {TASK_LABEL[v.dataset.task]} · {v.total_members} mẫu
            </span>
          </div>
          {v.content_sha256 && <p className="break-all font-mono text-[11px] text-slate-500">sha256: {v.content_sha256}</p>}
          {v.members_with_withdrawn_consent > 0 && (
            <Notice kind="error">
              {v.members_with_withdrawn_consent} mẫu trong phiên bản này đã bị rút consent. Phiên bản đã khóa không bị sửa — hãy tạo phiên bản thay thế trước khi huấn luyện.
            </Notice>
          )}
          {v.status === "locked" && (v.blockers?.length ?? 0) > 0 && (
            <Notice kind="error">
              <span data-testid="version-blockers">
                {v.blockers!.length} mẫu không còn được phép dùng ({Array.from(new Set(v.blockers!.map((b) => b.reason))).join(", ")}). Phiên bản đã khóa không bị sửa và <b>không được dùng để huấn luyện</b> cho tới khi được thay thế.
              </span>{" "}
              <button
                className="font-medium underline"
                disabled={busy}
                onClick={async () => {
                  setBusy(true);
                  setMsg(null);
                  try {
                    const r = await trainingDataAdmin.replaceVersion(id);
                    setMsg({ kind: "success", text: `Đã tạo phiên bản thay thế (bản nháp) giữ ${r.kept_members} mẫu, loại ${r.removed_members} mẫu. Hãy khóa phiên bản mới sau khi kiểm tra.` });
                    onChanged();
                  } catch (e) {
                    setMsg({ kind: "error", text: errMsg(e) });
                  } finally {
                    setBusy(false);
                  }
                }}
              >
                Tạo phiên bản thay thế
              </button>
            </Notice>
          )}
          <div className="rounded-lg border border-slate-200 p-3">
            <h4 className="mb-1 text-xs font-bold text-slate-800">Phân bố theo nguồn và split</h4>
            {Object.keys(v.stats_by_source_and_split).length === 0 ? (
              <p className="text-xs text-slate-400">Chưa có thành viên.</p>
            ) : (
              <ul className="space-y-0.5 text-xs text-slate-700">
                {Object.entries(v.stats_by_source_and_split).map(([src, splits]) => (
                  <li key={src}>
                    <b>{SOURCE_LABEL[src]}</b>: {Object.entries(splits).map(([k, n]) => `${k} ${n}`).join(" · ")}
                  </li>
                ))}
              </ul>
            )}
          </div>
          {v.status === "draft" ? (
            <div className="space-y-2 rounded-lg border border-indigo-200 bg-indigo-50/40 p-3">
              <h4 className="text-xs font-bold text-slate-800">Khóa phiên bản (bất biến)</h4>
              <p className="text-xs text-slate-600">
                Khóa sẽ chia train/validation/test theo nhóm nguồn (không rò rỉ giữa các split), tính hash nội dung và không cho sửa nữa. Split rỗng sẽ bị báo lỗi, không bị ẩn.
              </p>
              <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
                <label className="text-xs font-medium text-slate-600">Seed<Input type="number" min={0} value={seed} onChange={(e) => setSeed(Number(e.target.value))} /></label>
                {(["train", "validation", "test"] as const).map((k) => (
                  <label key={k} className="text-xs font-medium text-slate-600">
                    {k}
                    <Input type="number" min={0} max={1} step={0.05} value={ratios[k]} onChange={(e) => setRatios((r) => ({ ...r, [k]: Number(e.target.value) }))} />
                  </label>
                ))}
              </div>
              <Button size="sm" disabled={busy || v.total_members === 0 || Math.abs(total - 1) > 0.0001} onClick={lock}>
                {busy ? "Đang khóa..." : "Khóa phiên bản"}
              </Button>
              {Math.abs(total - 1) > 0.0001 && <p className="text-xs text-red-600">Tổng tỉ lệ phải bằng 1 (hiện {total}).</p>}
            </div>
          ) : (
            <p className="text-xs text-slate-500">Khóa lúc {fmtDate(v.locked_at)} · seed {v.seed} · tỉ lệ {JSON.stringify(v.split_ratios)}</p>
          )}
          {v.members.length > 0 && (
            <div className="max-h-48 overflow-y-auto rounded-lg border border-slate-200 p-3">
              <h4 className="mb-1 text-xs font-bold text-slate-800">Thành viên (trang {v.page})</h4>
              <ul className="space-y-0.5 text-xs text-slate-600">
                {v.members.map((m) => (
                  <li key={m.sample_id}>{m.sample_id.slice(0, 8)}… · {SOURCE_LABEL[m.source]} · {m.split ?? "chưa chia"}</li>
                ))}
              </ul>
            </div>
          )}
          {msg && <Notice kind={msg.kind}>{msg.text}</Notice>}
        </div>
      )}
    </Gate>
  );
}

function Exclusions() {
  const state = useLoad(trainingDataAdmin.listExclusions);
  const [f, setF] = useState({ kind: "source_group" as "sample_id" | "audio_sha256" | "source_group", value: "", reason: "" });
  const [msg, setMsg] = useState<{ kind: "error" | "success"; text: string } | null>(null);
  const add = async () => {
    setMsg(null);
    try {
      await trainingDataAdmin.addExclusion({ kind: f.kind, value: f.value.trim(), reason: f.reason.trim() });
      setF((p) => ({ ...p, value: "", reason: "" }));
      state.reload();
      setMsg({ kind: "success", text: "Đã thêm mục loại trừ." });
    } catch (e) {
      setMsg({ kind: "error", text: errMsg(e) });
    }
  };
  return (
    <section className="space-y-3 rounded-xl border border-slate-200 bg-white p-5">
      <h3 className="text-sm font-bold text-slate-900">Loại trừ benchmark (chống rò rỉ)</h3>
      <p className="text-xs text-slate-500">Mẫu, âm thanh hoặc nhóm nguồn nằm ở đây không bao giờ được vào dataset huấn luyện. Mục loại trừ chỉ thêm, không sửa hay xóa.</p>
      <div className="grid grid-cols-1 gap-2 sm:grid-cols-[10rem_1fr_1fr_auto]">
        <select aria-label="Loại" className={SELECT_CLASS} value={f.kind} onChange={(e) => setF((p) => ({ ...p, kind: e.target.value as typeof f.kind }))}>
          <option value="source_group">Nhóm nguồn</option>
          <option value="sample_id">Mã mẫu</option>
          <option value="audio_sha256">SHA-256 âm thanh</option>
        </select>
        <Input aria-label="Giá trị" placeholder="Giá trị" value={f.value} onChange={(e) => setF((p) => ({ ...p, value: e.target.value }))} maxLength={255} />
        <Input aria-label="Lý do" placeholder="Lý do" value={f.reason} onChange={(e) => setF((p) => ({ ...p, reason: e.target.value }))} maxLength={2000} />
        <Button size="sm" disabled={!f.value.trim() || !f.reason.trim()} onClick={add}>Thêm</Button>
      </div>
      {msg && <Notice kind={msg.kind}>{msg.text}</Notice>}
      <Gate state={state}>
        {(list) =>
          list.length === 0 ? (
            <p className="text-xs text-slate-400">Chưa có mục loại trừ nào.</p>
          ) : (
            <ul className="space-y-0.5 text-xs text-slate-600">
              {list.map((e) => (
                <li key={e.id}><b>{e.kind}</b>: <span className="font-mono">{e.value}</span> — {e.reason} ({fmtDate(e.created_at)})</li>
              ))}
            </ul>
          )
        }
      </Gate>
    </section>
  );
}

export default function DatasetsPage() {
  const state = useLoad(trainingDataAdmin.listDatasets);
  const [creating, setCreating] = useState(false);
  const [name, setName] = useState("");
  const [task, setTask] = useState<TrainingTask>("asr");
  const [open, setOpen] = useState<string | null>(null);
  const [msg, setMsg] = useState<{ kind: "error" | "success"; text: string } | null>(null);

  const createDataset = async () => {
    setMsg(null);
    try {
      await trainingDataAdmin.createDataset({ name: name.trim(), taskType: task });
      setName("");
      setCreating(false);
      state.reload();
    } catch (e) {
      setMsg({ kind: "error", text: errMsg(e) });
    }
  };
  const newVersion = async (id: string) => {
    setMsg(null);
    try {
      await trainingDataAdmin.createVersion(id);
      state.reload();
    } catch (e) {
      setMsg({ kind: "error", text: errMsg(e) });
    }
  };

  return (
    <AdminTrainingFrame
      title="Phiên bản dataset"
      subtitle="Mỗi dataset thuộc một task. Phiên bản được tạo thủ công, nhận mẫu đã duyệt, rồi khóa thành bản bất biến. Không có dataset nào tự được tạo."
      actions={
        <Button size="sm" onClick={() => setCreating((c) => !c)}>
          <Plus className="h-4 w-4" />
          Tạo dataset
        </Button>
      }
    >
      {creating && (
        <section className="flex flex-wrap items-end gap-3 rounded-xl border border-slate-200 bg-white p-4">
          <label className="text-xs font-medium text-slate-600">Tên dataset<Input value={name} onChange={(e) => setName(e.target.value)} maxLength={255} /></label>
          <label className="text-xs font-medium text-slate-600">
            Task
            <select className={`${SELECT_CLASS} w-56`} value={task} onChange={(e) => setTask(e.target.value as TrainingTask)}>
              {Object.entries(TASK_LABEL).map(([v, l]) => <option key={v} value={v}>{l}</option>)}
            </select>
          </label>
          <Button size="sm" disabled={!name.trim()} onClick={createDataset}>Tạo</Button>
        </section>
      )}
      {msg && <Notice kind={msg.kind}>{msg.text}</Notice>}
      <Gate state={state}>
        {(list: DatasetRow[]) =>
          list.length === 0 ? (
            <Notice kind="info">Chưa có dataset nào. Tạo dataset đầu tiên khi đã có mẫu được duyệt.</Notice>
          ) : (
            <div className="space-y-3">
              {list.map((d) => (
                <section key={d.id} className="rounded-xl border border-slate-200 bg-white p-4">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div>
                      <h3 className="text-sm font-bold text-slate-900">{d.name}</h3>
                      <p className="text-xs text-slate-500">{TASK_LABEL[d.task]} · tạo {fmtDate(d.created_at)}</p>
                    </div>
                    <Button size="sm" variant="outline" onClick={() => newVersion(d.id)}>Tạo phiên bản mới</Button>
                  </div>
                  <ul className="mt-3 space-y-1">
                    {d.versions.length === 0 && <li className="text-xs text-slate-400">Chưa có phiên bản.</li>}
                    {d.versions.map((v) => (
                      <li key={v.id} className="flex flex-wrap items-center justify-between gap-2 text-xs text-slate-700">
                        <span>v{v.version_no} <StatusBadge status={v.status} /> {v.member_count ?? 0} mẫu</span>
                        <Button size="sm" variant="ghost" onClick={() => setOpen(v.id)}>Chi tiết</Button>
                      </li>
                    ))}
                  </ul>
                </section>
              ))}
            </div>
          )
        }
      </Gate>
      <Exclusions />
      <Dialog open={open !== null} onOpenChange={(o) => !o && setOpen(null)}>
        <DialogContent className="max-h-[90vh] max-w-2xl overflow-y-auto">
          <DialogHeader>
            <DialogTitle>Phiên bản dataset</DialogTitle>
            <DialogDescription>Thống kê, thành viên và khóa phiên bản.</DialogDescription>
          </DialogHeader>
          {open && <VersionPanel id={open} onChanged={state.reload} />}
        </DialogContent>
      </Dialog>
    </AdminTrainingFrame>
  );
}
