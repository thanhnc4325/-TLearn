"use client";

import { useEffect, useRef, useState, type ReactNode } from "react";
import { Tags } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Notice, errMsg, fmtDate, useLoad } from "@/components/training-data/common";
import { isFeatureDisabled, trainingDataTeacher } from "@/services/training-data.service";
import type { LabelingConsentStatus } from "@/types/training-data";

/**
 * E2E (2026-12-09): the Teacher's ONE-TIME participation consent for the AI data-labelling programme.
 * The backend is the only authority (GET/PUT/DELETE /teacher/training-data/labeling-consent): nothing is kept in browser storage, so a refresh or a new
 * sign-in shows the modal again ONLY if the server says so (`should_prompt`). The title, text, version and SHA-256 come from the server and are sent back
 * unchanged, so the recorded consent is for exactly the text that was shown. Without an effective consent the backend shows no student recording at all;
 * this component only explains that state, it does not enforce it.
 */
const loadStatus = () => trainingDataTeacher.labelingConsent();

export function useLabelingConsent() {
  return useLoad(loadStatus);
}

function ConsentModal({ status, busy, onAgree, onDecline, error }: {
  status: LabelingConsentStatus; busy: boolean; onAgree: () => void; onDecline: () => void; error: string | null;
}) {
  const dialog = useRef<HTMLDivElement>(null);   // focus the dialog itself, not either answer (2026-12-14: no nudging)
  useEffect(() => dialog.current?.focus(), []);
  const d = status.document;
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-4" data-testid="labeling-consent-modal">
      <div ref={dialog} tabIndex={-1} role="dialog" aria-modal="true" aria-labelledby="labeling-consent-title" className="w-full max-w-lg space-y-4 rounded-2xl bg-white p-6 shadow-xl">
        <div className="flex items-start gap-2">
          <Tags className="mt-0.5 h-5 w-5 shrink-0 text-indigo-600" />
          <h2 id="labeling-consent-title" className="text-base font-bold text-slate-900">{d.title}</h2>
        </div>
        {status.needs_reconfirmation && <Notice kind="info">Nội dung chương trình đã được cập nhật; vui lòng xác nhận lại.</Notice>}
        <div className="max-h-[50vh] overflow-y-auto whitespace-pre-line text-sm leading-relaxed text-slate-700" data-testid="labeling-consent-text" tabIndex={0}>
          {d.body}
        </div>
        <p className="text-[11px] text-slate-400">Phiên bản {d.version} · SHA-256 <code className="break-all">{d.sha256.slice(0, 16)}…</code></p>
        {error && <Notice kind="error">{error}</Notice>}
        <div className="flex flex-wrap justify-end gap-2">
          <Button variant="outline" disabled={busy} onClick={onDecline} data-testid="labeling-decline">Tôi không tham gia lúc này</Button>
          <Button variant="outline" disabled={busy} onClick={onAgree} data-testid="labeling-agree">{busy ? "Đang lưu..." : "Tôi đồng ý tham gia"}</Button>
        </div>
      </div>
    </div>
  );
}

/** Renders `children` only while the consent is effective; otherwise the programme introduction (and the modal when the server asks for it). */
export function LabelingConsentGate({ children, compact = false }: { children: (s: LabelingConsentStatus) => ReactNode; compact?: boolean }) {
  const state = useLabelingConsent();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [reopen, setReopen] = useState(false);

  if (state.loading) return <p className="text-xs text-slate-400">Đang kiểm tra trạng thái tham gia chương trình...</p>;
  if (isFeatureDisabled(state.error)) return <Notice kind="info">Phần dữ liệu huấn luyện AI đang tắt trên máy chủ. Việc chấm bài Speaking không bị ảnh hưởng.</Notice>;
  if (state.error || !state.data) return <Notice kind="error">{errMsg(state.error)}</Notice>;
  const s = state.data;
  if (!s.ready) {
    return (
      <Notice kind="info">
        Chương trình gán nhãn dữ liệu AI chưa được bật trên máy chủ (thiếu cập nhật cơ sở dữ liệu đã được phê duyệt). Hiện chưa có bản ghi học viên nào để review.
      </Notice>
    );
  }

  const act = async (fn: () => Promise<unknown>) => {
    setBusy(true);
    setError(null);
    try {
      await fn();
      setReopen(false);
      state.reload();
    } catch (e) {
      setError(errMsg(e));
    } finally {
      setBusy(false);
    }
  };
  const agree = () => act(() => trainingDataTeacher.labelingGrant(s.document.version, s.document.sha256));
  const modal = (s.should_prompt || reopen) && !s.consent_effective && (
    <ConsentModal status={s} busy={busy} error={error} onAgree={agree} onDecline={() => (s.consent === "declined" || s.consent === "withdrawn" ? setReopen(false) : act(() => trainingDataTeacher.labelingDecline()))} />
  );

  if (s.consent_effective) {
    return (
      <>
        {children(s)}
        {!compact && (
          <div className="mt-4 flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-200 bg-slate-50 px-4 py-3 text-xs text-slate-600" data-testid="labeling-consent-footer">
            <span>Bạn đã đồng ý tham gia chương trình gán nhãn lúc {fmtDate(s.consent_at)} (phiên bản {s.consent_version}).</span>
            <Button size="sm" variant="outline" disabled={busy}
              onClick={() => window.confirm("Rút khỏi chương trình? Bạn sẽ không nhận thêm bản ghi mới; các bản ghi bạn đang nhận sẽ được trả lại hàng đợi.") && act(() => trainingDataTeacher.labelingWithdraw())}>
              Rút khỏi chương trình
            </Button>
          </div>
        )}
        {error && <Notice kind="error">{error}</Notice>}
      </>
    );
  }

  return (
    <>
      {modal}
      <section className="space-y-2 rounded-xl border border-slate-200 bg-white p-5" data-testid="labeling-intro">
        <h3 className="text-sm font-bold text-slate-900">Chương trình gán nhãn dữ liệu AI</h3>
        <p className="text-xs text-slate-600">
          Giáo viên tham gia nghe các bản ghi Speaking đủ điều kiện (đã được Học viên đồng ý và ẩn danh), sửa phiên âm, chấm điểm theo rubric và gửi kết quả cho Admin kiểm duyệt.
          Việc tham gia là tự nguyện.
        </p>
        {s.consent === "declined" && <p className="text-xs text-slate-600">Bạn đã chọn không tham gia. Bạn sẽ không thấy bản ghi học viên và không thể nhận nhiệm vụ review.</p>}
        {s.consent === "withdrawn" && <p className="text-xs text-slate-600">Bạn đã rút khỏi chương trình. Lịch sử của bạn vẫn được lưu; bạn không nhận thêm bản ghi mới.</p>}
        {!s.should_prompt && (
          <Button size="sm" disabled={busy} onClick={() => setReopen(true)} data-testid="labeling-open">Tham gia chương trình</Button>
        )}
        {error && !modal && <Notice kind="error">{error}</Notice>}
      </section>
    </>
  );
}
