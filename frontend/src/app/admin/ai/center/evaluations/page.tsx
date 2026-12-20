"use client";

import { useCallback, useState, type FormEvent } from "react";
import { EmptyState } from "@/components/dashboard/states";
import { AiCenterFrame, CenterGate, KV, Mono, Panel, ReasonAction, RunBadge, short, useCenterLoad } from "@/components/ai-center/AiCenterFrame";
import { Notice, errMsg, fmtDate } from "@/components/training-data/common";
import { aiCenter, newIdempotencyKey } from "@/services/ai-center.service";

function RunDetail({ id }: { id: string }) {
  const fn = useCallback(() => aiCenter.evaluation(id), [id]);
  const state = useCenterLoad(fn);
  return (
    <CenterGate state={state}>
      {(d) => {
        const m = (d.run.metrics ?? {}) as Record<string, unknown>;
        const overall = ((m.overall ?? m) as Record<string, unknown>) || {};
        return (
          <div className="space-y-2">
            <dl>
              <KV k="Run"><Mono>{d.run.id}</Mono></KV>
              <KV k="Đối tượng">{d.run.subject_ref} · <Mono>{short(d.run.subject_digest, 16)}</Mono></KV>
              <KV k="Verdict"><RunBadge status={d.run.verdict ?? d.run.status} /> {d.immutable ? "· bất biến" : ""}</KV>
              <KV k="Dataset / split">{short(d.run.dataset_version_id)} · {d.run.split} · {d.run.item_count ?? "—"} mục</KV>
              <KV k="Digest đã xác minh">{d.run.artifact_digest_verified ? "có" : "không"}</KV>
              <KV k="Thời gian">{d.run.duration_seconds ? `${Math.round(d.run.duration_seconds)} s` : "—"} · kết thúc {fmtDate(d.run.finished_at)}</KV>
            </dl>
            <Notice kind="info">{d.limits}</Notice>
            <details className="text-xs">
              <summary className="cursor-pointer font-medium text-slate-700">Metrics (JSON lưu trong run)</summary>
              <pre className="mt-1 max-h-64 overflow-auto rounded-md bg-slate-50 p-2 text-[11px]">{JSON.stringify(overall, null, 1)}</pre>
            </details>
          </div>
        );
      }}
    </CenterGate>
  );
}

function CreateRequest({ onCreated }: { onCreated: () => void }) {
  const models = useCenterLoad(aiCenter.models);
  const datasets = useCenterLoad(aiCenter.datasets);
  const [cand, setCand] = useState("");
  const [base, setBase] = useState("");
  const [ds, setDs] = useState("");
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ kind: "success" | "error"; text: string } | null>(null);
  const [key, setKey] = useState(() => newIdempotencyKey());
  const versions = (models.data ?? []).flatMap((m) => m.versions.map((v) => ({ ...v, name: `${m.display_name} / ${v.label}` })));
  const versionsOfDataset = (datasets.data ?? []).flatMap((d) => (d.versions ?? []).filter((v) => v.status === "locked").map((v) => ({ id: v.id, label: `${d.name} v${v.version_no}` })));

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (busy) return;
    setBusy(true);
    setMsg(null);
    try {
      const r = await aiCenter.requestEvaluation({ candidate_version_id: cand, baseline_version_id: base, dataset_version_id: ds, split: "val", reason: reason.trim() }, key);
      setMsg({ kind: "success", text: `Đã xếp hàng yêu cầu ${r.request_id.slice(0, 8)}. ${r.note}` });
      setKey(newIdempotencyKey());
      onCreated();
    } catch (err) {
      setMsg({ kind: "error", text: errMsg(err) });
    } finally {
      setBusy(false);
    }
  }

  return (
    <Panel title="Tạo yêu cầu đánh giá">
      <form onSubmit={submit} className="space-y-3" aria-label="Tạo yêu cầu đánh giá">
        <label className="block text-xs font-medium text-slate-700">Candidate
          <select value={cand} onChange={(e) => setCand(e.target.value)} required className="mt-1 w-full rounded-md border border-slate-300 px-2 py-1.5 text-xs">
            <option value="">— chọn —</option>
            {versions.filter((v) => !v.is_baseline).map((v) => <option key={v.id} value={v.id}>{v.name} [{v.lifecycle_label}]</option>)}
          </select>
        </label>
        <label className="block text-xs font-medium text-slate-700">Baseline
          <select value={base} onChange={(e) => setBase(e.target.value)} required className="mt-1 w-full rounded-md border border-slate-300 px-2 py-1.5 text-xs">
            <option value="">— chọn —</option>
            {versions.filter((v) => v.is_baseline).map((v) => <option key={v.id} value={v.id}>{v.name} [{v.lifecycle_label}]</option>)}
          </select>
        </label>
        <label className="block text-xs font-medium text-slate-700">Dataset (split val)
          <select value={ds} onChange={(e) => setDs(e.target.value)} required className="mt-1 w-full rounded-md border border-slate-300 px-2 py-1.5 text-xs">
            <option value="">— chọn —</option>
            {versionsOfDataset.map((v) => <option key={v.id} value={v.id}>{v.label}</option>)}
          </select>
        </label>
        <label className="block text-xs font-medium text-slate-700">Lý do (bắt buộc)
          <input value={reason} onChange={(e) => setReason(e.target.value)} required minLength={5} maxLength={500} className="mt-1 w-full rounded-md border border-slate-300 px-2 py-1 text-xs" />
        </label>
        <button type="submit" disabled={busy || !cand || !base || !ds || reason.trim().length < 5} className="rounded-md bg-indigo-600 px-3 py-1.5 text-xs font-medium text-white disabled:opacity-40">{busy ? "Đang gửi..." : "Xếp hàng đánh giá"}</button>
        <p className="text-[11px] text-slate-500">Cùng prompt, schema, validator và cấu hình cho cả hai model. Kết quả được ghi thành run bất biến; không có nút “PASS”, và chạy lại luôn tạo yêu cầu mới.</p>
        {msg && <Notice kind={msg.kind}>{msg.text}</Notice>}
      </form>
    </Panel>
  );
}

