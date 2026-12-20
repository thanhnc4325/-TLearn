"use client";

import { useCallback, useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { AdminTrainingFrame } from "@/components/training-data/AdminTrainingFrame";
import { Gate, Notice, SELECT_CLASS, errMsg, fmtDate, useLoad } from "@/components/training-data/common";
import { trainingDataAdmin } from "@/services/training-data.service";
import type { PolicyAudience, PolicyDetail, PolicyRow } from "@/types/training-data";

const AUDIENCE_LABEL: Record<PolicyAudience, string> = { student: "Học viên", staff: "Giáo viên (staff)" };
const STATUS_LABEL: Record<string, string> = { draft: "Bản nháp", approved: "Đang áp dụng", superseded: "Đã thay thế", revoked: "Đã thu hồi" };
const PROPOSED_VERSION: Record<PolicyAudience, string> = { student: "2026-12-v3", staff: "2026-12-v1" };   // Round 14: the explicit per-recording draft (v2, automatic submission, is superseded)

/** Edit a DRAFT (the text and its SHA-256 change; an approved text can never be edited). Used to replace required placeholders (e.g. the erasure-request channel) with real information. */
function DraftEditor({ audience, version, title, text, busy, onSaved }: { audience: PolicyAudience; version: string; title: string; text: string; busy: boolean; onSaved: () => void }) {
  const [t, setT] = useState(text);
  const [saving, setSaving] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const save = async () => {
    setSaving(true);
    setErr(null);
    try {
      await trainingDataAdmin.editPolicyDraft(audience, version, { title, text: t });
      onSaved();
    } catch (e) {
      setErr(errMsg(e));
    } finally {
      setSaving(false);
    }
  };
  return (
    <details className="rounded-lg border border-slate-200 p-3">
      <summary className="cursor-pointer text-xs font-semibold text-slate-800">Sửa bản nháp (đổi nội dung = đổi SHA-256)</summary>
      <div className="mt-2 space-y-2">
        <textarea aria-label="Nội dung chính sách" className="h-56 w-full rounded-md border border-slate-300 p-2 font-mono text-xs" value={t} onChange={(e) => setT(e.target.value)} />
        <Button size="sm" variant="outline" disabled={busy || saving || t === text} onClick={save}>
          Lưu bản nháp
        </Button>
        {err && <Notice kind="error">{err}</Notice>}
      </div>
    </details>
  );
}

/** Approval = a real Admin types the exact version, the exact SHA-256 shown next to the text, a reason and the legal/privacy review reference. */
function PolicyPanel({ audience, version, onChanged }: { audience: PolicyAudience; version: string; onChanged: () => void }) {
  const load = useCallback(() => trainingDataAdmin.getPolicy(audience, version), [audience, version]);
  const state = useLoad<PolicyDetail>(load);
  const [confirmVersion, setConfirmVersion] = useState("");
  const [confirmSha, setConfirmSha] = useState("");
  const [reason, setReason] = useState("");
  const [legal, setLegal] = useState("");
  const [revokeReason, setRevokeReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ kind: "error" | "success"; text: string } | null>(null);

  const act = async (fn: () => Promise<unknown>, ok: string) => {
    setBusy(true);
    setMsg(null);
    try {
      await fn();
      setMsg({ kind: "success", text: ok });
      state.reload();
      onChanged();
    } catch (e) {
      setMsg({ kind: "error", text: errMsg(e) });
    } finally {
      setBusy(false);
    }
  };

  return (
    <Gate state={state}>
      {(p) => (
        <div className="space-y-3 text-sm" data-testid="policy-panel">
          <p className="text-xs text-slate-500">
            {AUDIENCE_LABEL[p.audience]} · phiên bản <b>{p.version}</b> · trạng thái <b>{STATUS_LABEL[p.status] ?? p.status}</b>
          </p>
          <p className="break-all font-mono text-[11px] text-slate-600" data-testid="policy-hash">
            SHA-256: {p.sha256}
          </p>
          <div className="max-h-72 overflow-y-auto whitespace-pre-line rounded-lg border border-slate-200 bg-slate-50 p-3 text-xs text-slate-700" tabIndex={0}>
            {p.text}
          </div>
          {p.blocked_for_activation && (
            <Notice kind="error">
              BLOCKED FOR ACTIVATION: văn bản còn chỗ trống bắt buộc ({p.placeholders.join(", ")}). Hãy bổ sung thông tin thật (ví dụ kênh yêu cầu xóa dữ liệu) trước khi phê duyệt; chủ dự án chưa cung cấp.
            </Notice>
          )}
          {p.status === "approved" && (
            <p className="text-xs text-slate-600">
              Được phê duyệt bởi <code>{p.approved_by}</code> lúc {fmtDate(p.approved_at)}. Lý do: {p.approval_reason}. Tham chiếu rà soát pháp lý: {p.legal_review_reference}.
            </p>
          )}
          {p.status === "draft" && (
            <DraftEditor audience={p.audience} version={p.version} title={p.title} text={p.text} busy={busy} onSaved={() => { state.reload(); onChanged(); }} />
          )}
          {p.status === "draft" && (
            <fieldset className="space-y-2 rounded-lg border border-amber-200 bg-amber-50 p-3" disabled={busy || p.blocked_for_activation}>
              <legend className="px-1 text-xs font-bold text-amber-900">Phê duyệt (hành động của Admin, không thể sửa nội dung sau đó)</legend>
              <Input placeholder={`Nhập đúng phiên bản: ${p.version}`} value={confirmVersion} onChange={(e) => setConfirmVersion(e.target.value)} aria-label="Phiên bản xác nhận" />
              <Input placeholder="Nhập đúng SHA-256 hiển thị ở trên" value={confirmSha} onChange={(e) => setConfirmSha(e.target.value)} aria-label="SHA-256 xác nhận" className="font-mono text-xs" />
              <Input placeholder="Lý do phê duyệt" value={reason} onChange={(e) => setReason(e.target.value)} aria-label="Lý do phê duyệt" />
              <Input placeholder="Tham chiếu rà soát pháp lý / quyền riêng tư (bắt buộc)" value={legal} onChange={(e) => setLegal(e.target.value)} aria-label="Tham chiếu rà soát pháp lý" />
              <Button
                size="sm"
                disabled={busy || !confirmVersion || !confirmSha || !reason.trim() || !legal.trim()}
                onClick={() =>
                  act(() => trainingDataAdmin.approvePolicy(p.audience, p.version, { confirmVersion, confirmSha256: confirmSha, reason, legalReviewReference: legal }), "Đã phê duyệt chính sách. Sự kiện kiểm toán đã được ghi.")
                }
              >
                Phê duyệt chính sách
              </Button>
            </fieldset>
          )}
          {(p.status === "approved" || p.status === "draft") && (
            <div className="flex flex-wrap items-center gap-2">
              <Input placeholder={p.status === "approved" ? "Lý do thu hồi" : "Lý do hủy bản nháp"} value={revokeReason} onChange={(e) => setRevokeReason(e.target.value)} aria-label="Lý do thu hồi" className="max-w-xs" />
              <Button size="sm" variant="destructive" disabled={busy || !revokeReason.trim()} onClick={() => act(() => trainingDataAdmin.revokePolicy(p.audience, p.version, revokeReason), "Đã thu hồi. Không còn đồng ý mới theo phiên bản này.")}>
                {p.status === "approved" ? "Thu hồi" : "Hủy bản nháp"}
              </Button>
            </div>
          )}
          <div>
            <h4 className="mb-1 text-xs font-bold text-slate-800">Nhật ký sự kiện (chỉ thêm, do cơ sở dữ liệu ghi)</h4>
            <ul className="space-y-0.5 text-xs text-slate-600" data-testid="policy-events">
              {p.events.map((e) => (
                <li key={e.id}>
                  {fmtDate(e.at)} — <b>{e.event}</b>
                  {e.actor_user_id ? <> bởi <code>{e.actor_user_id}</code></> : null}
                </li>
              ))}
            </ul>
          </div>
          {msg && <Notice kind={msg.kind}>{msg.text}</Notice>}
        </div>
      )}
    </Gate>
  );
}

function Attestations() {
  const state = useLoad(trainingDataAdmin.listAdultAttestations);
  const [userId, setUserId] = useState("");
  const [status, setStatus] = useState<"adult" | "minor" | "unknown">("adult");
  const [basis, setBasis] = useState("admin_verified");
  // Round 14 (owner decision D): an `adult` verification needs an approved METHOD and an opaque reference to evidence kept OUTSIDE the system (no document, no date of birth)
  const [method, setMethod] = useState("");
  const [evidenceRef, setEvidenceRef] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ kind: "error" | "success"; text: string } | null>(null);
  const submit = async () => {
    setBusy(true);
    setMsg(null);
    try {
      await trainingDataAdmin.attestAdult({ userId, status, basis, method: status === "adult" ? method : undefined, evidenceRef: evidenceRef.trim() || undefined });
      setMsg({ kind: "success", text: "Đã ghi xác nhận (chỉ thêm, bản mới nhất có hiệu lực)." });
      state.reload();
    } catch (e) {
      setMsg({ kind: "error", text: errMsg(e) });
    } finally {
      setBusy(false);
    }
  };
  return (
    <section className="space-y-3 rounded-xl border border-slate-200 bg-white p-4" aria-label="Xác nhận người trưởng thành">
      <h3 className="text-sm font-bold text-slate-900">Xác nhận độ tuổi của học viên và giáo viên</h3>
      <p className="text-xs text-slate-500">Theo quyết định D (Round 14) việc xác minh người trưởng thành hiện chỉ áp dụng cho giáo viên/nhân viên tham gia thí điểm; tài khoản học viên bị hệ thống từ chối cho đến khi chủ dự án cho phép riêng. Xác minh “trưởng thành” cần phương thức đã duyệt và mã tham chiếu tới bằng chứng lưu ngoài hệ thống (không lưu giấy tờ hay ngày sinh). Ghi “dưới 18” hoặc “chưa rõ” để thu hồi. Mọi bản ghi chỉ được thêm, bản mới nhất có hiệu lực.</p>
      <div className="flex flex-wrap items-center gap-2">
        <Input placeholder="ID tài khoản học viên hoặc giáo viên (UUID)" value={userId} onChange={(e) => setUserId(e.target.value)} aria-label="ID tài khoản" className="max-w-sm font-mono text-xs" />
        <select className={SELECT_CLASS} value={status} onChange={(e) => setStatus(e.target.value as "adult" | "minor" | "unknown")} aria-label="Trạng thái">
          <option value="adult">Trưởng thành</option>
          <option value="minor">Dưới 18</option>
          <option value="unknown">Chưa rõ</option>
        </select>
        <Input placeholder="Căn cứ xác nhận" value={basis} onChange={(e) => setBasis(e.target.value)} aria-label="Căn cứ" className="max-w-[12rem]" />
        {status === "adult" && (
          <>
            <select className={SELECT_CLASS} value={method} onChange={(e) => setMethod(e.target.value)} aria-label="Phương thức xác minh" data-testid="adult-method">
              <option value="">— Phương thức xác minh —</option>
              <option value="staff_hr_record">Hồ sơ nhân sự (giáo viên/nhân viên)</option>
              <option value="registrar_record">Hồ sơ đào tạo có ngày sinh</option>
              <option value="in_person_id_check">Kiểm tra giấy tờ trực tiếp</option>
              <option value="signed_declaration_checked">Cam kết đã ký và được kiểm tra</option>
            </select>
            <Input placeholder="Mã tham chiếu bằng chứng (lưu ngoài hệ thống)" value={evidenceRef} onChange={(e) => setEvidenceRef(e.target.value)} aria-label="Mã tham chiếu bằng chứng" className="max-w-[16rem]" data-testid="adult-evidence-ref" />
          </>
        )}
        <Button size="sm" disabled={busy || !userId.trim() || !basis.trim() || (status === "adult" && (!method || !evidenceRef.trim()))} onClick={submit}>
          Ghi xác nhận
        </Button>
      </div>
      {msg && <Notice kind={msg.kind}>{msg.text}</Notice>}
      <Gate state={state}>
        {(rows) =>
          rows.length === 0 ? (
            <p className="text-xs text-slate-400">Chưa có xác nhận nào: mọi học viên đang ở trạng thái “chưa rõ”.</p>
          ) : (
            <ul className="space-y-0.5 text-xs text-slate-700">
              {rows.map((r) => (
                <li key={r.user_id}>
                  <code>{r.email ?? r.user_id}</code> — {r.status} ({r.basis}{r.method ? ` · ${r.method}` : ""}{r.evidence_ref ? ` · ref ${r.evidence_ref}` : ""}) · {fmtDate(r.at)}
                </li>
              ))}
            </ul>
          )
        }
      </Gate>
    </section>
  );
}

