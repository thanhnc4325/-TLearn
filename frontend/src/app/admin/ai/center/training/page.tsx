"use client";

import { useCallback, useState, type FormEvent } from "react";
import Link from "next/link";
import { EmptyState } from "@/components/dashboard/states";
import { AiCenterFrame, CenterGate, Mono, Panel, RunBadge, short, useCenterLoad } from "@/components/ai-center/AiCenterFrame";
import { Notice, errMsg, fmtDate } from "@/components/training-data/common";
import { aiCenter, newIdempotencyKey } from "@/services/ai-center.service";

function CreateJob({ onCreated }: { onCreated: () => void }) {
  const datasets = useCenterLoad(aiCenter.datasets);
  const [versionId, setVersionId] = useState("");
  const [configText, setConfigText] = useState('{"micro_batch_size": 1, "grad_accum_steps": 16, "prompt_profile": "compact_v2"}');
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
      let config: Record<string, unknown> | undefined;
      try {
        config = configText.trim() ? (JSON.parse(configText) as Record<string, unknown>) : undefined;
      } catch {
        throw new Error("Cấu hình phải là JSON hợp lệ.");
      }
      const r = await aiCenter.createJob({ dataset_version_id: versionId, config, reason: reason.trim() }, key);
      setMsg({ kind: "success", text: `Đã xếp hàng job ${r.job_id.slice(0, 8)} (config ${r.config_sha256.slice(0, 12)}…). Runner GPU sẽ nhận job này với guard nhiệt độ/VRAM riêng.` });
      setKey(newIdempotencyKey());
      onCreated();
    } catch (err) {
      setMsg({ kind: "error", text: errMsg(err) });
    } finally {
      setBusy(false);
    }
  }

  const versions = (datasets.data ?? []).flatMap((d) => (d.versions ?? []).filter((v) => v.status === "locked").map((v) => ({ id: v.id, label: `${d.name} v${v.version_no} (${v.item_count ?? "?"} mục)` })));
  return (
    <Panel title="Tạo training job (xếp hàng)">
      <form onSubmit={submit} className="space-y-3" aria-label="Tạo training job">
        <label className="block text-xs font-medium text-slate-700">
          Dataset version (chỉ phiên bản đã khóa)
          <select value={versionId} onChange={(e) => setVersionId(e.target.value)} required className="mt-1 w-full rounded-md border border-slate-300 px-2 py-1.5 text-xs">
            <option value="">— chọn —</option>
            {versions.map((v) => <option key={v.id} value={v.id}>{v.label}</option>)}
          </select>
        </label>
        <label className="block text-xs font-medium text-slate-700">
          Cấu hình (JSON, khóa lạ bị từ chối)
          <textarea value={configText} onChange={(e) => setConfigText(e.target.value)} rows={3} className="mt-1 w-full rounded-md border border-slate-300 px-2 py-1 font-mono text-[11px]" />
        </label>
        <label className="block text-xs font-medium text-slate-700">
          Lý do (bắt buộc)
          <input value={reason} onChange={(e) => setReason(e.target.value)} required minLength={5} maxLength={500} className="mt-1 w-full rounded-md border border-slate-300 px-2 py-1 text-xs" />
        </label>
        <button type="submit" disabled={busy || !versionId || reason.trim().length < 5} className="rounded-md bg-indigo-600 px-3 py-1.5 text-xs font-medium text-white disabled:opacity-40">
          {busy ? "Đang gửi..." : "Xếp hàng job"}
        </button>
        <p className="text-[11px] text-slate-500">Hệ thống từ chối dataset chưa khóa, có nhãn không phải silver, thiếu split, cấu hình không hợp lệ, hoặc khi đã có job khác đang chờ/chạy. Không có thao tác xóa job hay checkpoint.</p>
        {msg && <Notice kind={msg.kind}>{msg.text}</Notice>}
      </form>
    </Panel>
  );
}

export default function AiCenterTrainingPage() {
  const fn = useCallback(() => aiCenter.jobs(), []);
  const state = useCenterLoad(fn);
  return (
    <AiCenterFrame title="Training jobs" subtitle="Hàng đợi và lịch sử huấn luyện. Việc thực thi nằm ở runner trên máy GPU; guard nhiệt độ (78/83 °C) và VRAM không thể đổi từ giao diện này.">
      <div className="grid gap-4 lg:grid-cols-[2fr_1fr]">
        <Panel title="Danh sách job">
          <CenterGate state={state}>
            {(d) =>
              d.items.length === 0 ? (
                <EmptyState title="Chưa có training job" />
              ) : (
                <div className="overflow-x-auto">
                  <div className="max-w-full overflow-x-auto"><table className="w-full text-left text-xs">
                    <caption className="sr-only">Training jobs</caption>
                    <thead className="text-slate-500"><tr><th className="py-1 pr-3">Job</th><th className="pr-3">Trạng thái</th><th className="pr-3">Tạo lúc</th><th className="pr-3">Dataset</th><th>Resume</th></tr></thead>
                    <tbody>
                      {d.items.map((j) => (
                        <tr key={j.id} className="border-t border-slate-100">
                          <td className="py-1.5 pr-3"><Link href={`/admin/ai/center/training/${j.id}`} className="font-mono text-indigo-700 hover:underline">{short(j.id)}</Link></td>
                          <td className="pr-3"><RunBadge status={j.status} />{j.cancel_requested && j.status === "running" ? " · đang dừng" : ""}</td>
                          <td className="pr-3">{fmtDate(j.created_at)}</td>
                          <td className="pr-3"><Mono>{short(j.dataset_version_id)}</Mono></td>
                          <td>{j.parent_job_id ? `từ ${short(j.parent_job_id)} @${j.resume_from_step}` : "—"}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table></div>
                  <p className="mt-2 text-[11px] text-slate-400">{d.total} job.</p>
                </div>
              )
            }
          </CenterGate>
        </Panel>
        <CreateJob onCreated={state.reload} />
      </div>
    </AiCenterFrame>
  );
}
