"use client";

// Round 16 (R16-D05): Admin UI for the two-Teacher gold-review AGREEMENT CRITERIA. The backend (Round 14) already
// enforced everything; there was simply no screen, so an Admin could not propose or approve the owner's values.
// Nothing is pre-filled: the thresholds are the owner's decision. Approval needs a reason AND the owner's
// authorization reference (database-enforced). Until a version is approved, reviewed pairs wait as
// `criteria_not_approved` and no student sample reaches Admin review or a dataset through the gold path.
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { AdminTrainingFrame } from "@/components/training-data/AdminTrainingFrame";
import { Gate, Notice, SELECT_CLASS, errMsg, fmtDate, useLoad } from "@/components/training-data/common";
import { trainingDataAdmin } from "@/services/training-data.service";
import type { GoldConfigList, GoldConfigRow, GoldCriteria } from "@/types/training-data";

const STATUS: Record<GoldConfigRow["status"], string> = { proposed: "Đề xuất (chưa áp dụng)", approved: "Đã phê duyệt", revoked: "Đã thu hồi" };

function num(v: string): number | null {
  if (v.trim() === "") return null;
  const n = Number(v);
  return Number.isFinite(n) ? n : null;
}

function ProposeForm({ onDone }: { onDone: () => void }) {
  const [version, setVersion] = useState("");
  const [dim, setDim] = useState("");
  const [total, setTotal] = useState("");
  const [transcript, setTranscript] = useState("");
  const [consensus, setConsensus] = useState("");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ kind: "error" | "success"; text: string } | null>(null);
  const d = num(dim), t = num(total);
  const valid = version.trim() && d !== null && t !== null && d >= 0 && d <= 100 && t >= 0 && t <= 100 && transcript && consensus;

  const submit = async () => {
    if (!valid) return;
    setBusy(true);
    setMsg(null);
    try {
      const criteria: GoldCriteria = { max_dimension_diff: d!, max_total_diff: t!, transcript_rule: transcript as GoldCriteria["transcript_rule"], consensus_rule: consensus as GoldCriteria["consensus_rule"] };
      await trainingDataAdmin.proposeGoldConfig({ version: version.trim(), criteria, note: note.trim() || undefined });
      setMsg({ kind: "success", text: `Đã tạo đề xuất ${version.trim()}. Đề xuất chưa có hiệu lực cho đến khi được phê duyệt với mã ủy quyền của chủ dự án.` });
      setVersion(""); setDim(""); setTotal(""); setTranscript(""); setConsensus(""); setNote("");
      onDone();
    } catch (e) {
      setMsg({ kind: "error", text: errMsg(e) });
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="space-y-3 rounded-xl border border-slate-200 bg-white p-4" data-testid="gold-propose">
      <h2 className="text-sm font-semibold text-slate-900">Đề xuất phiên bản tiêu chí mới</h2>
      <p className="text-xs text-slate-600">Không có giá trị mặc định: các ngưỡng do chủ dự án quyết định. Một phiên bản đã tạo không thể sửa; muốn đổi thì tạo phiên bản mới.</p>
      <div className="grid gap-3 sm:grid-cols-2">
        <label className="text-xs text-slate-700">Phiên bản
          <Input value={version} onChange={(e) => setVersion(e.target.value)} maxLength={40} placeholder="ví dụ: 2027-01-v1" aria-label="Phiên bản" />
        </label>
        <label className="text-xs text-slate-700">Chênh lệch tối đa mỗi tiêu chí (điểm, 0–100)
          <Input value={dim} onChange={(e) => setDim(e.target.value)} inputMode="decimal" aria-label="Chênh lệch tối đa mỗi tiêu chí" />
        </label>
        <label className="text-xs text-slate-700">Chênh lệch tối đa tổng điểm (0–100)
          <Input value={total} onChange={(e) => setTotal(e.target.value)} inputMode="decimal" aria-label="Chênh lệch tối đa tổng điểm" />
        </label>
        <label className="text-xs text-slate-700">Quy tắc transcript
          <select className={SELECT_CLASS} value={transcript} onChange={(e) => setTranscript(e.target.value)} aria-label="Quy tắc transcript">
            <option value="">— chọn —</option>
            <option value="normalized_equal">normalized_equal: hai transcript phải giống nhau sau chuẩn hóa</option>
          </select>
        </label>
        <label className="text-xs text-slate-700">Quy tắc điểm đồng thuận
          <select className={SELECT_CLASS} value={consensus} onChange={(e) => setConsensus(e.target.value)} aria-label="Quy tắc điểm đồng thuận">
            <option value="">— chọn —</option>
            <option value="mean_half_step_down">mean_half_step_down: trung bình điểm của hai giáo viên, làm tròn xuống bội số 0,5 gần nhất</option>
          </select>
        </label>
        <label className="text-xs text-slate-700 sm:col-span-2">Ghi chú (không bắt buộc)
          <textarea className="h-16 w-full rounded-md border border-slate-300 p-2 text-xs" value={note} maxLength={2000} onChange={(e) => setNote(e.target.value)} aria-label="Ghi chú" />
        </label>
      </div>
      <Button size="sm" disabled={!valid || busy} onClick={submit} data-testid="gold-propose-submit">Tạo đề xuất</Button>
      {msg && <Notice kind={msg.kind}>{msg.text}</Notice>}
    </section>
  );
}

