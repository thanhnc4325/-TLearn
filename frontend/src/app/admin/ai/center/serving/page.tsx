"use client";

import { AiCenterFrame, CenterGate, KV, Mono, Panel, short, useCenterLoad } from "@/components/ai-center/AiCenterFrame";
import { Notice } from "@/components/training-data/common";
import { Badge } from "@/components/ui/badge";
import { aiCenter } from "@/services/ai-center.service";

export default function AiCenterServingPage() {
  const state = useCenterLoad(aiCenter.serving);
  return (
    <AiCenterFrame title="Serving" subtitle="Model đang phục vụ, danh tính thực tế và sức khỏe. Chỉ đọc: giao diện này không đổi model serving và không bật fallback.">
      <CenterGate state={state}>
        {(s) => (
          <>
            <div className="grid gap-4 lg:grid-cols-2">
              <Panel title="Model đang phục vụ">
                <dl>
                  <KV k="Provider">{s.provider}</KV>
                  <KV k="Cấu hình (settings)"><Mono>{s.serving_model_setting}</Mono></KV>
                  <KV k="Digest đang cài">{s.installed_digest ? <Mono>{s.installed_digest}</Mono> : "không đọc được"}</KV>
                  <KV k="Sức khỏe">{s.health === "reachable" ? <Badge variant="success">reachable</Badge> : <Badge variant="destructive">{s.health}</Badge>}</KV>
                  <KV k="Fallback mặc định">{s.fallback_default}</KV>
                </dl>
              </Panel>
              <Panel title="Baseline đã đăng ký">
                {s.registered_baseline ? (
                  <dl>
                    <KV k="Version"><Mono>{short(s.registered_baseline.id)}</Mono> · {s.registered_baseline.version_label} · {s.registered_baseline.status}</KV>
                    <KV k="Artifact"><Mono>{s.registered_baseline.artifact_ref}</Mono></KV>
                    <KV k="Digest đăng ký"><Mono>{s.registered_baseline.artifact_digest ?? "—"}</Mono></KV>
                    <KV k="Khớp digest đang cài">{s.baseline_digest_matches_installed ? <Badge variant="success">khớp</Badge> : <Badge variant="warning">KHÔNG khớp — registry sẽ từ chối phục vụ</Badge>}</KV>
                  </dl>
                ) : (
                  <p className="text-xs text-slate-500">Chưa có baseline nào được đăng ký trong registry của môi trường này.</p>
                )}
              </Panel>
            </div>
            <Panel title="Chế độ theo task">
              <div className="max-w-full overflow-x-auto"><table className="w-full text-left text-xs">
                <caption className="sr-only">Cấu hình task</caption>
                <thead className="text-slate-500"><tr><th className="py-1 pr-3">Task</th><th className="pr-3">Resolution</th><th>Fallback</th></tr></thead>
                <tbody>{s.tasks.map((t) => <tr key={t.task} className="border-t border-slate-100"><td className="py-1 pr-3">{t.task}</td><td className="pr-3">{t.resolution_mode}</td><td>{t.fallback_policy}</td></tr>)}</tbody>
              </table></div>
            </Panel>
            <div className="grid gap-4 lg:grid-cols-2">
              <Panel title="Lịch sử yêu cầu 7 ngày">
                {s.request_history_7d === null ? (
                  <p className="text-xs text-slate-500">Môi trường này chưa có cột lưu run (migration l3h8): không có lịch sử để hiển thị.</p>
                ) : s.request_history_7d.length === 0 ? (
                  <p className="text-xs text-slate-500">Không có run nào trong 7 ngày qua.</p>
                ) : (
                  <ul className="text-xs">{s.request_history_7d.map((r, i) => <li key={i}>{r.run_kind} · {r.status} · fallback {r.fallback_used ? "có" : "không"}: <b>{r.n}</b></li>)}</ul>
                )}
              </Panel>
              <Panel title="Lỗi gần đây (7 ngày)">
                {!s.failure_reasons_7d || s.failure_reasons_7d.length === 0 ? <p className="text-xs text-slate-500">Không có lỗi được ghi nhận.</p> : <ul className="text-xs">{s.failure_reasons_7d.map((r, i) => <li key={i}>{r.error}: <b>{r.n}</b></li>)}</ul>}
              </Panel>
            </div>
            <Notice kind="info">{s.controls}</Notice>
          </>
        )}
      </CenterGate>
    </AiCenterFrame>
  );
}
