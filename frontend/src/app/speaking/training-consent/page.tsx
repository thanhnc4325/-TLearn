"use client";

import { useCallback, useState } from "react";
import Link from "next/link";
import { ArrowLeft, ShieldCheck } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Footer } from "@/components/layout/Footer";
import { Gate, Notice, errMsg, fmtDate, useLoad } from "@/components/training-data/common";
import { RecordingStatus, describeRecording } from "@/features/training-data/TrainingConsentCard";
import { trainingConsent, trainingParticipation } from "@/services/training-data.service";
import type { ConsentHistoryEntry, ConsentRecording, ParticipationStatus, ProgramState } from "@/types/training-data";

function History({ id }: { id: string }) {
  const load = useCallback(() => trainingConsent.history(id), [id]);
  const state = useLoad<ConsentHistoryEntry[]>(load);
  return (
    <Gate state={state}>
      {(rows) => (
        <ul className="space-y-1 text-xs text-slate-600">
          {rows.length === 0 && <li className="text-slate-400">Chưa có lịch sử.</li>}
          {rows.map((h, i) => (
            <li key={i}>
              {fmtDate(h.at)} — {h.consent === "granted" ? "Đồng ý" : h.consent === "declined" ? "Không đồng ý" : "Rút đồng ý"} (chính sách {h.policy_version})
            </li>
          ))}
        </ul>
      )}
    </Gate>
  );
}

