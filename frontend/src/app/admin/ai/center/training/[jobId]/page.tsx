"use client";

import { use, useCallback, useState } from "react";
import Link from "next/link";
import { ArrowLeft } from "lucide-react";
import { AiCenterFrame, CenterGate, KV, Mono, Panel, ReasonAction, RunBadge, short, useCenterLoad } from "@/components/ai-center/AiCenterFrame";
import { Notice, fmtDate } from "@/components/training-data/common";
import { aiCenter } from "@/services/ai-center.service";
import type { JobEvent } from "@/types/ai-center";

function Events({ jobId }: { jobId: string }) {
  const [kind, setKind] = useState<"" | "log" | "metric" | "gpu">("");
  const fn = useCallback(() => aiCenter.jobEvents(jobId, kind || undefined), [jobId, kind]);
  const state = useCenterLoad(fn);
  return (
    <Panel title="Events (chỉ đọc, append-only)">
      <div className="mb-2 flex gap-1" role="group" aria-label="Lọc loại event">
        {(["", "log", "metric", "gpu"] as const).map((k) => (
          <button key={k || "all"} type="button" onClick={() => setKind(k)} aria-pressed={kind === k} className={`rounded-md border px-2 py-1 text-[11px] ${kind === k ? "border-indigo-400 bg-indigo-50 text-indigo-700" : "border-slate-200 text-slate-600"}`}>
            {k || "tất cả"}
          </button>
        ))}
      </div>
      <CenterGate state={state}>
        {(d) =>
          d.items.length === 0 ? (
            <p className="text-xs text-slate-500">Chưa có event.</p>
          ) : (
            <div className="max-h-80 overflow-auto">
              <div className="max-w-full overflow-x-auto"><table className="w-full text-left text-[11px]">
                <caption className="sr-only">Training events</caption>
                <thead className="sticky top-0 bg-white text-slate-500"><tr><th className="pr-2">#</th><th className="pr-2">Loại</th><th className="pr-2">Step</th><th className="pr-2">Loss</th><th className="pr-2">°C</th><th>Nội dung</th></tr></thead>
                <tbody>
                  {d.items.map((e: JobEvent) => (
                    <tr key={e.id} className="border-t border-slate-100 align-top">
                      <td className="pr-2">{e.id}</td><td className="pr-2">{e.kind}</td><td className="pr-2">{e.step ?? ""}</td><td className="pr-2">{e.loss?.toFixed(4) ?? ""}</td><td className="pr-2">{e.gpu_temp_c ?? ""}</td><td className="break-words">{e.message}</td>
                    </tr>
                  ))}
                </tbody>
              </table></div>
            </div>
          )
        }
      </CenterGate>
    </Panel>
  );
}

