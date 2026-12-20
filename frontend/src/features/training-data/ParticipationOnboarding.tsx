"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { Button } from "@/components/ui/button";
import { Notice, errMsg } from "@/components/training-data/common";
import { isFeatureDisabled, trainingParticipation } from "@/services/training-data.service";
import { useAuthStore } from "@/stores/useAuthStore";
import type { ParticipationStatus } from "@/types/training-data";

const SESSION_KEY = "tlearn_participation_later";

/** What the data is used for, in plain language (the approved policy text below is the authoritative version). */
export const PARTICIPATION_POINTS = [
  "Mục đích: dùng dữ liệu luyện nói để đánh giá và cải thiện hệ thống chấm điểm AI.",
  "Âm thanh bản ghi của bạn có thể được giáo viên nghe và review (giáo viên không thấy tên hay e-mail của bạn).",
  "Dữ liệu gồm transcript nhận dạng giọng nói (Vosk) và transcript đã được giáo viên xác minh, chủ đề, câu tham chiếu, mức CEFR và các thông tin cần thiết.",
  "Kết quả chấm điểm của AI, nhãn và nhận xét của giáo viên cũng được lưu cùng bản ghi.",
  "Chỉ mẫu đủ điều kiện và được Admin duyệt mới được dùng để huấn luyện hoặc đánh giá AI.",
  "Thời hạn lưu giữ tối đa 24 tháng kể từ ngày ghi âm; bạn có thể rút lại sự đồng ý bất cứ lúc nào và yêu cầu xóa dữ liệu qua kênh nêu trong chính sách.",
  "Từ chối không ảnh hưởng gì đến việc luyện nói và chấm điểm AI của bạn.",
];

/**
 * First-login STUDENT consent dialog (standing participation). Shown only when the server says it is due: a policy is approved and the student has never answered, or answered under an older version.
 * Two explicit choices, never pre-selected; closing the dialog records NOTHING (it only hides it for this browser session). The backend re-checks the policy version + SHA-256 and the adult attestation.
 */
export function ParticipationOnboarding() {
  const user = useAuthStore((s) => s.user);
  const [st, setSt] = useState<ParticipationStatus | null>(null);
  const [agree, setAgree] = useState(false);
  const [busy, setBusy] = useState(false);
  const [laterFor, setLaterFor] = useState<string | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const isStudent = user?.role === "student";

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

  let storedLater = false;
  try {
    storedLater = typeof window !== "undefined" && !!user?.id && sessionStorage.getItem(SESSION_KEY) === user.id; // reached only after the client-side fetch: no SSR mismatch
  } catch {
    /* storage blocked: the dialog simply stays available */
  }
  const later = storedLater || (!!user?.id && laterFor === user.id);
  if (!isStudent || !st || !st.show_onboarding || later) return null;
  const canJoin = st.can_participate && !!st.policy.version && !!st.policy.sha256;

  const run = async (fn: () => Promise<ParticipationStatus>) => {
    setBusy(true);
    setMsg(null);
    try {
      setSt(await fn());
    } catch (e) {
      setMsg(errMsg(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="fixed inset-0 z-[60] flex items-center justify-center bg-slate-900/60 p-4" role="dialog" aria-modal="true" aria-labelledby="participation-title" data-testid="participation-dialog">
      <div className="max-h-[92vh] w-full max-w-2xl space-y-4 overflow-y-auto rounded-2xl bg-white p-5 shadow-xl sm:p-6">
        <h2 id="participation-title" className="text-lg font-bold text-slate-900">
          {st.needs_reconfirmation ? "Chính sách đã được cập nhật — bạn có muốn tiếp tục tham gia?" : "Bạn có muốn giúp cải thiện AI chấm nói?"}
        </h2>
        <ul className="list-disc space-y-1 pl-5 text-xs text-slate-700">
          {PARTICIPATION_POINTS.map((p) => (
            <li key={p}>{p}</li>
          ))}
        </ul>
        {!st.can_participate && st.reasons.includes("adult_not_verified") && (
          <Notice kind="info">Chỉ tài khoản đã được quản trị viên xác nhận là người trưởng thành mới có thể tham gia. Tài khoản của bạn chưa được xác nhận, vì vậy bạn chỉ có thể chọn “Không chấp nhận” — việc luyện nói và chấm điểm không bị ảnh hưởng.</Notice>
        )}
        <p className="text-xs text-slate-500">
          Phiên bản chính sách <b>{st.policy.version}</b> · SHA-256:{" "}
          <code className="break-all text-[10px]" data-testid="participation-sha256">{st.policy.sha256}</code>
        </p>
        <div className="max-h-52 overflow-y-auto whitespace-pre-line rounded-lg border border-slate-200 bg-slate-50 p-3 text-xs text-slate-700" data-testid="participation-policy-text" tabIndex={0}>
          {st.policy.text}
        </div>
        <p className="text-xs">
          <Link href="/speaking/training-consent" className="font-medium text-indigo-700 hover:underline">Xem trang cài đặt dữ liệu & rút lại sự đồng ý</Link>
        </p>
        {canJoin && (
          <label className="flex items-start gap-2 text-xs text-slate-700">
            <input type="checkbox" checked={agree} onChange={(e) => setAgree(e.target.checked)} className="mt-0.5" data-testid="participation-agree" />
            Tôi đã đọc toàn bộ chính sách trên và đồng ý cho các bản ghi luyện nói sau này của tôi được dùng như mô tả.
          </label>
        )}
        <div className="flex flex-wrap items-center gap-2">
          <Button size="sm" disabled={!canJoin || !agree || busy} onClick={() => run(() => trainingParticipation.grant(st.policy.version as string, st.policy.sha256 as string, "first_login"))} data-testid="participation-accept">
            Chấp nhận tham gia
          </Button>
          <Button size="sm" variant="outline" disabled={busy} onClick={() => run(() => trainingParticipation.decline("first_login"))} data-testid="participation-decline">
            Không chấp nhận
          </Button>
          <button
            type="button"
            className="ml-auto text-[11px] text-slate-400 hover:underline"
            onClick={() => {
              try {
                sessionStorage.setItem(SESSION_KEY, user?.id ?? "");
              } catch {
                /* ignore */
              }
              setLaterFor(user?.id ?? null);
            }}
            data-testid="participation-later"
          >
            Để sau (chưa quyết định)
          </button>
        </div>
        {msg && <Notice kind="error">{msg}</Notice>}
      </div>
    </div>
  );
}