function DecisionPanel({ row, onDone }: { row: GoldConfigRow; onDone: () => void }) {
  const [reason, setReason] = useState("");
  const [auth, setAuth] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ kind: "error" | "success"; text: string } | null>(null);
  const act = async (decision: "approved" | "revoked") => {
    setBusy(true);
    setMsg(null);
    try {
      const r = await trainingDataAdmin.decideGoldConfig(row.version, { decision, reason: reason.trim(), authorizationRef: decision === "approved" ? auth.trim() : undefined });
      setMsg({ kind: "success", text: decision === "approved" ? `Đã phê duyệt ${row.version}. ${r.rejudged} cặp review đang chờ đã được đánh giá lại.` : `Đã thu hồi ${row.version}.` });
      setReason(""); setAuth("");
      onDone();
    } catch (e) {
      setMsg({ kind: "error", text: errMsg(e) });
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="mt-2 space-y-2 rounded-lg border border-slate-200 bg-slate-50 p-3">
      <Input value={reason} onChange={(e) => setReason(e.target.value)} maxLength={2000} placeholder="Lý do (bắt buộc)" aria-label={`Lý do ${row.version}`} />
      {row.status !== "approved" && (
        <Input value={auth} onChange={(e) => setAuth(e.target.value)} maxLength={200} placeholder="Mã ủy quyền của chủ dự án (bắt buộc để phê duyệt)" aria-label={`Mã ủy quyền ${row.version}`} />
      )}
      <div className="flex gap-2">
        {row.status !== "approved" && (
          <Button size="sm" disabled={busy || !reason.trim() || !auth.trim()} onClick={() => act("approved")}>Phê duyệt</Button>
        )}
        {row.status === "approved" && (
          <Button size="sm" variant="outline" disabled={busy || !reason.trim()} onClick={() => act("revoked")}>Thu hồi</Button>
        )}
      </div>
      {msg && <Notice kind={msg.kind}>{msg.text}</Notice>}
    </div>
  );
}

export default function GoldCriteriaPage() {
  const state = useLoad<GoldConfigList>(trainingDataAdmin.goldConfigs);
  return (
    <AdminTrainingFrame title="Tiêu chí đồng thuận (review vàng hai giáo viên)" subtitle="Hai giáo viên review độc lập; tiêu chí này quyết định khi nào hai kết quả được coi là đồng thuận, khi nào cần phân xử.">
      <Gate state={state}>
        {(d) => (
          <div className="space-y-4">
            {d.current ? (
              <Notice kind="success">Đang áp dụng: phiên bản <b>{d.current.version}</b> (chênh lệch mỗi tiêu chí ≤ {d.current.criteria.max_dimension_diff}, tổng ≤ {d.current.criteria.max_total_diff}).</Notice>
            ) : (
              <Notice kind="info">Chưa có tiêu chí nào được phê duyệt. Các cặp review hai giáo viên được ghi nhận là <code>criteria_not_approved</code> và không đi tiếp tới Admin hay dataset.</Notice>
            )}
            <section className="rounded-xl border border-slate-200 bg-white p-4">
              <h2 className="mb-2 text-sm font-semibold text-slate-900">Các phiên bản</h2>
              {d.configs.length === 0 ? (
                <p className="text-xs text-slate-500" data-testid="gold-no-configs">Chưa có phiên bản nào.</p>
              ) : (
                <ul className="space-y-3">
                  {d.configs.map((c) => (
                    <li key={c.id} className="rounded-lg border border-slate-200 p-3 text-xs">
                      <div className="flex flex-wrap items-center gap-2">
                        <b>{c.version}</b>
                        <span className="rounded bg-slate-100 px-1.5 py-0.5">{STATUS[c.status] ?? c.status}</span>
                        {c.current && <span className="rounded bg-emerald-100 px-1.5 py-0.5 text-emerald-800">đang áp dụng</span>}
                        <span className="text-slate-500">tạo lúc {fmtDate(c.created_at)}</span>
                      </div>
                      <p className="mt-1 text-slate-700">mỗi tiêu chí ≤ {c.criteria.max_dimension_diff} · tổng ≤ {c.criteria.max_total_diff} · transcript: {c.criteria.transcript_rule} · đồng thuận: {c.criteria.consensus_rule}</p>
                      {c.authorization_ref && <p className="text-slate-500">mã ủy quyền: {c.authorization_ref}</p>}
                      {c.note && <p className="text-slate-500">ghi chú: {c.note}</p>}
                      {c.status !== "revoked" && <DecisionPanel row={c} onDone={state.reload} />}
                    </li>
                  ))}
                </ul>
              )}
            </section>
            <ProposeForm onDone={state.reload} />
            <p className="text-xs text-slate-500">{d.note}</p>
          </div>
        )}
      </Gate>
    </AdminTrainingFrame>
  );
}
