"use client";

import { useState } from "react";
import { Button } from "@/components/ui/button";
import { AdminTrainingFrame } from "@/components/training-data/AdminTrainingFrame";
import { Gate, useLoad } from "@/components/training-data/common";
import { TeacherVerificationPanel } from "@/components/training-data/TeacherVerificationPanel";
import { goldAdmin, type GoldExport } from "@/services/synthetic-gold.service";

const STATUS: Record<string, string> = { awaiting_first: "chờ vòng 1", awaiting_second: "chờ vòng 2", agreed: "đồng thuận", needs_adjudication: "cần phân xử", adjudicated: "đã phân xử", approved: "đã duyệt", rejected: "đã từ chối" };

export default function AdminSyntheticGoldPage() {
  const items = useLoad(goldAdmin.items);
  const cov = useLoad(goldAdmin.coverage);
  const versions = useLoad(goldAdmin.versions);
  const progress = useLoad(goldAdmin.progress);
  const readiness = useLoad(goldAdmin.readiness);
  const annotators = useLoad(goldAdmin.annotators);
  const audit = useLoad(goldAdmin.audit);
  const funnel = useLoad(goldAdmin.funnel);
  const [planMsg, setPlanMsg] = useState<string | null>(null);
  const [exported, setExported] = useState<GoldExport | null>(null);

  async function exportVersion(id: string) {
    try {
      const out = await goldAdmin.exportVersion(id);
      setExported(out);
      setMsg(null);
      audit.reload();
      const blob = new Blob([JSON.stringify(out, null, 2)], { type: "application/json" });
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = `synthetic-gold-${out.version.name}-v${out.version.version_no}.json`;
      a.click();
      URL.revokeObjectURL(a.href);
    } catch (e) {
      setExported(null);
      setMsg(e instanceof Error ? e.message : "Không xuất được bộ dữ liệu.");
    }
  }
  const [msg, setMsg] = useState<string | null>(null);

  async function decide(id: string, d: "approve" | "reject") {
    const reason = d === "reject" ? window.prompt("Lý do từ chối (bắt buộc)") ?? "" : undefined;
    if (d === "reject" && !reason?.trim()) return;
    try {
      await goldAdmin.decide(id, d, reason);
      setMsg(null);
      items.reload();
      cov.reload();
    } catch (e) {
      setMsg(e instanceof Error ? e.message : "Thao tác bị từ chối.");
    }
  }

  async function plan(teacherIds: string[], apply: boolean) {
    if (apply && !window.confirm("Áp dụng kế hoạch: mỗi mẫu đang chờ sẽ được giao cho hai giáo viên thật khác nhau. Tiếp tục?")) return;
    try {
      const r = await goldAdmin.plan(teacherIds, apply);
      setPlanMsg(`${apply ? "Đã áp dụng" : "Xem trước"}: ${r.items} mẫu, tải theo giáo viên ${Object.values(r.load).join("/")}.`);
      setMsg(null);
      if (apply) { funnel.reload(); audit.reload(); }
    } catch (e) {
      setPlanMsg(null);
      setMsg(e instanceof Error ? e.message : "Thao tác bị từ chối.");
    }
  }

  async function attest(userId: string) {
    const kind = window.prompt("Loại (human_teacher / human_admin / scripted_demo)") ?? "";
    if (!kind.trim()) return;
    const note = window.prompt("Ghi chú xác nhận (ai đã xác minh người này, bằng cách nào)") ?? "";
    if (!note.trim()) return;
    try {
      await goldAdmin.attest(userId, kind.trim(), note.trim());
      setMsg(null);
      annotators.reload();
      progress.reload();
      readiness.reload();
      audit.reload();
    } catch (e) {
      setMsg(e instanceof Error ? e.message : "Thao tác bị từ chối.");
    }
  }

  return (
    <AdminTrainingFrame title="Gán nhãn dữ liệu tổng hợp" subtitle="Bản ghi TTS cho nghiên cứu. Bộ dữ liệu tạo ra mang nhãn synthetic_research: không phải giọng thật, không phải gold sản xuất, không chứng minh chất lượng mô hình.">
      <Gate state={cov}>
        {(c) => (
          <p className="rounded-lg border border-slate-200 bg-white p-3 text-xs text-slate-700" data-testid="gold-coverage">
            {c.items} mục · {c.approved} đã duyệt · {c.rejected} từ chối · theo mức: {Object.entries(c.approved_by_level).map(([k, v]) => `${k} ${v}`).join(", ")} · {c.topics} chủ đề. {c.note}
          </p>
        )}
      </Gate>
      <Gate state={progress}>
        {(p) => (
          <section className="space-y-1 rounded-lg border border-slate-200 bg-white p-3 text-xs text-slate-700" data-testid="gold-progress">
            <h2 className="text-sm font-bold text-slate-900">Tiến độ gán nhãn (chỉ mục nghiên cứu)</h2>
            <p>{p.research_items} mục nghiên cứu: {Object.entries(p.research_status).map(([k, v]) => `${STATUS[k] ?? k} ${v}`).join(", ") || "—"}. {p.workflow_demo_items} mục demo/UI-test (chỉ để thử quy trình, không bao giờ vào bộ dữ liệu huấn luyện).</p>
            <p>Đồng thuận giữa người thật (đã xác nhận): {p.human_agreement.pairs} cặp{p.human_agreement.needs_adjudication_rate !== null ? ` · cần phân xử ${(p.human_agreement.needs_adjudication_rate * 100).toFixed(0)}%` : " · chưa có dữ liệu — không có số liệu được bịa ra"}.</p>
            <p>Tài khoản đã xác nhận: giảng viên thật {p.annotator_kinds.human_teacher ?? 0}, quản trị thật {p.annotator_kinds.human_admin ?? 0}, tài khoản kịch bản {p.annotator_kinds.scripted_demo ?? 0}.</p>
          </section>
        )}
      </Gate>
      <Gate state={readiness}>
        {(r) => (
          <p className={`rounded-lg border p-3 text-xs ${r.ready_for_experiment ? "border-emerald-200 bg-emerald-50 text-emerald-800" : "border-amber-200 bg-amber-50 text-amber-900"}`} data-testid="gold-readiness">
            {r.ready_for_experiment ? "Đủ điều kiện cho một thử nghiệm (không phải khẳng định chất lượng)." : `Chưa đủ dữ liệu người thật đã duyệt: ${r.blocking_reasons.join("; ")}.`} {r.note}
          </p>
        )}
      </Gate>
      <TeacherVerificationPanel onChanged={() => { annotators.reload(); progress.reload(); readiness.reload(); funnel.reload(); audit.reload(); }} />
      <Gate state={annotators}>
        {(rows) => (
          <section className="max-w-full overflow-x-auto rounded-lg border border-slate-200 bg-white" data-testid="gold-annotators">
            <table className="w-full text-left text-xs">
              <thead className="text-slate-500"><tr><th className="p-2">Người gán nhãn</th><th className="p-2">Vai trò</th><th className="p-2">Số nhãn</th><th className="p-2">Xác nhận</th><th className="p-2" /></tr></thead>
              <tbody>
                {rows.map((a) => (
                  <tr key={a.user_id} className="border-t border-slate-100">
                    <td className="p-2 font-mono">{a.user_id.slice(0, 8)}</td><td className="p-2">{a.role}</td><td className="p-2">{a.annotations}</td><td className="p-2">{a.kind}</td>
                    <td className="p-2"><Button size="sm" variant="outline" onClick={() => attest(a.user_id)}>Xác nhận…</Button></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </section>
        )}
      </Gate>
      <Gate state={funnel}>
        {(f) => (
          <section className="space-y-1 rounded-lg border border-slate-200 bg-white p-3 text-xs text-slate-700" data-testid="gold-funnel">
            <h2 className="text-sm font-bold text-slate-900">Phễu gán nhãn (chỉ nhãn của người thật đã xác nhận)</h2>
            <p>{f.research_items} mẫu nghiên cứu · vòng 1: {f.first_review} · vòng 2: {f.second_review} · bất đồng: {f.disagreement} · đã phân xử: {f.adjudicated} · đã duyệt: {f.approved} · từ chối: {f.rejected}</p>
            <p>Thiếu vòng 1: {f.missing_first} · thiếu vòng 2: {f.missing_second} · có giáo viên báo &quot;không thể đánh giá&quot;: {f.items_with_cannot_assess} (≥ 2 giáo viên: {f.items_flagged_by_two_or_more_teachers}).</p>
            <p data-testid="gold-agreement">Độ đồng thuận giữa người chấm: {f.inter_rater_agreement === "insufficient_data" ? "chưa đủ dữ liệu (cần ít nhất hai giáo viên thật chấm cùng một mẫu)" : "xem mục tiến độ"}.</p>
          </section>
        )}
      </Gate>
      <Gate state={annotators}>
        {(rows) => {
          const humans = rows.filter((r) => r.kind === "human_teacher").map((r) => r.user_id);
          return (
            <section className="space-y-1 rounded-lg border border-slate-200 bg-white p-3 text-xs text-slate-700" data-testid="gold-assign">
              <h2 className="text-sm font-bold text-slate-900">Giao mẫu cho giáo viên thật</h2>
              {humans.length < 2 ? <p>Cần ít nhất hai giáo viên đã được xác nhận là người thật ({humans.length} hiện có). Chưa thể giao mẫu; các mẫu giữ trạng thái chờ.</p> : (
                <div className="flex flex-wrap gap-2">
                  <Button size="sm" variant="outline" onClick={() => plan(humans, false)}>Xem trước kế hoạch</Button>
                  <Button size="sm" onClick={() => plan(humans, true)}>Áp dụng kế hoạch</Button>
                </div>
              )}
              {planMsg && <p>{planMsg}</p>}
            </section>
          );
        }}
      </Gate>
      {msg && <p className="text-xs text-red-600" role="alert">{msg}</p>}
      <Gate state={items}>
        {(rows) => (
          <div className="max-w-full overflow-x-auto rounded-lg border border-slate-200 bg-white">
            <table className="w-full text-left text-xs">
              <thead className="text-slate-500"><tr><th className="p-2">Mức</th><th className="p-2">Chủ đề</th><th className="p-2">Lô</th><th className="p-2">Trạng thái</th><th className="p-2">Điểm cuối</th><th className="p-2">Thao tác</th></tr></thead>
              <tbody>
                {rows.map((r) => (
                  <tr key={r.id} className="border-t border-slate-100">
                    <td className="p-2 font-semibold">{r.cefr_level}</td><td className="p-2">{r.topic}</td><td className="p-2">{r.batch}{r.usage_restriction === "workflow_demo_only" ? " · chỉ demo" : ""}</td>
                    <td className="p-2">{STATUS[r.status] ?? r.status}</td>
                    <td className="p-2">{r.final_scores ? Object.values(r.final_scores).join("/") : "—"}</td>
                    <td className="p-2">
                      {(r.status === "agreed" || r.status === "adjudicated") && <Button size="sm" onClick={() => decide(r.id, "approve")}>Duyệt</Button>}{" "}
                      {!["approved", "rejected"].includes(r.status) && <Button size="sm" variant="outline" onClick={() => decide(r.id, "reject")}>Từ chối</Button>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Gate>
      <Gate state={versions}>
        {(v) => (
          <ul className="space-y-1 text-xs text-slate-700" data-testid="gold-versions">
            {v.map((x) => <li key={x.id} className="rounded border border-slate-200 bg-white p-2">{x.name} v{x.version_no} · {x.status} · {x.members} mục · {x.label_kind} {x.content_sha256 ? `· sha256 ${x.content_sha256.slice(0, 12)}…` : ""}{x.status === "locked" && <Button size="sm" variant="outline" className="ml-2" onClick={() => exportVersion(x.id)}>Xuất & kiểm tra hash</Button>}</li>)}
          </ul>
        )}
      </Gate>
      {exported && (
        <p className={`rounded-lg border p-3 text-xs ${exported.eligible_for_evaluation ? "border-emerald-200 bg-emerald-50 text-emerald-800" : "border-amber-200 bg-amber-50 text-amber-900"}`} data-testid="gold-export-result">
          Hash {exported.hash_verified ? "khớp" : "KHÔNG khớp (dữ liệu đã bị thay đổi?)"} · {exported.members} mục · {Object.entries(exported.split_counts).map(([k, n]) => `${k} ${n}`).join(", ")} · rò rỉ nhóm kịch bản: {exported.split_leakage_groups.length} · {exported.eligible_for_evaluation ? "đủ điều kiện làm dữ liệu đánh giá (synthetic)" : "KHÔNG đủ điều kiện làm dữ liệu đánh giá"}. {exported.caveat}
        </p>
      )}
      <Gate state={audit}>
        {(rows) => (
          <ul className="space-y-1 text-xs text-slate-600" data-testid="gold-audit">
            {rows.slice(0, 15).map((a, i) => <li key={`${a.at}-${i}`} className="rounded border border-slate-200 bg-white p-2">{new Date(a.at).toLocaleString("vi-VN")} · {a.role} {a.actor.slice(0, 8)} · {a.action}</li>)}
          </ul>
        )}
      </Gate>
    </AdminTrainingFrame>
  );
}
