"use client";

import { useState } from "react";
import { Button } from "@/components/ui/button";
import { useLoad } from "@/components/training-data/common";
import { speakingAiService, isFeatureDisabled } from "@/services/speaking-ai.service";
import { speakingService } from "@/services/speaking.service";

/**
 * Student-controlled sharing of a FREE-TOPIC recording with ONE named teacher of a course the student is enrolled in.
 * Time-limited (max 30 days) and revocable at any time; enrolment alone never gives a teacher access to this audio.
 */
// stable function identity: useLoad re-fetches whenever the function changes
const loadHistory = () => speakingService.getHistory(1, 50);

export default function ShareSpeakingPage() {
  const history = useLoad(loadHistory);
  const teachers = useLoad(speakingAiService.shareTeachers);
  const shares = useLoad(speakingAiService.myShares);
  const [submissionId, setSubmissionId] = useState("");
  const [teacherId, setTeacherId] = useState("");
  const [days, setDays] = useState(7);
  const [msg, setMsg] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const off = [history, teachers, shares].some((s) => s.error && isFeatureDisabled(s.error));
  if (off) return (
    <main className="mx-auto max-w-2xl space-y-2 p-6 text-sm text-slate-600">
      <h1 className="text-lg font-bold text-slate-900">Chia sẻ bài nói</h1>
      <p>Tính năng chia sẻ bài nói chưa được bật.</p>
    </main>
  );

  async function share() {
    if (!submissionId || !teacherId || busy) return;
    setBusy(true); setMsg(null);
    try {
      await speakingAiService.share(submissionId, teacherId, days);
      setMsg("Đã chia sẻ. Bạn có thể thu hồi bất cứ lúc nào.");
      shares.reload();
    } catch (e) {
      setMsg(e instanceof Error ? e.message : "Chia sẻ thất bại.");
    } finally {
      setBusy(false);
    }
  }
  async function revoke(id: string) {
    setBusy(true); setMsg(null);
    try {
      await speakingAiService.revokeShare(id);
      shares.reload();
    } catch (e) {
      setMsg(e instanceof Error ? e.message : "Thu hồi thất bại.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="mx-auto max-w-2xl space-y-4 p-6">
      <h1 className="text-lg font-semibold">Chia sẻ bài luyện nói với giáo viên</h1>
      <p className="text-sm text-slate-600">Chỉ giáo viên bạn chọn mới nghe và chấm lại được bài này, trong thời hạn bạn đặt. Bạn có thể thu hồi bất cứ lúc nào.</p>
      <select aria-label="Bài nói" className="w-full rounded-md border border-slate-300 px-3 py-2 text-sm" value={submissionId} onChange={(e) => setSubmissionId(e.target.value)}>
        <option value="">Chọn bài nói</option>
        {history.data?.items.map((i) => (<option key={i.id} value={i.id}>{i.topic} · {new Date(i.submittedAt).toLocaleDateString("vi-VN")}</option>))}
      </select>
      <select aria-label="Giáo viên" className="w-full rounded-md border border-slate-300 px-3 py-2 text-sm" value={teacherId} onChange={(e) => setTeacherId(e.target.value)}>
        <option value="">Chọn giáo viên (từ khóa học bạn tham gia)</option>
        {teachers.data?.map((t) => (<option key={t.teacherId} value={t.teacherId}>{t.fullName}</option>))}
      </select>
      <label className="flex items-center gap-2 text-sm">Số ngày (1-30)
        <input type="number" min={1} max={30} value={days} onChange={(e) => setDays(Math.min(30, Math.max(1, Number(e.target.value) || 1)))} className="w-20 rounded-md border border-slate-300 px-2 py-1" />
      </label>
      <Button onClick={share} disabled={!submissionId || !teacherId || busy}>Chia sẻ</Button>
      {msg && <p role="status" className="text-sm text-slate-700">{msg}</p>}
      <h2 className="pt-2 text-sm font-semibold">Các chia sẻ của tôi</h2>
      <ul className="space-y-1">
        {shares.data?.map((s) => (
          <li key={s.shareId} className="flex items-center justify-between text-sm">
            <span>{s.submissionId.slice(0, 8)} → {s.teacherId.slice(0, 8)} · {s.state === "active" ? `đến ${new Date(s.expiresAt).toLocaleDateString("vi-VN")}` : s.state === "revoked" ? "đã thu hồi" : "đã hết hạn"}</span>
            {s.state === "active" && <Button size="sm" variant="outline" disabled={busy} onClick={() => revoke(s.shareId)}>Thu hồi</Button>}
          </li>
        ))}
      </ul>
    </main>
  );
}
