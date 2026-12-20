"use client";

import Link from "next/link";
import { Activity, Cpu, Database, FlaskConical, PackageCheck, ShieldCheck, Workflow } from "lucide-react";
import { KPIStatCard } from "@/components/dashboard/KPIStatCard";
import { EmptyState } from "@/components/dashboard/states";
import { CenterGate, AiCenterFrame, KV, LifecycleBadge, Mono, Panel, RunBadge, short, useCenterLoad } from "@/components/ai-center/AiCenterFrame";
import { fmtDate } from "@/components/training-data/common";
import { aiCenter } from "@/services/ai-center.service";

export default function AiCenterDashboardPage() {
  const state = useCenterLoad(aiCenter.dashboard);
  return (
    <AiCenterFrame title="AI Center — vòng đời mô hình" subtitle="Dữ liệu thật từ cơ sở dữ liệu: dataset, huấn luyện, đánh giá, đăng ký, duyệt và serving. Không có số liệu giả lập.">
      <CenterGate state={state}>
        {(d) => {
          const jobs = d.training.by_status;
          const total = Object.values(jobs).reduce((a, b) => a + b, 0);
          return (
            <>
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
                <KPIStatCard label="Dataset version" value={d.datasets.versions} icon={Database} href="/admin/ai/center/datasets" />
                <KPIStatCard label="Training jobs" value={total} icon={Workflow} hint={`${jobs.running ?? 0} đang chạy · ${jobs.queued ?? 0} chờ`} href="/admin/ai/center/training" />
                <KPIStatCard label="Phiên bản model" value={d.registry.versions} icon={PackageCheck} hint={`${d.registry.models} model`} href="/admin/ai/center/models" />
                <KPIStatCard label="Chờ duyệt" value={d.pending_approvals.length} icon={ShieldCheck} tone={d.pending_approvals.length ? "warning" : "default"} href="/admin/ai/center/models" />
              </div>

              <div className="grid gap-4 lg:grid-cols-2">
                <Panel title="Baseline đang phục vụ">
                  {d.active_baseline ? (
                    <dl>
                      <KV k="Trạng thái">
                        <LifecycleBadge label={d.active_baseline.lifecycle_label} />
                      </KV>
                      <KV k="Version">
                        <Mono>{short(d.active_baseline.id)}</Mono> · {d.active_baseline.label}
                      </KV>
                    </dl>
                  ) : (
                    <EmptyState title="Chưa đăng ký baseline" description="Baseline cần được operator ủy quyền và Admin bootstrap (quy trình registry)." />
                  )}
                </Panel>
                <Panel title="Candidate (training output)">
                  {d.candidates.length === 0 ? (
                    <EmptyState title="Chưa có candidate nào được đăng ký" description="Một artifact huấn luyện chỉ xuất hiện ở đây sau khi được đăng ký vào registry." />
                  ) : (
                    <ul className="space-y-2">
                      {d.candidates.map((c) => (
                        <li key={c.id} className="flex items-center justify-between gap-2 text-xs">
                          <Link href={`/admin/ai/center/models/${c.id}`} className="font-mono text-indigo-700 hover:underline">
                            {short(c.id)}
                          </Link>
                          <LifecycleBadge label={c.lifecycle_label} />
                        </li>
                      ))}
                    </ul>
                  )}
                </Panel>
              </div>

              <div className="grid gap-4 lg:grid-cols-2">
                <Panel title="Training jobs gần đây">
                  {d.training.recent.length === 0 ? (
                    <EmptyState title="Chưa có training job" />
                  ) : (
                    <ul className="divide-y divide-slate-100">
                      {d.training.recent.map((j) => (
                        <li key={j.id} className="flex items-center justify-between gap-2 py-1.5 text-xs">
                          <Link href={`/admin/ai/center/training/${j.id}`} className="font-mono text-indigo-700 hover:underline">
                            {short(j.id)}
                          </Link>
                          <span className="text-slate-500">{fmtDate(j.created_at)}</span>
                          <RunBadge status={j.status} />
                        </li>
                      ))}
                    </ul>
                  )}
                </Panel>
                <Panel title="Evaluation gần đây">
                  {d.evaluation.recent_runs.length === 0 ? (
                    <EmptyState title="Chưa có evaluation run" description="Run được ghi bởi runner đánh giá trên máy GPU; không có kết quả nào được tự đánh dấu PASS." />
                  ) : (
                    <ul className="divide-y divide-slate-100">
                      {d.evaluation.recent_runs.map((r) => (
                        <li key={r.id} className="flex items-center justify-between gap-2 py-1.5 text-xs">
                          <Mono>{short(r.id)}</Mono>
                          <span className="text-slate-500">{r.is_baseline ? "baseline" : "candidate"} · {r.label_kind}</span>
                          <RunBadge status={r.verdict ?? r.status} />
                        </li>
                      ))}
                    </ul>
                  )}
                </Panel>
              </div>

              <div className="grid gap-4 lg:grid-cols-2">
                <Panel title="Job lỗi">
                  {d.failed_jobs.length === 0 ? (
                    <p className="text-xs text-slate-500">Không có job lỗi.</p>
                  ) : (
                    <ul className="space-y-1 text-xs">
                      {d.failed_jobs.map((j) => (
                        <li key={j.id}>
                          <Link href={`/admin/ai/center/training/${j.id}`} className="font-mono text-indigo-700 hover:underline">
                            {short(j.id)}
                          </Link>{" "}
                          — {j.failure_reason ?? "không rõ lý do"}
                        </li>
                      ))}
                    </ul>
                  )}
                </Panel>
                <Panel title="GPU (sự kiện gần nhất của trainer)">
                  {d.gpu ? (
                    <dl>
                      <KV k="Nhiệt độ"><span className="inline-flex items-center gap-1"><Cpu className="h-3 w-3" />{d.gpu.gpu_temp_c ?? "—"} °C</span></KV>
                      <KV k="VRAM">{d.gpu.gpu_mem_mb ?? "—"} MiB</KV>
                      <KV k="Ghi nhận lúc">{fmtDate(d.gpu.ts)}</KV>
                      <KV k="Nguồn">{d.gpu.source}</KV>
                    </dl>
                  ) : (
                    <p className="text-xs text-slate-500">Chưa có dữ liệu GPU: API không đọc trực tiếp GPU, chỉ hiển thị sự kiện do trainer ghi.</p>
                  )}
                </Panel>
              </div>

              <Panel title="Hoạt động Admin gần đây">
                {d.recent_events.length === 0 ? (
                  <p className="text-xs text-slate-500">Chưa có thao tác nào được ghi.</p>
                ) : (
                  <ul className="divide-y divide-slate-100 text-xs">
                    {d.recent_events.map((e) => (
                      <li key={e.id} className="flex flex-wrap items-center gap-2 py-1.5">
                        <Activity className="h-3 w-3 text-slate-400" />
                        <span className="font-medium">{e.action}</span>
                        <RunBadge status={e.outcome === "ok" ? "completed" : "failed"} />
                        <span className="text-slate-500">{e.actor} · {fmtDate(e.ts)}</span>
                      </li>
                    ))}
                  </ul>
                )}
              </Panel>
              <p className="flex items-center gap-1 text-[11px] text-slate-400">
                <FlaskConical className="h-3 w-3" /> Huấn luyện/đánh giá chạy trên máy GPU của operator với guard nhiệt độ/VRAM riêng; trang này chỉ xếp hàng, theo dõi và ghi quyết định Admin.
              </p>
            </>
          );
        }}
      </CenterGate>
    </AiCenterFrame>
  );
}
