"use client";

import { useState } from "react";
import { ShieldCheck } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Notice, errMsg, fmtDate, useLoad } from "@/components/training-data/common";
import { trainingDataTeacher } from "@/services/training-data.service";

/**
 * The teacher's OWN consent for recordings made in training tasks (Master 4.2, D10). Separate policy and separate record from any student consent;
 * using AI scoring for your own work is not consent to training. Without an effective consent the backend refuses new task recordings.
 * The policy title/version/text/SHA-256 come from the server. Never pre-checked; two explicit choices; withdrawal always available.
 */
export function StaffConsentCard() {
  const state = useLoad(trainingDataTeacher.staffConsent);
  const [agree, setAgree] = useState(false);
  const [busy, setBusy] = useState(false);
  const [showForm, setShowForm] = useState(false);
  const [msg, setMsg] = useState<{ kind: "error" | "success"; text: string } | null>(null);

  if (state.loading || state.error || !state.data) return null;
  const c = state.data;
  if (c.consent === "none" && !c.policy.approved_for_use) {
    return (
      <Notice kind="info">
        Nhiệm vụ ghi âm cho huấn luyện cần sự đồng ý riêng của giáo viên, nhưng chính sách dành cho giáo viên chưa được phê duyệt nên hiện chưa thể nộp bản ghi.
      </Notice>
    );
  }

  const run = async (fn: () => Promise<unknown>, ok: string) => {
    setBusy(true);
    setMsg(null);
    try {
      await fn();
      setMsg({ kind: "success", text: ok });
      setAgree(false);
      setShowForm(false);
      state.reload();
    } catch (e) {
      setMsg({ kind: "error", text: errMsg(e) });
    } finally {
      setBusy(false);
    }
  };

  const canOffer = c.eligible && c.policy.approved_for_use && !!c.policy.version && !!c.policy.sha256;
  const formVisible = canOffer && (c.consent === "none" || showForm || c.needs_reconfirmation);

  return (
    <section aria-label="Đồng ý của giáo viên" className="mb-4 space-y-3 rounded-2xl border border-slate-200 bg-white p-5">
      <div className="flex items-start gap-2">
        <ShieldCheck className="mt-0.5 h-4 w-4 shrink-0 text-indigo-600" />
        <h4 className="text-sm font-bold text-slate-900">{c.policy.title ?? "Sự đồng ý của giáo viên cho bản ghi nhiệm vụ huấn luyện"}</h4>
      </div>
      {c.consent === "granted" && c.consent_effective && (
        <>
          <p className="text-xs text-slate-600">
            Bạn đã đồng ý lúc {fmtDate(c.consent_at)} (chính sách {c.consent_policy_version}). Bạn có thể nộp bản ghi cho các nhiệm vụ và rút lại bất cứ lúc nào.
          </p>
          <Button size="sm" variant="outline" disabled={busy} onClick={() => run(() => trainingDataTeacher.staffWithdraw(), "Đã rút sự đồng ý. Bạn không thể nộp bản ghi mới cho nhiệm vụ huấn luyện.")}>
            Rút sự đồng ý
          </Button>
        </>
      )}
      {!c.eligible && (
        <Notice kind="info">
          Chỉ tài khoản đã được quản trị viên xác nhận là người trưởng thành mới có thể đồng ý và nộp bản ghi cho nhiệm vụ huấn luyện. Tài khoản của bạn chưa được xác nhận.
        </Notice>
      )}
      {c.needs_reconfirmation && <Notice kind="info">Chính sách đã được cập nhật; sự đồng ý trước đó không còn hiệu lực. Hãy xác nhận lại để tiếp tục nộp bản ghi.</Notice>}
      {c.consent === "withdrawn" && <p className="text-xs text-slate-600">Bạn đã rút sự đồng ý; bạn có thể xem lại chính sách và đồng ý lần nữa nếu muốn.</p>}
      {c.consent === "declined" && <p className="text-xs text-slate-600">Bạn đã chọn không đồng ý; bạn không thể nộp bản ghi cho nhiệm vụ huấn luyện (các chức năng khác không bị ảnh hưởng).</p>}
      {(c.consent === "declined" || c.consent === "withdrawn") && canOffer && !showForm && (
        <button className="text-xs font-medium text-indigo-700 hover:underline" onClick={() => setShowForm(true)}>
          Xem chính sách và đồng ý
        </button>
      )}
      {formVisible && (
        <div className="space-y-2">
          <p className="text-xs text-slate-500">
            Phiên bản <b>{c.policy.version}</b> · SHA-256:{" "}
            <code className="break-all text-[10px]" data-testid="staff-policy-sha256">
              {c.policy.sha256}
            </code>
          </p>
          <div className="max-h-56 overflow-y-auto whitespace-pre-line rounded-lg border border-slate-200 bg-slate-50 p-3 text-xs text-slate-700" data-testid="staff-policy-text" tabIndex={0}>
            {c.policy.text}
          </div>
          <label className="flex items-start gap-2 text-xs text-slate-700">
            <input type="checkbox" checked={agree} onChange={(e) => setAgree(e.target.checked)} className="mt-0.5" />
            Tôi đã đọc toàn bộ chính sách trên và đồng ý cho dùng các bản ghi nhiệm vụ của tôi như mô tả.
          </label>
          <div className="flex flex-wrap items-center gap-2">
            <Button size="sm" disabled={!agree || busy} onClick={() => run(() => trainingDataTeacher.staffGrant(c.policy.version as string, c.policy.sha256 as string), "Đã ghi nhận sự đồng ý của bạn.")}>
              Đồng ý
            </Button>
            {c.consent === "none" && (
              <Button size="sm" variant="outline" disabled={busy} onClick={() => run(() => trainingDataTeacher.staffDecline(), "Đã ghi nhận lựa chọn của bạn.")}>
                Không, cảm ơn
              </Button>
            )}
          </div>
        </div>
      )}
      {msg && <Notice kind={msg.kind}>{msg.text}</Notice>}
    </section>
  );
}
