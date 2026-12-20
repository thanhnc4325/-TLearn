"use client";

import { useCallback, useState, type FormEvent } from "react";
import { EmptyState } from "@/components/dashboard/states";
import { AiCenterFrame, CenterGate, KV, Mono, Panel, ReasonAction, short, useCenterLoad } from "@/components/ai-center/AiCenterFrame";
import { Notice, StatusBadge, errMsg, fmtDate } from "@/components/training-data/common";
import { Badge } from "@/components/ui/badge";
import { aiCenter, newIdempotencyKey } from "@/services/ai-center.service";
import type { DatasetSource } from "@/types/ai-center";

const ORIGINS: { value: DatasetSource["origin"]; label: string }[] = [
  { value: "synthetic_generated", label: "Dữ liệu tổng hợp (synthetic)" },
  { value: "baseline_pseudo_labels", label: "Nhãn giả (silver) từ model baseline" },
];

function SourceFields({ source, onChange }: { source: DatasetSource; onChange: (s: DatasetSource) => void }) {
  return (
    <div className="space-y-2">
      <label className="block text-xs font-medium text-slate-700">
        Nguồn dữ liệu
        <select value={source.origin} onChange={(e) => onChange({ ...source, origin: e.target.value as DatasetSource["origin"] })} className="mt-1 w-full rounded-md border border-slate-300 px-2 py-1.5 text-xs">
          {ORIGINS.map((o) => (
            <option key={o.value} value={o.value}>{o.label}</option>
          ))}
        </select>
      </label>
      <label className="block text-xs font-medium text-slate-700">
        Mô tả nguồn
        <input value={source.description} onChange={(e) => onChange({ ...source, description: e.target.value })} required minLength={5} maxLength={500} className="mt-1 w-full rounded-md border border-slate-300 px-2 py-1 text-xs" />
      </label>
      <label className="block text-xs font-medium text-slate-700">
        Số bản ghi dự kiến (tùy chọn)
        <input type="number" min={0} value={source.expected_records ?? ""} onChange={(e) => onChange({ ...source, expected_records: e.target.value === "" ? null : Number(e.target.value) })} className="mt-1 w-full rounded-md border border-slate-300 px-2 py-1 text-xs" />
      </label>
      <label className="flex items-center gap-2 text-xs text-slate-700">
        <input type="checkbox" checked={source.contains_personal_data} onChange={(e) => onChange({ ...source, contains_personal_data: e.target.checked })} />
        Có chứa dữ liệu cá nhân / audio thật (hệ thống sẽ từ chối)
      </label>
    </div>
  );
}

const EMPTY_SOURCE: DatasetSource = { origin: "synthetic_generated", description: "", contains_personal_data: false, expected_records: null };

function CreateDataset({ onCreated }: { onCreated: () => void }) {
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [source, setSource] = useState<DatasetSource>(EMPTY_SOURCE);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ kind: "success" | "error"; text: string } | null>(null);
  const [key, setKey] = useState(() => newIdempotencyKey());

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (busy) return;
    setBusy(true);
    setMsg(null);
    try {
      const r = await aiCenter.createDataset({ name, description, source, reason: reason.trim() }, key);
      setMsg({ kind: "success", text: `Đã tạo dataset (version ${r.version_no}, ${r.status}). ${r.note}` });
      setKey(newIdempotencyKey());
      setName("");
      onCreated();
    } catch (err) {
      setMsg({ kind: "error", text: errMsg(err) });
    } finally {
      setBusy(false);
    }
  }

  return (
    <Panel title="Tạo dataset (chỉ metadata)">
      <form onSubmit={submit} className="space-y-3" aria-label="Tạo dataset">
        <label className="block text-xs font-medium text-slate-700">
          Tên (a-z, 0-9, _ hoặc -)
          <input value={name} onChange={(e) => setName(e.target.value)} required className="mt-1 w-full rounded-md border border-slate-300 px-2 py-1 text-xs" />
        </label>
        <label className="block text-xs font-medium text-slate-700">
          Mô tả
          <input value={description} onChange={(e) => setDescription(e.target.value)} maxLength={1000} className="mt-1 w-full rounded-md border border-slate-300 px-2 py-1 text-xs" />
        </label>
        <p className="text-[11px] text-slate-500">Task: <Mono>speaking_rubric_scoring</Mono> · schema: rubric 40/25/20/15, nhãn silver. Dữ liệu Gold/giáo viên chưa được phép (vòng đời Gold đang chờ quyết định).</p>
        <SourceFields source={source} onChange={setSource} />
        <label className="block text-xs font-medium text-slate-700">
          Lý do (bắt buộc)
          <input value={reason} onChange={(e) => setReason(e.target.value)} required minLength={5} maxLength={500} className="mt-1 w-full rounded-md border border-slate-300 px-2 py-1 text-xs" />
        </label>
        <button type="submit" disabled={busy || name.length < 3 || source.description.trim().length < 5 || reason.trim().length < 5} className="rounded-md bg-indigo-600 px-3 py-1.5 text-xs font-medium text-white disabled:opacity-40">
          {busy ? "Đang gửi..." : "Tạo dataset nháp"}
        </button>
        {msg && <Notice kind={msg.kind}>{msg.text}</Notice>}
      </form>
    </Panel>
  );
}

