"use client";

import { use, useCallback } from "react";
import Link from "next/link";
import { ArrowLeft, CheckCircle2, XCircle } from "lucide-react";
import { AiCenterFrame, CenterGate, KV, LifecycleBadge, Mono, Panel, ReasonAction, RunBadge, short, useCenterLoad } from "@/components/ai-center/AiCenterFrame";
import { Notice, fmtDate } from "@/components/training-data/common";
import { aiCenter } from "@/services/ai-center.service";

function LineagePanel({ id }: { id: string }) {
  const fn = useCallback(() => aiCenter.lineage(id), [id]);
  const state = useCenterLoad(fn);
  return (
    <Panel title="Truy vết: serving → phiên bản → training job → dataset">
      <CenterGate state={state}>
        {(l) => (
          <div className="space-y-2 text-xs" data-testid="lineage">
            <p>Serving: {l.bindings.length === 0 ? "không có binding (không phục vụ qua registry)" : l.bindings.map((b) => `${b.task}${b.active ? " (active)" : " (inactive)"}`).join(", ")}</p>
            <p>Phiên bản: <Mono>{short(l.version.id)}</Mono> · fingerprint <Mono>{short(l.version.fingerprint, 16)}</Mono> · artifact <Mono>{l.version.artifact_sha256 ? short(l.version.artifact_sha256, 16) : l.version.artifact_digest ? short(l.version.artifact_digest, 16) : "—"}</Mono></p>
            <p>Training job: {l.training_job ? <><Link className="text-indigo-700 hover:underline" href={`/admin/ai/center/training/${l.training_job.id}`}>{short(l.training_job.id)}</Link> ({l.training_job.status}) · config <Mono>{short(l.training_job.config_sha256, 12)}</Mono></> : l.version.origin === "external_pull" ? "không (model kéo từ bên ngoài)" : "CHƯA LIÊN KẾT"}</p>
            <p>Dataset: {l.dataset ? <>{l.dataset.name} v{l.dataset.version_no} ({l.dataset.status}) · sha <Mono>{short(l.dataset.content_sha256, 12)}</Mono></> : "—"}</p>
            <p>Evaluation: {l.evaluation_runs.length === 0 ? "chưa có" : l.evaluation_runs.map((r) => `${short(r.id)} ${r.verdict ?? r.status} (${r.label_kind})`).join("; ")}</p>
            <ul className="space-y-0.5" aria-label="Kiểm tra nhất quán">
              {l.consistency.map((c) => (
                <li key={c.id} className="flex items-start gap-2">
                  {c.ok ? <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 text-emerald-600" aria-label="đạt" /> : <XCircle className="mt-0.5 h-3.5 w-3.5 text-red-500" aria-label="chưa đạt" />}
                  <span><span className="font-medium">{c.id}</span> — {c.detail}</span>
                </li>
              ))}
            </ul>
            <p className="font-semibold">{l.consistent ? "Chuỗi truy vết nhất quán." : "Chuỗi truy vết CÓ điểm không nhất quán."}</p>
          </div>
        )}
      </CenterGate>
    </Panel>
  );
}

export default function AiCenterModelPage({ params }: { params: Promise<{ versionId: string }> }) {
  const { versionId } = use(params);
  const fn = useCallback(() => aiCenter.approvalPackage(versionId), [versionId]);
  const state = useCenterLoad(fn);
  return (
    <AiCenterFrame title={`Model version ${short(versionId)}`} subtitle="Gói bằng chứng duyệt: định danh, digest, evaluation, so sánh và lịch sử. Approval gắn với đúng fingerprint/digest bạn đang xem.">
      <Link href="/admin/ai/center/models" className="inline-flex items-center gap-1 text-xs font-medium text-slate-500 hover:text-slate-800"><ArrowLeft className="h-3.5 w-3.5" />Registry</Link>
      <CenterGate state={state}>
        {(p) => {
          const v = p.version;
          const passRun = p.evaluation_runs.find((r) => r.status === "completed" && r.verdict === "pass");
          return (
            <>
              <div className="grid gap-4 lg:grid-cols-2">
                <Panel title="Định danh">
                  <dl>
                    <KV k="Trạng thái"><LifecycleBadge label={v.lifecycle_label} /></KV>
                    <KV k="Status / evaluation / origin"><Mono>{v.status}</Mono> · <Mono>{v.evaluation_status}</Mono> · <Mono>{v.origin}</Mono></KV>
                    <KV k="Artifact ref"><Mono>{v.artifact_ref}</Mono></KV>
                    <KV k="Digest"><Mono>{v.artifact_digest ?? "—"}</Mono></KV>
                    <KV k="Fingerprint"><Mono>{v.fingerprint}</Mono></KV>
                    <KV k="Tasks">{v.tasks.join(", ")}</KV>
                  </dl>
                </Panel>
                <Panel title="Điều kiện duyệt (kiểm tra thật)">
                  <ul className="space-y-1 text-xs" aria-label="Điều kiện duyệt">
                    {p.checks.map((c) => (
                      <li key={c.id} className="flex items-start gap-2">
                        {c.ok ? <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 text-emerald-600" aria-label="đạt" /> : <XCircle className="mt-0.5 h-3.5 w-3.5 text-red-500" aria-label="chưa đạt" />}
                        <span><span className="font-medium">{c.id}</span>{c.advisory ? " (khuyến nghị, không chặn)" : ""} — {c.detail}</span>
                      </li>
                    ))}
                  </ul>
                </Panel>
              </div>

              <Panel title="Evaluation runs của đúng phiên bản này">
                {p.evaluation_runs.length === 0 ? (
                  <p className="text-xs text-slate-500">Chưa có evaluation run nào cho phiên bản này nên chưa thể duyệt.</p>
                ) : (
                  <ul className="divide-y divide-slate-100 text-xs">
                    {p.evaluation_runs.map((r) => (
                      <li key={r.id} className="flex flex-wrap items-center justify-between gap-2 py-1.5">
                        <span><Mono>{short(r.id)}</Mono> · nhãn {r.label_kind} · {fmtDate(r.finished_at)} · digest {r.artifact_digest_verified ? "đã xác minh" : "chưa xác minh"}</span>
                        <RunBadge status={r.verdict ?? r.status} />
                      </li>
                    ))}
                  </ul>
                )}
              </Panel>

              <Panel title="Quyết định Admin">
                <div className="grid gap-4 md:grid-cols-2">
                  <div>
                    <p className="mb-1 text-xs font-semibold text-slate-700">Duyệt (APPROVED — không kích hoạt)</p>
                    <ReasonAction
                      label="Duyệt phiên bản này"
                      confirm={`Duyệt đúng fingerprint ${v.fingerprint.slice(0, 12)}… với evaluation run ${passRun ? short(passRun.id) : "—"}. Duyệt KHÔNG đưa model vào phục vụ.`}
                      disabled={!p.approvable || !passRun}
                      disabledReason={p.approvable ? undefined : "Chưa đủ điều kiện duyệt (xem danh sách kiểm tra)."}
                      run={async (reason, key) => {
                        const r = await aiCenter.approve(versionId, { expected_fingerprint: v.fingerprint, expected_artifact_digest: v.artifact_digest ?? undefined, evaluation_run_id: passRun!.id, reason }, key);
                        return `Đã duyệt: ${r.status}. Không kích hoạt.`;
                      }}
                      onDone={state.reload}
                    />
                  </div>
                  <div>
                    <p className="mb-1 text-xs font-semibold text-slate-700">Từ chối</p>
                    <ReasonAction
                      label="Từ chối phiên bản này"
                      variant="danger"
                      confirm="Chuyển sang rejected (lưu lịch sử, không xóa)."
                      disabled={!["registered", "evaluating", "evaluation_passed"].includes(v.status)}
                      disabledReason="Trạng thái hiện tại không cho phép từ chối."
                      run={async (reason, key) => `Đã chuyển: ${(await aiCenter.reject(versionId, { expected_fingerprint: v.fingerprint, reason }, key)).status}`}
                      onDone={state.reload}
                    />
                  </div>
                </div>
                <p className="mt-3 text-[11px] text-slate-500">{p.activation}</p>
              </Panel>

              <LineagePanel id={versionId} />

              <Panel title="Lịch sử trạng thái">
                <ul className="space-y-1 text-xs">
                  {v.events.map((e, i) => (
                    <li key={i}>{fmtDate(e.at)} — {e.from ?? "∅"} → <b>{e.to}</b>{e.reason ? ` (${e.reason})` : ""}</li>
                  ))}
                </ul>
              </Panel>
              <Notice kind="info">Mọi quyết định được ghi vào nhật ký bất biến cùng danh tính Admin và thời điểm.</Notice>
            </>
          );
        }}
      </CenterGate>
    </AiCenterFrame>
  );
}