export default function AiCenterJobPage({ params }: { params: Promise<{ jobId: string }> }) {
  const { jobId } = use(params);
  const fn = useCallback(() => aiCenter.job(jobId), [jobId]);
  const state = useCenterLoad(fn);
  return (
    <AiCenterFrame title={`Training job ${short(jobId)}`} subtitle="Trạng thái do backend xác nhận; giao diện không giả định job đã hoàn thành.">
      <Link href="/admin/ai/center/training" className="inline-flex items-center gap-1 text-xs font-medium text-slate-500 hover:text-slate-800"><ArrowLeft className="h-3.5 w-3.5" />Danh sách job</Link>
      <CenterGate state={state}>
        {(d) => {
          const j = d.job;
          const active = j.status === "queued" || j.status === "running";
          const total = d.progress.total_steps_estimate;
          const step = d.progress.last_train_step;
          return (
            <>
              <div className="grid gap-4 lg:grid-cols-2">
                <Panel title="Thông tin">
                  <dl>
                    <KV k="Trạng thái"><RunBadge status={j.status} />{j.cancel_requested && active ? " · đã yêu cầu dừng (graceful)" : ""}</KV>
                    <KV k="Tạo / bắt đầu / kết thúc">{fmtDate(j.created_at)} · {fmtDate(j.started_at)} · {fmtDate(j.finished_at)}</KV>
                    <KV k="Base model">{j.base_model_ref} <Mono>@{j.base_model_revision.slice(0, 8)}</Mono></KV>
                    <KV k="Dataset"><Mono>{short(j.dataset_version_id)}</Mono> sha <Mono>{short(j.dataset_sha256, 12)}</Mono></KV>
                    <KV k="Config sha256"><Mono>{short(j.config_sha256, 16)}</Mono> · seed {j.seed}</KV>
                    {j.failure_reason && <KV k="Lý do lỗi">{j.failure_reason}</KV>}
                    {j.parent_job_id && <KV k="Resume từ"><Link className="text-indigo-700 hover:underline" href={`/admin/ai/center/training/${j.parent_job_id}`}>{short(j.parent_job_id)}</Link> @ step {j.resume_from_step}</KV>}
                  </dl>
                </Panel>
                <Panel title="Tiến độ & GPU">
                  <dl>
                    <KV k="Step huấn luyện cuối">{step ?? "—"}{total ? ` / ~${total} (ước tính từ dataset)` : ""}</KV>
                    <KV k="Loss train / val cuối">{d.progress.last_train_loss?.toFixed(4) ?? "—"} / {d.progress.last_val_loss?.toFixed(4) ?? "—"}</KV>
                    <KV k="Event cuối">{fmtDate(d.progress.last_event_at)}</KV>
                    <KV k="Checkpoint ghi nhận">{d.checkpoints.length ? d.checkpoints.map((s) => `step ${s}`).join(", ") : "chưa có"}</KV>
                    <KV k="GPU gần nhất">{d.gpu ? `${d.gpu.gpu_temp_c ?? "—"} °C · ${d.gpu.gpu_mem_mb ?? "—"} MiB · ${fmtDate(d.gpu.ts)}` : "chưa có dữ liệu"}</KV>
                    {d.artifact && <KV k="Artifact"><Mono>sha256 {d.artifact.sha256}</Mono> — {d.artifact.note}</KV>}
                  </dl>
                </Panel>
              </div>

              <Panel title="Thao tác (đều ghi nhật ký, idempotent)">
                <div className="grid gap-4 md:grid-cols-2">
                  <div>
                    <p className="mb-1 text-xs font-semibold text-slate-700">Yêu cầu dừng</p>
                    <ReasonAction
                      label={j.status === "queued" ? "Hủy job đang chờ" : "Yêu cầu dừng graceful"}
                      confirm={j.status === "queued" ? "Job chưa chạy sẽ chuyển sang cancelled. Không có gì bị xóa." : "Trainer sẽ lưu checkpoint rồi dừng. Giao diện không đánh dấu job kết thúc; chỉ backend xác nhận."}
                      variant="danger"
                      disabled={!active}
                      disabledReason="Job đã kết thúc: không thể hủy."
                      run={async (reason, key) => `Kết quả: ${(await aiCenter.cancelJob(jobId, reason, key)).result}`}
                      onDone={state.reload}
                    />
                  </div>
                  <div>
                    <p className="mb-1 text-xs font-semibold text-slate-700">Yêu cầu resume từ checkpoint</p>
                    <ReasonAction
                      label="Yêu cầu resume"
                      confirm="Xếp hàng một yêu cầu resume từ checkpoint đã được trainer ghi nhận. Resume runner trên máy GPU sẽ kiểm tra checkpoint bằng chính mã của trainer rồi tạo job con ở trạng thái QUEUED; runner không huấn luyện."
                      disabled={!(j.status === "failed" || j.status === "cancelled") || d.checkpoints.length === 0}
                      disabledReason={j.status === "failed" || j.status === "cancelled" ? "Job chưa có checkpoint nào được ghi nhận." : "Chỉ job failed/cancelled mới resume được."}
                      run={async (reason, key) => {
                        const r = await aiCenter.resumeJob(jobId, { reason }, key);
                        return `Đã xếp hàng yêu cầu resume từ step ${r.resume_from_step} (${r.state}).`;
                      }}
                      onDone={state.reload}
                    />
                  </div>
                </div>
                {d.resume_requests.length > 0 && (
                  <ul className="mt-3 space-y-2 text-xs" aria-label="Yêu cầu resume">
                    {d.resume_requests.map((r) => (
                      <li key={r.id} className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-slate-200 p-2">
                        <span>
                          Resume @ step {r.resume_from_step} ({fmtDate(r.created_at)}): <b data-testid="resume-lifecycle">{r.lifecycle}</b> · lần {r.attempt}/{r.max_attempts}
                          {r.fulfilled_by_job ? (
                            <> · job con <Link className="text-indigo-700 hover:underline" href={`/admin/ai/center/training/${r.fulfilled_by_job}`}>{short(r.fulfilled_by_job)}</Link> (checkpoint <Mono>{short(r.checkpoint_sha256, 12)}</Mono>)</>
                          ) : null}
                          {r.last_error ? <> · lỗi gần nhất: <Mono>{r.last_error}</Mono></> : null}
                        </span>
                        {(r.status === "queued" || r.status === "running") && (
                          <ReasonAction label="Hủy yêu cầu" variant="danger" confirm="Hủy yêu cầu resume này (không xóa gì)." run={async (reason, key) => `Kết quả: ${(await aiCenter.cancelResume(r.id, reason, key)).result}`} onDone={state.reload} />
                        )}
                      </li>
                    ))}
                  </ul>
                )}
                <p className="mt-3 text-[11px] text-slate-500">{d.runner_note} Không có thao tác xóa job, checkpoint hay artifact.</p>
              </Panel>

              <Panel title="Lineage">
                {d.lineage.ancestors.length === 0 && d.lineage.children.length === 0 ? (
                  <p className="text-xs text-slate-500">Job gốc, chưa có job con.</p>
                ) : (
                  <ul className="space-y-1 text-xs">
                    {d.lineage.ancestors.map((a) => <li key={a.id}>↑ cha: <Link className="text-indigo-700 hover:underline" href={`/admin/ai/center/training/${a.id}`}>{short(a.id)}</Link> <RunBadge status={a.status} /></li>)}
                    {d.lineage.children.map((c) => <li key={c.id}>↓ con: <Link className="text-indigo-700 hover:underline" href={`/admin/ai/center/training/${c.id}`}>{short(c.id)}</Link> <RunBadge status={c.status} /> @ step {c.resume_from_step}</li>)}
                  </ul>
                )}
              </Panel>
              <Events jobId={jobId} />
              <Notice kind="info">Cấu hình đầy đủ nằm trong API (config_sha256 là định danh); không thể sửa sau khi tạo job.</Notice>
            </>
          );
        }}
      </CenterGate>
    </AiCenterFrame>
  );
}