function DraftActions({ datasetId, versionId, source, onSaved }: { datasetId: string; versionId: string; source: DatasetSource; onSaved: (message: string) => void }) {
  const [draft, setDraft] = useState<DatasetSource>(source);
  return (
    <div className="space-y-2 rounded-lg border border-slate-200 p-3">
      <p className="text-xs font-semibold text-slate-700">Sửa khai báo của version nháp</p>
      <SourceFields source={draft} onChange={setDraft} />
      {/* the result is reported to the PARENT: this component is re-keyed by the declaration revision after the reload, so a message kept inside it would vanish with the old instance */}
      <ReasonAction label="Lưu khai báo (revision mới)" confirm="Ghi một revision mới của khai báo; lịch sử cũ giữ nguyên trong nhật ký." run={async (reason, key) => { const r = await aiCenter.updateDeclaration(versionId, { source: draft, reason }, key); onSaved(`Đã lưu revision ${r.revision}`); return ""; }} />
      <span className="hidden">{datasetId}</span>
    </div>
  );
}

function VersionDetail({ id, datasetId, onChanged }: { id: string; datasetId: string; onChanged: () => void }) {
  const fn = useCallback(() => aiCenter.datasetVersion(id), [id]);
  const state = useCenterLoad(fn);
  const [saved, setSaved] = useState<string | null>(null);
  return (
    <CenterGate state={state}>
      {(d) => (
        <div className="space-y-3">
          {saved && <Notice kind="success">{saved}</Notice>}
          <dl>
            <KV k="Dataset">{d.dataset.name} · {d.dataset.kind} · {d.dataset.task}</KV>
            <KV k="Phiên bản"><StatusBadge status={d.version.status} /> v{d.version.version_no} · {d.record_count} bản ghi</KV>
            <KV k="Content sha256"><Mono>{d.version.content_sha256 ?? "— (chưa khóa)"}</Mono></KV>
            <KV k="Seed / tỉ lệ chia">{d.version.seed ?? "—"} · {d.version.split_ratios ? JSON.stringify(d.version.split_ratios) : "—"}</KV>
            <KV k="Khóa lúc">{fmtDate(d.version.locked_at)}</KV>
            <KV k="Nhãn (provenance)">{d.provenance.label_kinds.join(", ") || "—"} · {d.provenance.label_sources.join("; ") || "—"}</KV>
            <KV k="Nhóm nguồn / tổng hợp">{d.statistics.source_groups} nhóm · {d.statistics.synthetic_items} mục tổng hợp</KV>
          </dl>
          {d.declaration ? (
            <div className="rounded-lg border border-slate-200 p-3 text-xs" data-testid="declaration">
              <p className="mb-1 font-semibold">Khai báo (revision {d.declaration.revision})</p>
              <p>Nguồn: <Mono>{d.declaration.source.origin}</Mono> — {d.declaration.source.description}</p>
              <p>Schema: <Mono>{d.declaration.schema.record_schema}</Mono> · nhãn {d.declaration.schema.label_kind} · {Object.entries(d.declaration.schema.categories).map(([k, v]) => `${k} ${v}`).join(" / ")}</p>
              <p>Dữ liệu cá nhân: {d.declaration.source.contains_personal_data ? "có" : "không"} · dự kiến {d.declaration.source.expected_records ?? "—"} bản ghi</p>
            </div>
          ) : (
            <p className="text-xs text-slate-500">Version này được nạp trước khi có quy trình khai báo (không có khai báo).</p>
          )}
          <div className="overflow-x-auto">
            <div className="max-w-full overflow-x-auto"><table className="w-full text-left text-xs">
              <caption className="sr-only">Số mục theo split và loại nhãn</caption>
              <thead className="text-slate-500">
                <tr><th className="py-1 pr-4">Split</th><th className="pr-4">Loại nhãn</th><th>Số mục</th></tr>
              </thead>
              <tbody>
                {d.statistics.by_split_and_label_kind.map((r) => (
                  <tr key={`${r.split}-${r.label_kind}`} className="border-t border-slate-100"><td className="py-1 pr-4">{r.split}</td><td className="pr-4">{r.label_kind}</td><td>{r.items}</td></tr>
                ))}
              </tbody>
            </table></div>
            {d.record_count === 0 && <p className="mt-1 text-[11px] text-slate-500">Chưa có bản ghi: dữ liệu được nạp bằng pipeline có kiểm soát (validate → khóa); giao diện này không nhận bản ghi, audio hay transcript.</p>}
          </div>
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
            <div className="rounded-lg border border-slate-200 p-3 text-xs" data-testid="eligibility-training">
              <p className="mb-1 font-semibold">Điều kiện huấn luyện: {d.eligible_for_training ? <Badge variant="success">Đủ điều kiện</Badge> : <Badge variant="destructive">Chưa đủ</Badge>}</p>
              {d.training_ineligible_reasons.map((r) => <p key={r} className="text-slate-600">• {r}</p>)}
            </div>
            <div className="rounded-lg border border-slate-200 p-3 text-xs">
              <p className="mb-1 font-semibold">Điều kiện đánh giá (split val): {d.eligible_for_evaluation ? <Badge variant="success">Đủ điều kiện</Badge> : <Badge variant="destructive">Chưa đủ</Badge>}</p>
              {d.evaluation_ineligible_reasons.map((r) => <p key={r} className="text-slate-600">• {r}</p>)}
            </div>
          </div>
          {d.version.status === "draft" && d.declaration && <DraftActions key={d.declaration.revision} datasetId={datasetId} versionId={id} source={d.declaration.source} onSaved={(m) => { setSaved(m); onChanged(); state.reload(); }} />}
          {(d.version.status === "locked") && (
            <div className="rounded-lg border border-slate-200 p-3 text-xs">
              <p className="mb-1 font-semibold">Version mới từ dataset này</p>
              <NewVersion datasetId={datasetId} source={d.declaration?.source ?? EMPTY_SOURCE} onDone={onChanged} />
            </div>
          )}
          <div className="rounded-lg border border-slate-200 p-3 text-xs" data-testid="dataset-history">
            <p className="mb-1 font-semibold">Lịch sử thay đổi</p>
            {d.history.length === 0 ? <p className="text-slate-500">Chưa có thao tác nào qua AI Center.</p> : (
              <ul className="space-y-0.5">
                {d.history.map((h) => <li key={h.id}>{fmtDate(h.ts)} — <b>{h.action}</b> ({h.outcome}) · {h.actor}</li>)}
              </ul>
            )}
          </div>
          <Notice kind="info">Nội dung transcript/nhãn từng mục không hiển thị. Dataset không thể bị xóa hay ghi đè; version đã khóa là bất biến, thay đổi luôn là một version mới.</Notice>
        </div>
      )}
    </CenterGate>
  );
}

