"use client";

import { AiCenterFrame, CenterGate, KV, Mono, Panel, useCenterLoad } from "@/components/ai-center/AiCenterFrame";
import { Notice } from "@/components/training-data/common";
import { Badge } from "@/components/ui/badge";
import { aiCenter } from "@/services/ai-center.service";

export default function AiCenterGovernancePage() {
  const state = useCenterLoad(aiCenter.governance);
  return (
    <AiCenterFrame title="AI Governance" subtitle="Trạng thái các cổng chính sách và cờ tính năng. Chỉ đọc: trang này không thể mở một cổng nào.">
      <CenterGate state={state}>
        {(g) => (
          <>
            <Panel title="Các cổng chính sách">
              <ul className="space-y-2 text-xs">
                {g.gates.map((x) => (
                  <li key={x.gate} className="flex flex-col gap-0.5 sm:flex-row sm:items-start sm:gap-3">
                    <span className="w-60 shrink-0 font-medium">{x.gate}</span>
                    <Badge variant="warning" className="w-fit">{x.state}</Badge>
                    <span className="text-slate-600">{x.why}</span>
                  </li>
                ))}
              </ul>
              <div className="mt-2 text-xs">Hàm <Mono>training_student_capture_time()</Mono> trả NULL: {g.d9_capture_time_function_returns_null ? <Badge variant="success">đúng</Badge> : <Badge variant="destructive">KHÔNG — cần kiểm tra ngay</Badge>}</div>
            </Panel>
            <div className="grid gap-4 lg:grid-cols-2">
              <Panel title="Baseline">
                {g.baseline ? (
                  <dl><KV k="Model"><Mono>{g.baseline.artifact_ref}</Mono></KV><KV k="Nhãn">{g.baseline.version_label}</KV><KV k="Trạng thái">{g.baseline.status}</KV><KV k="Digest"><Mono>{g.baseline.digest}</Mono></KV></dl>
                ) : <p className="text-xs text-slate-500">Chưa đăng ký baseline.</p>}
              </Panel>
              <Panel title="Gold label tổng hợp (synthetic)">
                {g.synthetic_gold ? (
                  <dl>
                    <KV k="Số mẫu">{g.synthetic_gold.items}</KV>
                    <KV k="Giáo viên thật đã được Admin xác nhận">{g.synthetic_gold.attested_human_teachers}</KV>
                    <KV k="Nhãn của giáo viên trên mẫu nghiên cứu">{g.synthetic_gold.research_labels}</KV>
                    <KV k="Mẫu đã duyệt">{g.synthetic_gold.approved_items}</KV>
                  </dl>
                ) : null}
              </Panel>
            </div>
            <Panel title="Chính sách đồng ý (phiên bản mới nhất theo đối tượng)">
              {g.consent_policy_latest.length === 0 ? <p className="text-xs text-slate-500">Chưa có phiên bản chính sách nào.</p> : (
                <ul className="text-xs">{g.consent_policy_latest.map((p) => <li key={p.audience}>{p.audience}: <Mono>{p.version}</Mono> · {p.status}</li>)}</ul>
              )}
            </Panel>
            <Panel title="Cờ tính năng">
              <div className="max-w-full overflow-x-auto"><table className="w-full text-left text-xs">
                <caption className="sr-only">Feature flags</caption>
                <thead className="text-slate-500"><tr><th className="py-1 pr-3">Cờ</th><th className="pr-3">Trạng thái</th><th>Ghi chú</th></tr></thead>
                <tbody>{g.feature_flags.map((f) => (
                  <tr key={f.flag} className="border-t border-slate-100"><td className="py-1 pr-3"><Mono>{f.flag}</Mono></td><td className="pr-3">{f.enabled ? <Badge variant="success">bật</Badge> : <Badge variant="outline">tắt</Badge>}</td><td>{f.locked_note ?? ""}</td></tr>
                ))}</tbody>
              </table></div>
            </Panel>
            <Notice kind="info">{g.note}</Notice>
          </>
        )}
      </CenterGate>
    </AiCenterFrame>
  );
}
