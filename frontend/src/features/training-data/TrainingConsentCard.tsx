"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { ShieldCheck } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { useLoad } from "@/components/training-data/common";
import { trainingConsent, trainingParticipation } from "@/services/training-data.service";
import type { ConsentProcessingState, ConsentState, ConsentStatus } from "@/types/training-data";

/**
 * Where this recording stands in the AI-improvement programme.
 * Two ways in, both decided by the server: (a) the student's standing participation (first login / settings; automatic submission, OFF unless the owner enables it) or (b) an EXPLICIT consent for this one recording,
 * offered below only when the backend says the recording can be offered (approved policy, verified adult, trusted capture time). The checkbox is never pre-ticked and the exact policy text and hash are shown.
 * The card never says a recording was submitted unless the backend says so, and never reveals who reviews it.
 * It is not shown at all while the programme is closed and the student has decided nothing (owner decision 2026-12-17): there is nothing to do, and "Chưa gửi" next to a
 * result reads as if the recording had not reached the Teacher, which is a different workflow. It comes back by itself when the programme opens or a decision exists.
 */
type Tone = "success" | "warning" | "secondary" | "info" | "outline";

/** Labeling status of ONE recording (where it is), from `processing.state` only. It never says anything about what the student decided. */
const LABELING: Record<ConsentProcessingState, { label: string; tone: Tone; text: string }> = {
  not_shared: { label: "Chưa gửi", tone: "outline", text: "Bản ghi này chưa được gửi để gán nhãn huấn luyện và không được dùng để huấn luyện AI." },
  awaiting_review: { label: "Chờ review", tone: "info", text: "Đã gửi; đang chờ một giáo viên nhận, nghe và kiểm tra. Chưa được dùng để huấn luyện." },
  under_teacher_review: { label: "Đang review", tone: "info", text: "Một giáo viên đang nghe và kiểm tra bản ghi này. Chưa được dùng để huấn luyện." },
  teacher_reviewed: {
    label: "Chờ Admin",
    tone: "info",
    text: "Giáo viên đã kiểm tra; quản trị viên đang xem xét và quyết định có đưa vào dữ liệu huấn luyện hay không.",
  },
  approved_for_training: { label: "Đã duyệt", tone: "success", text: "Bản ghi nằm trong kho dữ liệu được duyệt và có thể được đưa vào tập dữ liệu huấn luyện." },
  not_used: { label: "Không sử dụng", tone: "secondary", text: "Bản ghi đã được xem xét nhưng không được dùng để huấn luyện." },
  audio_deleted: {
    label: "Đã xóa âm thanh",
    tone: "secondary",
    text: "Âm thanh của bản ghi đã được xóa (hết thời hạn lưu giữ 24 tháng hoặc theo yêu cầu xóa). Bản ghi không còn được dùng.",
  },
  withdrawn_removed: { label: "Đã gỡ khỏi quy trình", tone: "secondary", text: "Bản ghi bị loại khỏi kho dữ liệu và không còn ai nghe được." },
  withdrawn_pending_dataset_replacement: {
    label: "Đã gỡ, đang thay tập dữ liệu",
    tone: "warning",
    text: "Bản ghi không còn ai nghe được và bị loại khỏi mọi tập dữ liệu mới. Tập dữ liệu đã chốt trước đó có chứa bản ghi sẽ được thay bằng phiên bản mới trước lần huấn luyện kế tiếp; mô hình đã huấn luyện trước đây không được thu hồi.",
  },
};

const UNKNOWN = { label: "Chưa xác định", tone: "outline" as Tone };

/**
 * The two SEPARATE things a student is told about a recording: what they decided (`consent`) and where the recording is (`labeling`).
 * Consent comes only from the recorded decision the backend returns, never from the labeling state: `not_shared` is not a refusal.
 * The programme is closed when the backend reports `policy_not_approved`. Anything the backend does not settle is shown as "Chưa xác định", never guessed.
 */
export function describeRecording(r: {
  consent: ConsentState;
  consentEffective: boolean;
  needsReconfirmation: boolean;
  processing: ConsentProcessingState;
  reasons: string[];
}): { closed: boolean; consent: { label: string; tone: Tone }; labeling: { label: string; tone: Tone }; text: string } {
  const closed = r.reasons.includes("policy_not_approved");
  const notShared = r.processing === "not_shared";
  let consent: { label: string; tone: Tone } = UNKNOWN;
  if (r.consent === "declined") consent = { label: "Bạn đã chọn không gửi", tone: "secondary" };
  else if (r.consent === "withdrawn") consent = { label: "Đã rút", tone: "secondary" };
  else if (r.consent === "granted" && r.consentEffective) consent = { label: "Đã đồng ý", tone: "success" };
  else if (r.consent === "granted" && r.needsReconfirmation) consent = { label: "Cần xác nhận lại", tone: "warning" };
  else if (r.consent === "none" && notShared) consent = { label: closed ? "Chưa cần quyết định" : "Chưa quyết định", tone: "outline" };

  const l = LABELING[r.processing];
  if (!l) return { closed, consent, labeling: UNKNOWN, text: "Chưa xác định được bản ghi đang ở bước nào." };
  const labeling = { label: notShared && closed ? "Chưa gửi: chương trình chưa mở" : l.label, tone: l.tone };
  const text = notShared && closed && r.consent === "none" ? `Bạn chưa từ chối và không cần làm gì. ${l.text}` : l.text;
  return { closed, consent, labeling, text };
}