function NewVersion({ datasetId, source, onDone }: { datasetId: string; source: DatasetSource; onDone: () => void }) {
  const [s, setS] = useState<DatasetSource>({ ...source, description: source.description });
  return (
    <div className="space-y-2">
      <SourceFields source={s} onChange={setS} />
      <ReasonAction label="Tạo version nháp mới" confirm="Tạo version nháp tiếp theo của dataset này (version cũ không bị đổi)." run={async (reason, key) => `Đã tạo version ${(await aiCenter.createDatasetVersion(datasetId, { source: s, reason }, key)).version_no}`} onDone={onDone} />
    </div>
  );
}

export default function AiCenterDatasetsPage() {
  const state = useCenterLoad(aiCenter.datasets);
  const [selected, setSelected] = useState<{ id: string; dataset: string } | null>(null);
  return (
    <AiCenterFrame title="Dataset" subtitle="Tạo và khai báo dataset (metadata), xem phiên bản bất biến, thống kê, provenance và điều kiện sử dụng. Gold lifecycle đang chờ quyết định nên dữ liệu Gold không được khai báo hay dùng huấn luyện.">
      <div className="grid gap-4 lg:grid-cols-[1fr_1fr]">
        <div className="space-y-4">
          <Panel title="Dataset & phiên bản">
            <CenterGate state={state}>
              {(list) =>
                list.length === 0 ? (
                  <EmptyState title="Chưa có dataset" description="Tạo một dataset nháp bằng form bên dưới; dữ liệu được nạp bằng pipeline có kiểm soát." />
                ) : (
                  <ul className="space-y-3">
                    {list.map((d) => (
                      <li key={d.id}>
                        <p className="text-sm font-semibold text-slate-900">{d.name} <span className="text-xs font-normal text-slate-500">({d.kind})</span></p>
                        <ul className="mt-1 space-y-1">
                          {(d.versions ?? []).map((v) => (
                            <li key={v.id}>
                              <button
                                type="button"
                                onClick={() => setSelected({ id: v.id, dataset: d.id })}
                                aria-pressed={selected?.id === v.id}
                                className={`flex w-full items-center justify-between gap-2 rounded-md border px-2 py-1.5 text-left text-xs ${selected?.id === v.id ? "border-indigo-400 bg-indigo-50" : "border-slate-200 hover:bg-slate-50"}`}
                              >
                                <span>v{v.version_no} · <Mono>{short(v.id)}</Mono> · {v.item_count ?? 0} mục</span>
                                <StatusBadge status={v.status} />
                              </button>
                            </li>
                          ))}
                        </ul>
                      </li>
                    ))}
                  </ul>
                )
              }
            </CenterGate>
          </Panel>
          <CreateDataset onCreated={state.reload} />
        </div>
        <Panel title="Chi tiết phiên bản">{selected ? <VersionDetail key={selected.id} id={selected.id} datasetId={selected.dataset} onChanged={state.reload} /> : <p className="text-xs text-slate-500">Chọn một phiên bản để xem khai báo, manifest, thống kê, điều kiện và lịch sử.</p>}</Panel>
      </div>
    </AiCenterFrame>
  );
}