function Retention() {
  const [result, setResult] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const run = async (dry: boolean) => {
    setBusy(true);
    try {
      setResult(JSON.stringify(await trainingDataAdmin.retentionRun(dry)));
    } catch (e) {
      setResult(errMsg(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <section className="space-y-2 rounded-xl border border-slate-200 bg-white p-4" aria-label="Lưu giữ 24 tháng">
      <h3 className="text-sm font-bold text-slate-900">Thời hạn lưu giữ 24 tháng</h3>
      <p className="text-xs text-slate-500">Âm thanh của bản ghi huấn luyện bị xóa thật sau 24 tháng kể từ ngày ghi âm (worker chạy mỗi ngày). Dùng “Chạy thử” để xem trước, không xóa gì.</p>
      <div className="flex gap-2">
        <Button size="sm" variant="outline" disabled={busy} onClick={() => run(true)}>
          Chạy thử (dry run)
        </Button>
      </div>
      {result && <pre className="overflow-x-auto rounded bg-slate-50 p-2 text-[11px] text-slate-700">{result}</pre>}
    </section>
  );
}

export default function ConsentPolicyPage() {
  const load = useCallback(() => trainingDataAdmin.listPolicies(), []);
  const state = useLoad<PolicyRow[]>(load);
  const [open, setOpen] = useState<{ audience: PolicyAudience; version: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ kind: "error" | "success"; text: string } | null>(null);

  const loadProposal = async (audience: PolicyAudience) => {
    setBusy(true);
    setMsg(null);
    try {
      const p = await trainingDataAdmin.createPolicyFromProposal(audience, PROPOSED_VERSION[audience]);
      setMsg({ kind: "success", text: `Đã nạp bản đề xuất ${p.version} (${AUDIENCE_LABEL[audience]}) dưới dạng BẢN NHÁP. Chưa được phê duyệt.` });
      setOpen({ audience, version: p.version });
      state.reload();
    } catch (e) {
      setMsg({ kind: "error", text: errMsg(e) });
    } finally {
      setBusy(false);
    }
  };

  return (
    <AdminTrainingFrame title="Chính sách consent" subtitle="Soạn, xác nhận SHA-256 và phê duyệt chính sách. Văn bản đã phê duyệt không thể sửa; mọi thay đổi trạng thái được ghi nhật ký.">
      <Notice kind="info">
        Bản đề xuất là BẢN NHÁP, CHƯA ĐƯỢC PHÊ DUYỆT và chưa được chuyên gia pháp lý rà soát. Chỉ một Admin thật mới có thể phê duyệt, sau khi rà soát pháp lý/quyền riêng tư và xác nhận kênh yêu cầu xóa dữ liệu.
      </Notice>
      <div className="flex flex-wrap gap-2">
        <Button size="sm" variant="outline" disabled={busy} onClick={() => loadProposal("student")}>
          Nạp bản đề xuất {PROPOSED_VERSION.student} — học viên
        </Button>
        <Button size="sm" variant="outline" disabled={busy} onClick={() => loadProposal("staff")}>
          Nạp bản đề xuất {PROPOSED_VERSION.staff} — giáo viên
        </Button>
      </div>
      {msg && <Notice kind={msg.kind}>{msg.text}</Notice>}
      <Gate state={state}>
        {(rows) =>
          rows.length === 0 ? (
            <p className="text-sm text-slate-500" data-testid="no-policies">Chưa có chính sách nào. Chưa ai có thể đồng ý cho bản ghi được dùng huấn luyện.</p>
          ) : (
            <ul className="divide-y divide-slate-100 rounded-xl border border-slate-200 bg-white" data-testid="policy-list">
              {rows.map((r) => (
                <li key={`${r.audience}/${r.version}`} className="flex flex-wrap items-center justify-between gap-2 px-4 py-2 text-xs">
                  <span>
                    <b>{AUDIENCE_LABEL[r.audience]}</b> · {r.version} · <span className="text-slate-500">{STATUS_LABEL[r.status] ?? r.status}</span>
                    {r.blocked_for_activation && r.status === "draft" ? <span className="ml-2 text-red-600">BLOCKED FOR ACTIVATION</span> : null}
                  </span>
                  <button className="font-medium text-indigo-700 hover:underline" onClick={() => setOpen({ audience: r.audience, version: r.version })}>
                    Xem / xử lý
                  </button>
                </li>
              ))}
            </ul>
          )
        }
      </Gate>
      {open && <PolicyPanel key={`${open.audience}/${open.version}`} audience={open.audience} version={open.version} onChanged={state.reload} />}
      <Attestations />
      <Retention />
    </AdminTrainingFrame>
  );
}