/** The same two labelled lines on the result card and on the management page. */
export function RecordingStatus({ d }: { d: ReturnType<typeof describeRecording> }) {
  return (
    <dl className="space-y-1.5 text-xs">
      <div className="flex flex-wrap items-center gap-2">
        <dt className="text-slate-500">Đồng ý cho bản ghi này:</dt>
        <dd>
          <Badge variant={d.consent.tone} data-testid="recording-consent">{d.consent.label}</Badge>
        </dd>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <dt className="text-slate-500">Gửi gán nhãn:</dt>
        <dd>
          <Badge variant={d.labeling.tone} data-testid="submission-status">{d.labeling.label}</Badge>
        </dd>
      </div>
    </dl>
  );
}

const REASON: Record<string, string> = {
  policy_not_approved: "Chính sách gửi bản ghi cho giáo viên chưa được quản trị viên phê duyệt, nên hiện chưa thể gửi.",
  service_consent_not_effective: "Bạn chưa có sự đồng ý xử lý dữ liệu dịch vụ còn hiệu lực.",
  ai_training_consent_not_effective: "Bạn chưa đồng ý (hoặc đã rút đồng ý) cho huấn luyện AI, nên bản ghi không được gửi. Điểm luyện nói của bạn không bị ảnh hưởng.",
  adult_not_verified: "Tài khoản của bạn chưa được quản trị viên xác nhận là người trưởng thành, nên chưa thể gửi bản ghi này.",
  capture_time_untrusted: "Hệ thống chưa xác minh được thời điểm thu âm của bản ghi này (chỉ bản ghi thu theo phiên có kiểm tra mới đủ điều kiện).",
  recorded_before_policy_approval: "Bản ghi này được tạo trước khi chính sách hiện hành được phê duyệt nên không thể gửi.",
  recording_not_ready: "Bản ghi chưa được chấm xong.",
  already_withdrawn: "Bạn đã rút lại sự đồng ý cho bản ghi này; không thể gửi lại.",
  audio_deleted: "Âm thanh của bản ghi này đã được xóa.",
  not_a_student: "Chỉ học viên mới có thể gửi bản ghi của mình.",
};

/** The explicit, per-recording choice. Nothing is pre-selected; the student sees the exact policy (version + SHA-256) she is acknowledging. */
function PerRecordingConsent({ c, onChanged }: { c: ConsentStatus; onChanged: () => void }) {
  const [ack, setAck] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const act = async (fn: () => Promise<unknown>) => {
    setBusy(true);
    setErr(null);
    try {
      await fn();
      onChanged();
    } catch {
      setErr("Chưa thực hiện được. Kết quả luyện nói của bạn không bị ảnh hưởng; vui lòng thử lại sau.");
    } finally {
      setBusy(false);
    }
  };
  if (!c.eligibility.can_consent) {
    return (
      <div className="space-y-1 rounded-xl bg-slate-50 p-3 text-xs text-slate-600" data-testid="per-recording-unavailable">
        <p className="font-medium text-slate-700">Bản ghi này chưa thể gửi cho giáo viên review.</p>
        <ul className="list-disc pl-4">
          {c.eligibility.reasons.map((r) => (
            <li key={r} data-reason={r}>{REASON[r] ?? "Chưa đủ điều kiện."}</li>
          ))}
        </ul>
      </div>
    );
  }
  return (
    <div className="space-y-3 rounded-xl border border-indigo-100 bg-indigo-50/40 p-3" data-testid="per-recording-consent">
      <p className="text-sm font-semibold text-slate-900">Gửi bản ghi này để giáo viên review (tùy chọn)</p>
      <p className="text-xs text-slate-600" data-testid="per-recording-purpose">
        <b>Mục đích:</b> gửi MỘT bản ghi này cho giáo viên review. Nếu bạn không chọn, điểm số và lịch sử luyện nói của bạn không thay đổi và không có gì được gửi.
      </p>
      <p className="text-xs text-slate-600">
        Việc dùng bản ghi để huấn luyện AI là một mục đích RIÊNG: cần sự đồng ý “huấn luyện AI” riêng của bạn, hai giáo viên khác nhau review độc lập và quản trị viên phê duyệt.
        Gửi cho giáo viên review không có nghĩa là đồng ý huấn luyện AI.
      </p>
      <p className="break-all font-mono text-[10px] text-slate-500" data-testid="per-recording-policy-id">Chính sách {c.policy.version} · SHA-256 {c.policy.sha256}</p>
      <details className="rounded-lg border border-slate-200 bg-white p-2 text-xs text-slate-700">
        <summary className="cursor-pointer font-medium">Đọc chính sách {c.policy.version} — {c.policy.title}</summary>
        <pre className="mt-2 max-h-64 overflow-auto whitespace-pre-wrap font-sans" data-testid="per-recording-policy-text">{c.policy.text}</pre>
        <p className="mt-2 break-all font-mono text-[10px] text-slate-500">SHA-256: {c.policy.sha256}</p>
      </details>
      <label className="flex items-start gap-2 text-xs text-slate-800">
        <input type="checkbox" className="mt-0.5" checked={ack} onChange={(e) => setAck(e.target.checked)} data-testid="per-recording-ack" />
        <span>Tôi đã đọc chính sách phiên bản {c.policy.version} và đồng ý gửi RIÊNG bản ghi này cho giáo viên review (mục đích: review của giáo viên) theo chính sách đó.</span>
      </label>
      {err && <p className="text-xs text-red-600" role="alert" data-testid="per-recording-error">{err}</p>}
      <div className="flex flex-wrap gap-2">
        <Button size="sm" disabled={!ack || busy} data-testid="per-recording-submit"
          onClick={() => act(() => trainingConsent.grant(c.submission_id, c.policy.version as string, c.policy.sha256 as string))}>
          Gửi cho giáo viên review
        </Button>
        <Button size="sm" variant="outline" disabled={busy} data-testid="per-recording-decline" onClick={() => act(() => trainingConsent.decline(c.submission_id))}>
          Không, cảm ơn
        </Button>
      </div>
    </div>
  );
}