export default function AiCenterEvaluationsPage() {
  const state = useCenterLoad(aiCenter.evaluations);
  const [selected, setSelected] = useState<string | null>(null);
  return (
    <AiCenterFrame title="Evaluation" subtitle="Yêu cầu đánh giá và các run đã ghi. Run đã hoàn thành là bất biến; một lần đánh giá lại là run mới.">
      <div className="grid gap-4 lg:grid-cols-[2fr_1fr]">
        <div className="space-y-4">
          <CenterGate state={state}>
            {(d) => (
              <>
                <Panel title="Yêu cầu đánh giá">
                  {d.requests.length === 0 ? (
                    <EmptyState title="Chưa có yêu cầu" />
                  ) : (
                    <ul className="divide-y divide-slate-100 text-xs">
                      {d.requests.map((r) => (
                        <li key={r.id} className="flex flex-wrap items-start justify-between gap-2 py-2" data-testid="eval-request">
                          <span>
                            <Mono>{short(r.id)}</Mono> · cand <Mono>{short(r.candidate_version_id)}</Mono> vs base <Mono>{short(r.baseline_version_id)}</Mono> · {r.split} · {fmtDate(r.created_at)}
                            <br />
                            Trạng thái <b data-testid="eval-lifecycle">{r.lifecycle}</b> · pha {r.phase} · lần {r.attempt}/{r.max_attempts}
                            {r.next_attempt_at && r.status === "queued" ? ` · chờ thử lại sau ${fmtDate(r.next_attempt_at)}` : ""}
                            {r.lease_owner ? ` · runner ${r.lease_owner}` : ""}
                            {r.last_error ? <> · lỗi gần nhất <Mono>{r.last_error}</Mono></> : null}
                            {r.failure_reason ? <> · lý do: <Mono>{r.failure_reason}</Mono></> : null}
                            {r.result_summary?.verdict ? <> · kết quả <b>{r.result_summary.verdict}</b> (không bao giờ tự PASS với nhãn silver)</> : null}
                            {r.actual_candidate_digest ? <> · digest thực tế <Mono>{short(r.actual_candidate_digest, 12)}</Mono></> : null}
                          </span>
                          <span className="flex items-center gap-2">
                            <RunBadge status={r.status} />
                            {(r.status === "queued" || r.status === "running") && (
                              <ReasonAction label="Hủy" variant="danger" confirm="Hủy yêu cầu đánh giá này (không xóa gì; yêu cầu đang chạy sẽ dừng an toàn)." run={async (reason, key) => `Kết quả: ${(await aiCenter.cancelEvaluation(r.id, reason, key)).result}`} onDone={state.reload} />
                            )}
                          </span>
                        </li>
                      ))}
                    </ul>
                  )}
                </Panel>
                <Panel title={`Evaluation runs (${d.total_runs})`}>
                  {d.runs.length === 0 ? (
                    <EmptyState title="Chưa có evaluation run" description="Run do runner đánh giá ghi lại; nếu chưa có, chưa model nào có bằng chứng đánh giá trong hệ thống." />
                  ) : (
                    <div className="overflow-x-auto">
                      <div className="max-w-full overflow-x-auto"><table className="w-full text-left text-xs">
                        <caption className="sr-only">Evaluation runs</caption>
                        <thead className="text-slate-500"><tr><th className="py-1 pr-3">Run</th><th className="pr-3">Vai trò</th><th className="pr-3">Nhãn</th><th className="pr-3">Trạng thái</th><th>Verdict</th></tr></thead>
                        <tbody>
                          {d.runs.map((r) => (
                            <tr key={r.id} className="border-t border-slate-100">
                              <td className="py-1.5 pr-3"><button type="button" onClick={() => setSelected(r.id)} className="font-mono text-indigo-700 hover:underline">{short(r.id)}</button></td>
                              <td className="pr-3">{r.is_baseline ? "baseline" : "candidate"}</td><td className="pr-3">{r.label_kind}</td><td className="pr-3"><RunBadge status={r.status} /></td><td>{r.verdict ? <RunBadge status={r.verdict} /> : "—"}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table></div>
                    </div>
                  )}
                </Panel>
              </>
            )}
          </CenterGate>
          <Panel title="Chi tiết run">{selected ? <RunDetail id={selected} /> : <p className="text-xs text-slate-500">Chọn một run để xem metrics và giới hạn của nhãn.</p>}</Panel>
        </div>
        <CreateRequest onCreated={state.reload} />
      </div>
    </AiCenterFrame>
  );
}
