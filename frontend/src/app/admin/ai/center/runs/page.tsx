"use client";

import { useCallback, useState } from "react";
import { AiCenterFrame, CenterGate, KV, Mono, Panel, useCenterLoad } from "@/components/ai-center/AiCenterFrame";
import { Notice, fmtDate } from "@/components/training-data/common";
import { Badge } from "@/components/ui/badge";
import { aiCenter } from "@/services/ai-center.service";
import type { SpeakingRunRow } from "@/types/ai-center";

const OUTCOME_VARIANT = { valid: "success", malformed: "warning", failed: "destructive", interrupted: "destructive" } as const;
const loadReliability = () => aiCenter.speakingReliability(7); // module-level: a stable identity, so the loader does not refetch on every render
const pct = (v: number | null) => (v === null ? "chưa đủ dữ liệu" : `${(v * 100).toFixed(1)}%`);

function RunRow({ r }: { r: SpeakingRunRow }) {
  return (
    <tr className="border-t border-slate-100 align-top">
      <td className="py-2 pr-3"><Mono>{r.ref}</Mono></td>
      <td className="pr-3">{r.run_kind}</td>
      <td className="pr-3">{r.status === "completed" ? <Badge variant="success">completed</Badge> : r.status === "failed" ? <Badge variant="destructive">failed</Badge> : <Badge variant="warning">{r.status}</Badge>}</td>
      <td className="pr-3">{r.actual_model_ref ?? "—"} {r.model_digest ? <Mono>{r.model_digest}</Mono> : null}</td>
      <td className="pr-3">{r.latency_ms === null ? "—" : `${(r.latency_ms / 1000).toFixed(1)} s`}</td>
      <td className="pr-3">{r.quota_charged ? (r.quota_refunded ? "đã hoàn" : "đã tính") : "—"}</td>
      <td className="pr-3">
        {r.attempts.length === 0 ? (
          <span className="text-slate-400">không có bản ghi lần chạy</span>
        ) : (
          <ul className="space-y-0.5">
            {r.attempts.map((a) => (
              <li key={a.attempt_no}>
                #{a.attempt_no} {a.kind === "initial" ? "lần đầu" : `thử lại (${a.retry_reason})`}: <Badge variant={OUTCOME_VARIANT[a.outcome]}>{a.outcome}</Badge>
                {a.failure_reason ? <span className="ml-1 text-slate-500">{a.failure_reason}</span> : null}
              </li>
            ))}
          </ul>
        )}
      </td>
      <td className="pr-3 text-slate-500">{fmtDate(r.created_at)}</td>
      <td className="text-slate-500">{r.error ?? ""}</td>
    </tr>
  );
}

export default function AiCenterSpeakingRunsPage() {
  const [status, setStatus] = useState("");
  const [retried, setRetried] = useState("");
  const [offset, setOffset] = useState(0);
  const loadRuns = useCallback(
    () => aiCenter.speakingRuns({ status: status || undefined, retried: retried === "" ? undefined : retried === "yes", offset }),
    [status, retried, offset],
  );
  const runs = useCenterLoad(loadRuns);
  const rel = useCenterLoad(loadReliability);
  return (
    <AiCenterFrame title="Speaking evaluation runs" subtitle="Lịch sử chạy chấm điểm Speaking và nhật ký thử lại. Chỉ đọc; không hiển thị bản ghi âm, transcript, điểm hay danh tính học viên.">
      <CenterGate state={rel}>
        {(s) => (
          <Panel title={`Độ tin cậy ${s.window_days} ngày qua`}>
            <div className="grid gap-x-8 sm:grid-cols-2">
              <dl>
                <KV k="Tổng run">{s.runs}</KV>
                <KV k="Có bản ghi lần chạy">{s.with_audit}</KV>
                <KV k="Run chưa có bản ghi (trước khi có nhật ký)">{s.runs_without_attempt_rows}</KV>
                <KV k="Hoàn thành / thất bại">{s.completed_runs} / {s.failed_runs}</KV>
                <KV k="Đã hoàn lượt (quota)">{s.refunded_runs}</KV>
              </dl>
              <dl>
                <KV k="Lần đầu sai định dạng">{pct(s.first_attempt_malformed_rate)}{s.first_attempt_malformed_ci95 ? ` (95%: ${(s.first_attempt_malformed_ci95.low * 100).toFixed(1)}–${(s.first_attempt_malformed_ci95.high * 100).toFixed(1)}%)` : ""}</KV>
                <KV k="Đã thử lại">{s.retried}</KV>
                <KV k="Thử lại thành công / thất bại">{s.retry_recovered} / {s.retry_failed}</KV>
                <KV k="Tỉ lệ thất bại cuối">{pct(s.final_failure_rate)}</KV>
              </dl>
            </div>
            <p className="mt-2 text-xs text-slate-500">{s.note}</p>
          </Panel>
        )}
      </CenterGate>
      <div className="flex flex-wrap gap-3 text-xs">
        <label className="flex items-center gap-1">Trạng thái
          <select className="rounded border border-slate-300 px-2 py-1" value={status} onChange={(e) => { setStatus(e.target.value); setOffset(0); }}>
            <option value="">tất cả</option><option value="completed">completed</option><option value="failed">failed</option><option value="in_progress">in_progress</option>
          </select>
        </label>
        <label className="flex items-center gap-1">Thử lại
          <select className="rounded border border-slate-300 px-2 py-1" value={retried} onChange={(e) => { setRetried(e.target.value); setOffset(0); }}>
            <option value="">tất cả</option><option value="yes">có thử lại</option><option value="no">không thử lại</option>
          </select>
        </label>
      </div>
      <CenterGate state={runs}>
        {(p) => (
          <Panel title={`Các lần chạy (${p.total})`}>
            {p.items.length === 0 ? (
              <p className="text-xs text-slate-500">Không có run nào khớp bộ lọc.</p>
            ) : (
              <div className="max-w-full overflow-x-auto">
                <table className="w-full text-left text-xs">
                  <caption className="sr-only">Speaking evaluation runs</caption>
                  <thead className="text-slate-500"><tr><th className="py-1 pr-3">Run</th><th className="pr-3">Loại</th><th className="pr-3">Trạng thái</th><th className="pr-3">Model</th><th className="pr-3">Độ trễ</th><th className="pr-3">Quota</th><th className="pr-3">Lần chạy model</th><th className="pr-3">Tạo lúc</th><th>Lỗi</th></tr></thead>
                  <tbody>{p.items.map((r) => <RunRow key={r.ref + r.created_at} r={r} />)}</tbody>
                </table>
              </div>
            )}
            <div className="mt-3 flex items-center gap-3 text-xs">
              <button disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - p.limit))} className="rounded border border-slate-300 px-3 py-1 disabled:opacity-40">Trang trước</button>
              <span>{p.total === 0 ? 0 : offset + 1}–{Math.min(offset + p.limit, p.total)} / {p.total}</span>
              <button disabled={offset + p.limit >= p.total} onClick={() => setOffset(offset + p.limit)} className="rounded border border-slate-300 px-3 py-1 disabled:opacity-40">Trang sau</button>
            </div>
          </Panel>
        )}
      </CenterGate>
      <Notice kind="info">Mỗi run chỉ hiển thị mã tham chiếu ngắn. Retry tối đa một lần, cùng model và cùng digest; quota không bị tính hai lần.</Notice>
    </AiCenterFrame>
  );
}