export function TrainingConsentCard({ submissionId }: { submissionId: string }) {
  const load = useCallback(async () => ({ c: await trainingConsent.get(submissionId), p: await trainingParticipation.get().catch(() => null) }), [submissionId]);
  const state = useLoad(load);
  const polls = useRef(0);
  const { reload } = state;
  const stillNotShared = !!state.data && state.data.p?.effective === true && state.data.c.processing.state === "not_shared";
  // The backend hands the recording to review right AFTER the result is committed: re-ask a few times (every 3 s) before saying "not sent".
  useEffect(() => {
    if (!stillNotShared || polls.current >= 4) return;
    const t = setTimeout(() => {
      polls.current += 1;
      reload();
    }, 3000);
    return () => clearTimeout(t);
  }, [stillNotShared, reload, state.data]);
  if (state.loading || state.error || !state.data) return null; // feature off / not allowed: say nothing
  const { c, p } = state.data;
  if (!c.eligible) return null; // not scored yet: nothing to say about sharing
  const d = describeRecording({
    consent: c.consent, consentEffective: c.consent_effective, needsReconfirmation: c.needs_reconfirmation,
    processing: c.processing.state, reasons: c.eligibility.reasons,
  });
  if (d.closed && c.consent === "none" && c.processing.state === "not_shared" && (!p || p.state === "NOT_DECIDED")) return null;
  const participating = !!p?.effective;
  return (
    <section aria-label="Trạng thái chia sẻ dữ liệu" className="space-y-2 rounded-2xl border border-slate-200 bg-white p-4" data-testid="submission-status-card">
      <h4 className="flex items-center gap-2 text-sm font-bold text-slate-900">
        <ShieldCheck className="h-4 w-4 text-indigo-600" />
        Bản ghi này và việc cải thiện AI
      </h4>
      <RecordingStatus d={d} />
      <p className="text-xs text-slate-600" data-testid="recording-status-text">{d.text}</p>
      {/* While the programme is closed there is nothing to choose or to fix, so no choice and no list of other missing conditions is shown. */}
      {c.processing.state === "not_shared" && c.consent !== "declined" && !d.closed && (
        <PerRecordingConsent c={c} onChanged={reload} />
      )}
      {c.processing.state === "not_shared" && c.consent === "declined" && (
        <p className="text-xs text-slate-600" data-testid="per-recording-declined">Bạn đã chọn không gửi bản ghi này. Kết quả luyện nói của bạn không bị ảnh hưởng.</p>
      )}
      {c.processing.state === "not_shared" && participating && (
        <p className="text-xs text-slate-600">
          Bạn đang tham gia nhưng bản ghi này chưa được gửi (có thể bản ghi chưa đủ điều kiện). Kết quả luyện nói của bạn không bị ảnh hưởng.
        </p>
      )}
      <p className="text-xs text-slate-500">
        Quản lý lựa chọn tham gia, xem chính sách hoặc rút lại tại{" "}
        <Link href="/speaking/training-consent" className="font-medium text-indigo-700 hover:underline">trang cài đặt dữ liệu</Link>.
      </p>
    </section>
  );
}
