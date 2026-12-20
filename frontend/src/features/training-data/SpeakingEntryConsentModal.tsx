"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { Button } from "@/components/ui/button";
import { Notice, errMsg } from "@/components/training-data/common";
import { isFeatureDisabled, trainingParticipation } from "@/services/training-data.service";
import { useAuthStore } from "@/stores/useAuthStore";
import type { ParticipationStatus } from "@/types/training-data";
import { PARTICIPATION_POINTS } from "./ParticipationOnboarding";

export const PROGRAM_TITLE = "Tham gia chương trình cải thiện AI TLearn";
export const JOINED_MESSAGE = "Bạn đã đăng ký tham gia chương trình cải thiện AI TLearn.";

/**
 * Consent & labeling workflow (2026-12-14): the Student dialog on the FIRST entry to Speaking.
 *
 * The backend is the only authority (`show_speaking_entry_prompt`): it is due only while an APPROVED student policy exists (a draft text never opens the
 * programme), only for an account an Admin verified as adult, and never again once a decision exists (except a grant under an older text).
 * Two explicit, equal buttons; nothing is pre-selected; there is no "remember" in the browser. The decision is stored by the backend with the exact policy
 * version + SHA-256 that is shown here, a timestamp, the source `student_speaking_entry` and an append-only audit event.
 * "Tôi không tham gia lúc này" never limits Speaking Practice or AI scoring.
 */
export function SpeakingEntryConsentModal({ onDecided }: { onDecided?: (st: ParticipationStatus, joined: boolean) => void }) {
  const user = useAuthStore((s) => s.user);
  const isStudent = user?.role === "student";
  const [st, setSt] = useState<ParticipationStatus | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const dialog = useRef<HTMLDivElement>(null);   // focus goes to the dialog itself, not to either answer (no nudging)

  useEffect(() => {
    if (!isStudent) return;
    let alive = true;
    trainingParticipation
      .get()
      .then((s) => alive && setSt(s))
      .catch((e) => {
        if (!isFeatureDisabled(e)) console.warn("participation status unavailable");
      });
    return () => {
      alive = false;
    };
  }, [isStudent, user?.id]);

  const open = !!(isStudent && st && st.show_speaking_entry_prompt && st.policy.version && st.policy.sha256);
  useEffect(() => {
    if (open) dialog.current?.focus();
  }, [open]);
  if (!open || !st) return null;

  const decide = async (join: boolean) => {
    setBusy(true);
    setError(null);
    try {
      const next = join
        ? await trainingParticipation.grant(st.policy.version as string, st.policy.sha256 as string, "student_speaking_entry")
        : await trainingParticipation.decline("student_speaking_entry");
      setSt(next);
      onDecided?.(next, join);
    } catch (e) {
      setError(errMsg(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="fixed inset-0 z-[60] flex items-center justify-center bg-slate-900/60 p-4" data-testid="speaking-entry-consent">
      <div ref={dialog} tabIndex={-1} role="dialog" aria-modal="true" aria-labelledby="speaking-entry-consent-title" aria-describedby="speaking-entry-consent-points"
        className="max-h-[92vh] w-full max-w-2xl space-y-4 overflow-y-auto rounded-2xl bg-white p-5 shadow-xl sm:p-6">
        <h2 id="speaking-entry-consent-title" className="text-lg font-bold text-slate-900">{PROGRAM_TITLE}</h2>
        {st.state === "RECONSENT_REQUIRED" && <Notice kind="info">Nội dung chương trình đã được cập nhật. Vui lòng cho biết bạn có muốn tiếp tục tham gia hay không.</Notice>}
        <ul id="speaking-entry-consent-points" className="list-disc space-y-1 pl-5 text-xs text-slate-700">
          {PARTICIPATION_POINTS.map((p) => (
            <li key={p}>{p}</li>
          ))}
          <li>
            {st.auto_submission_active
              ? "Khi tham gia, các bản ghi luyện nói hoàn tất sau này của bạn sẽ được gửi cho giáo viên review (ẩn danh)."
              : "Khi tham gia, bạn có thể chọn gửi từng bản ghi luyện nói đã hoàn tất cho giáo viên review (ẩn danh) trong mục “Chương trình cải thiện AI”. Hiện chưa có bản ghi nào được gửi tự động."}
          </li>
        </ul>
        <details className="text-xs text-slate-600">
          <summary className="cursor-pointer font-medium text-indigo-700">Xem toàn văn chính sách (phiên bản {st.policy.version})</summary>
          <p className="mt-1 break-all text-[10px] text-slate-500" data-testid="speaking-entry-consent-sha256">SHA-256: {st.policy.sha256}</p>
          <div className="mt-1 max-h-56 overflow-y-auto whitespace-pre-line rounded-lg border border-slate-200 bg-slate-50 p-3" tabIndex={0} data-testid="speaking-entry-consent-text">
            {st.policy.text}
          </div>
        </details>
        <p className="text-[11px] text-slate-500">
          Bạn có thể thay đổi quyết định bất cứ lúc nào trong mục{" "}
          <Link href="/speaking/training-consent" className="font-medium text-indigo-700 hover:underline">Chương trình cải thiện AI</Link>.
        </p>
        {error && <Notice kind="error">{error}</Notice>}
        <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
          <Button variant="outline" disabled={busy} onClick={() => decide(false)} data-testid="speaking-entry-decline">
            Tôi không tham gia lúc này
          </Button>
          <Button variant="outline" disabled={busy} onClick={() => decide(true)} data-testid="speaking-entry-agree">
            {busy ? "Đang lưu..." : "Tôi đồng ý tham gia"}
          </Button>
        </div>
      </div>
    </div>
  );
}