function Row({ r, onChanged }: { r: ConsentRecording; onChanged: () => void }) {
  const [open, setOpen] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const d = describeRecording({
    consent: r.consent, consentEffective: r.consent_effective, needsReconfirmation: r.needs_reconfirmation,
    processing: r.processing.state, reasons: r.reasons,
  });

  const withdraw = async () => {
    setBusy(true);
    setErr(null);
    try {
      await trainingConsent.withdraw(r.submission_id);
      setConfirm(false);
      onChanged();
    } catch (e) {
      setErr(errMsg(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <li className="space-y-2 rounded-xl border border-slate-200 bg-white p-4">
      <div>
        <p className="text-sm font-semibold text-slate-900">{r.topic}</p>
        <p className="text-xs text-slate-500">Ghi âm lúc {fmtDate(r.recorded_at)}</p>
      </div>
      <RecordingStatus d={d} />
      <p className="text-xs text-slate-600" data-testid="recording-status-text">{d.text}</p>
      <div className="flex flex-wrap items-center gap-3">
        {r.consent === "granted" && !confirm && (
          <Button size="sm" variant="outline" onClick={() => setConfirm(true)}>
            Rút sự đồng ý
          </Button>
        )}
        <button className="text-xs font-medium text-indigo-700 hover:underline" onClick={() => setOpen((v) => !v)} aria-expanded={open}>
          {open ? "Ẩn lịch sử" : "Xem lịch sử đồng ý"}
        </button>
        {(r.consent === "none" || r.consent === "declined") && r.can_consent && (
          <span className="text-xs text-slate-400">Bạn có thể đồng ý ở phần kết quả của bản ghi sau khi luyện tập.</span>
        )}
        {!d.closed && r.consent !== "withdrawn" && !r.can_consent && r.reasons.includes("recorded_before_policy_approval") && (
          <span className="text-xs text-slate-400">Bản ghi này được tạo trước khi chính sách hiện hành được phê duyệt nên không thể chia sẻ.</span>
        )}
        {!d.closed && r.consent !== "withdrawn" && !r.can_consent && r.reasons.includes("capture_time_untrusted") && (
          <span className="text-xs text-slate-400">Hệ thống chưa xác minh được thời điểm ghi âm của bản ghi này nên bản ghi không được dùng để cải thiện AI.</span>
        )}
        {!d.closed && r.consent !== "withdrawn" && !r.can_consent && r.reasons.includes("adult_not_verified") && (
          <span className="text-xs text-slate-400">Tài khoản chưa được xác nhận là người trưởng thành.</span>
        )}
      </div>
      {confirm && (
        <div role="alertdialog" aria-label="Xác nhận rút sự đồng ý" className="space-y-2 rounded-lg border border-amber-200 bg-amber-50 p-3">
          <p className="text-xs text-amber-900">
            Nếu rút: bản ghi sẽ bị loại khỏi kho dữ liệu và mọi tập dữ liệu mới, và không giáo viên hay quản trị viên nào nghe lại được. Tập
            dữ liệu đã chốt trước đây sẽ được thay bằng phiên bản mới; mô hình đã huấn luyện không bị thu hồi. Việc rút là{" "}
            <b>không thể đảo ngược</b> cho bản ghi này. Kết quả luyện tập của bạn không bị ảnh hưởng.
          </p>
          <div className="flex gap-2">
            <Button size="sm" variant="destructive" disabled={busy} onClick={withdraw}>
              {busy ? "Đang xử lý..." : "Xác nhận rút"}
            </Button>
            <Button size="sm" variant="outline" disabled={busy} onClick={() => setConfirm(false)}>
              Giữ nguyên
            </Button>
          </div>
        </div>
      )}
      {open && <History id={r.submission_id} />}
      {err && <Notice kind="error">{err}</Notice>}
    </li>
  );
}

/** Consent & labeling workflow (2026-12-14): the five states the backend reports (same names for the Teacher programme). */
const STATE_LABEL: Record<ProgramState, string> = {
  NOT_DECIDED: "Chưa quyết định",
  GRANTED: "Đang tham gia",
  DECLINED: "Không tham gia",
  WITHDRAWN: "Đã rút khỏi chương trình",
  RECONSENT_REQUIRED: "Cần xác nhận lại",
};
const STATE_VARIANT: Record<ProgramState, "success" | "warning" | "secondary"> = {
  NOT_DECIDED: "secondary", GRANTED: "success", DECLINED: "secondary", WITHDRAWN: "secondary", RECONSENT_REQUIRED: "warning",
};

/** Standing participation (first-login decision): status, the exact policy text, and the choices. Closing nothing here records anything by itself. */
function ParticipationPanel({ onChanged }: { onChanged: () => void }) {
  const state = useLoad(trainingParticipation.get);
  const [agree, setAgree] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ kind: "error" | "success"; text: string } | null>(null);
  const run = async (fn: () => Promise<ParticipationStatus>, ok: string) => {
    setBusy(true);
    setMsg(null);
    try {
      const r = await fn();
      setMsg({ kind: "success", text: r.withdrawn_recordings ? `${ok} (đã rút ${r.withdrawn_recordings} bản ghi đang xử lý).` : ok });
      setAgree(false);
      setConfirm(false);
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
      {(p: ParticipationStatus) => (
        <section aria-label="Chương trình cải thiện AI" className="space-y-3 rounded-2xl border border-indigo-200 bg-white p-5" data-testid="participation-panel">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-sm font-bold text-slate-900">Chương trình cải thiện AI</h2>
            <Badge variant={STATE_VARIANT[p.state]} data-testid="participation-state" data-state={p.state}>
              {p.state === "NOT_DECIDED" && !p.program_open ? "Chưa cần quyết định" : STATE_LABEL[p.state]}
            </Badge>
          </div>
          {!p.program_open ? (
            <p className="text-xs text-slate-500" data-testid="program-closed">
              Chương trình chưa mở: nội dung đồng ý vẫn đang chờ phê duyệt chính thức, vì vậy hiện chưa thể tham gia và không có bản ghi nào được sử dụng.
              Việc luyện nói và chấm điểm AI không bị ảnh hưởng.
            </p>
          ) : (
            <>
              <p className="text-xs text-slate-600">
                {p.auto_submission_active
                  ? "Khi tham gia, các bản ghi luyện nói hoàn tất sau này của bạn được gửi cho giáo viên review (ẩn danh). "
                  : "Khi tham gia, bạn chọn gửi từng bản ghi đã hoàn tất cho giáo viên review (ẩn danh) ở danh sách bên dưới; hiện không có bản ghi nào được gửi tự động. "}
                Bạn có thể rút bất cứ lúc nào: việc gửi mới dừng ngay.
                {p.decision_at ? ` Quyết định gần nhất: ${fmtDate(p.decision_at)} (chính sách ${p.decision_policy_version}).` : ""}
              </p>
              {p.adult_status !== "adult" && <Notice kind="info">Chỉ tài khoản đã được quản trị viên xác nhận là người trưởng thành mới có thể tham gia.</Notice>}
              <details className="text-xs text-slate-600">
                <summary className="cursor-pointer font-medium text-indigo-700">Xem chính sách đầy đủ (phiên bản {p.policy.version})</summary>
                <p className="mt-1 break-all text-[10px] text-slate-500">SHA-256: {p.policy.sha256}</p>
                <div className="mt-1 max-h-56 overflow-y-auto whitespace-pre-line rounded-lg border border-slate-200 bg-slate-50 p-3">{p.policy.text}</div>
              </details>
              {p.actions.can_join && p.can_participate && (
                <div className="space-y-2">
                  <label className="flex items-start gap-2 text-xs text-slate-700">
                    <input type="checkbox" checked={agree} onChange={(e) => setAgree(e.target.checked)} className="mt-0.5" />
                    Tôi đã đọc toàn bộ chính sách và đồng ý cho các bản ghi sau này của tôi được dùng như mô tả.
                  </label>
                  <div className="flex flex-wrap gap-2">
                    <Button size="sm" disabled={!agree || busy} onClick={() => run(() => trainingParticipation.grant(p.policy.version as string, p.policy.sha256 as string, "settings"), "Đã ghi nhận sự đồng ý của bạn")}>
                      Tôi đồng ý tham gia
                    </Button>
                    {p.actions.can_decline && (
                      <Button size="sm" variant="outline" disabled={busy} onClick={() => run(() => trainingParticipation.decline("settings"), "Đã ghi nhận lựa chọn của bạn")}>
                        Tôi không tham gia lúc này
                      </Button>
                    )}
                  </div>
                </div>
              )}
              {p.actions.can_withdraw && !confirm && (
                <Button size="sm" variant="outline" onClick={() => setConfirm(true)} data-testid="participation-withdraw">
                  Rút khỏi chương trình
                </Button>
              )}
              {confirm && (
                <div role="alertdialog" aria-label="Xác nhận rút khỏi chương trình" className="space-y-2 rounded-lg border border-amber-200 bg-amber-50 p-3">
                  <p className="text-xs text-amber-900">
                    Việc gửi bản ghi mới dừng ngay. Các bản ghi đang được xử lý sẽ bị rút: chúng bị loại khỏi hàng đợi và mọi tập dữ liệu mới, không ai nghe lại được. Tập dữ liệu đã chốt trước đây sẽ
                    được thay bằng phiên bản mới; mô hình đã huấn luyện không bị thu hồi. Kết quả luyện tập của bạn không bị ảnh hưởng.
                  </p>
                  <div className="flex gap-2">
                    <Button size="sm" variant="destructive" disabled={busy} onClick={() => run(trainingParticipation.withdraw, "Đã rút khỏi chương trình")} data-testid="participation-withdraw-confirm">
                      {busy ? "Đang xử lý..." : "Xác nhận rút"}
                    </Button>
                    <Button size="sm" variant="outline" disabled={busy} onClick={() => setConfirm(false)}>
                      Giữ nguyên
                    </Button>
                  </div>
                </div>
              )}
            </>
          )}
          {msg && <Notice kind={msg.kind}>{msg.text}</Notice>}
        </section>
      )}
    </Gate>
  );
}

export default function TrainingConsentPage() {
  const load = useCallback(() => trainingConsent.list(), []);
  const state = useLoad(load);
  return (
    <div className="flex min-h-screen flex-col">
      <div className="flex-1 bg-slate-50">
        <div className="mx-auto max-w-3xl space-y-6 px-4 py-6 sm:px-6">
          <Link href="/speaking/history" className="inline-flex items-center gap-1 text-xs font-medium text-slate-500 hover:text-slate-800">
            <ArrowLeft className="h-3.5 w-3.5" />
            Lịch sử Speaking
          </Link>
          <div className="flex items-start gap-2">
            <ShieldCheck className="mt-1 h-5 w-5 text-indigo-600" />
            <div>
              <h1 className="text-2xl font-bold tracking-tight text-slate-900">Chương trình cải thiện AI</h1>
              <p className="mt-1 text-sm text-slate-500">
                Việc tham gia là tùy chọn và bạn có thể rút bất cứ lúc nào. Không tham gia không ảnh hưởng gì đến việc luyện tập và chấm điểm AI. Bên dưới là từng bản ghi và trạng thái xử lý của nó.
              </p>
            </div>
          </div>
          <ParticipationPanel onChanged={state.reload} />
          <Gate state={state}>
            {(rows) =>
              rows.length === 0 ? (
                <Notice kind="info">Bạn chưa có bản ghi nào hoàn thành.</Notice>
              ) : (
                <ul className="space-y-3">
                  {rows.map((r) => (
                    <Row key={r.submission_id} r={r} onChanged={state.reload} />
                  ))}
                </ul>
              )
            }
          </Gate>
        </div>
      </div>
      <Footer />
    </div>
  );
}
