"use client";

import { REASON_LABEL } from "@/features/training-data/eligibility-labels";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { AdminTrainingFrame } from "@/components/training-data/AdminTrainingFrame";
import { Gate, Notice, errMsg, fmtDate, useLoad } from "@/components/training-data/common";
import { trainingDataAdmin } from "@/services/training-data.service";
import type { ConsentStateCounts, ProgramState, SubmissionEligibility, UserConsentDetail } from "@/types/training-data";

/**
 * Consent & labeling workflow (2026-12-14): centralized participation status (Student and Teacher side by side, never merged) and the Owner/Admin
 * diagnostics of the labeling pipeline. READ-ONLY: nothing on this page changes a consent, a flag, a sample or a queue.
 */
const STATES: ProgramState[] = ["NOT_DECIDED", "GRANTED", "DECLINED", "WITHDRAWN", "RECONSENT_REQUIRED"];
const STATE_LABEL: Record<ProgramState, string> = {
  NOT_DECIDED: "Chưa quyết định", GRANTED: "Đang tham gia", DECLINED: "Không tham gia", WITHDRAWN: "Đã rút", RECONSENT_REQUIRED: "Cần xác nhận lại",
};

function Counts({ title, counts }: { title: string; counts: ConsentStateCounts }) {
  return (
    <div className="space-y-1">
      <h3 className="text-xs font-bold text-slate-800">{title}</h3>
      <table className="w-full text-xs">
        <tbody>
          {STATES.map((s) => (
            <tr key={s} className="border-t border-slate-100">
              <td className="py-1 text-slate-600">{STATE_LABEL[s]}</td>
              <td className="py-1 text-right font-semibold text-slate-900" data-testid={`count-${title}-${s}`}>{counts[s]}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function UserLookup() {
  const [id, setId] = useState("");
  const [data, setData] = useState<UserConsentDetail | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const look = async () => {
    setErr(null);
    setData(null);
    try {
      setData(await trainingDataAdmin.consentUser(id.trim()));
    } catch (e) {
      setErr(errMsg(e));
    }
  };
  const view = data?.student ?? data?.teacher ?? null;
  return (
    <section className="space-y-2 rounded-xl border border-slate-200 bg-white p-5">
      <h2 className="text-sm font-bold text-slate-900">Tra cứu một tài khoản (theo ID)</h2>
      <div className="flex gap-2">
        <Input aria-label="ID tài khoản" placeholder="UUID tài khoản" value={id} onChange={(e) => setId(e.target.value)} className="h-8 text-xs" />
        <Button size="sm" disabled={!id.trim()} onClick={look}>Xem</Button>
      </div>
      {err && <Notice kind="error">{err}</Notice>}
      {data && (
        <div className="space-y-2 text-xs text-slate-700">
          <p>Vai trò: <b>{data.role}</b>{view ? <> · {view.program}: <b>{STATE_LABEL[view.state]}</b> (hiệu lực: {view.effective ? "có" : "không"}; phiên bản hiện hành {view.current_version ?? "—"})</> : " · không áp dụng chương trình nào"}</p>
          <h3 className="font-semibold">Lịch sử quyết định (chỉ thêm, không sửa/xóa)</h3>
          {data.history.length === 0 ? <p className="text-slate-400">Chưa có quyết định.</p> : (
            <ul className="list-disc pl-5">{data.history.map((h) => <li key={`${h.audience}-${h.seq}`}>{fmtDate(h.at)} · {h.decision} · {h.policy_version} · nguồn {h.source}</li>)}</ul>
          )}
          <h3 className="font-semibold">Sự kiện kiểm toán</h3>
          {data.audit_events.length === 0 ? <p className="text-slate-400">Không có.</p> : (
            <ul className="list-disc pl-5">{data.audit_events.map((e) => <li key={e.id}>{fmtDate(e.at)} · {e.event} · {e.actor_kind}</li>)}</ul>
          )}
        </div>
      )}
    </section>
  );
}

function SubmissionCheck() {
  const [id, setId] = useState("");
  const [data, setData] = useState<SubmissionEligibility | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const check = async () => {
    setErr(null);
    setData(null);
    try {
      setData(await trainingDataAdmin.submissionEligibility(id.trim()));
    } catch (e) {
      setErr(errMsg(e));
    }
  };
  return (
    <section className="space-y-2 rounded-xl border border-slate-200 bg-white p-5">
      <h2 className="text-sm font-bold text-slate-900">Vì sao một bài nộp chưa vào hàng đợi gán nhãn?</h2>
      <div className="flex gap-2">
        <Input aria-label="ID bài nộp" placeholder="UUID bài nộp Speaking" value={id} onChange={(e) => setId(e.target.value)} className="h-8 text-xs" />
        <Button size="sm" disabled={!id.trim()} onClick={check}>Kiểm tra</Button>
      </div>
      {err && <Notice kind="error">{err}</Notice>}
      {data && (
        <div className="space-y-1 text-xs text-slate-700" data-testid="eligibility-result">
          <p>
            {data.already_candidate ? "Bài này đã là mẫu huấn luyện." : data.eligible ? "Đủ điều kiện." : "Chưa đủ điều kiện."}
            {data.blocks_only_automatic_path && " Chỉ đường gửi tự động bị chặn; học viên vẫn có thể tự gửi bản ghi này."}
          </p>
          <ul className="list-disc pl-5">
            {data.reasons.map((r) => <li key={r.code}><code>{r.code}</code> — {REASON_LABEL[r.code] ?? r.code} <span className="text-slate-400">({r.category})</span></li>)}
          </ul>
        </div>
      )}
    </section>
  );
}

export default function ConsentStatusPage() {
  const diag = useLoad(trainingDataAdmin.labelingDiagnostics);
  return (
    <AdminTrainingFrame title="Trạng thái tham gia & chẩn đoán" subtitle="Chỉ đọc. Học viên và Giáo viên là hai quyết định độc lập; trang này không thay đổi bất kỳ đồng ý, cờ hay hàng đợi nào.">
      <Gate state={diag}>
        {(d) => (
          <div className="space-y-4">
            <section className="grid gap-4 rounded-xl border border-slate-200 bg-white p-5 sm:grid-cols-2">
              <Counts title="Học viên — Chương trình cải thiện AI" counts={d.consent_summary.student} />
              <Counts title="Giáo viên — Chương trình gán nhãn" counts={d.consent_summary.teacher} />
            </section>
            <section className="space-y-2 rounded-xl border border-slate-200 bg-white p-5 text-xs text-slate-700">
              <h2 className="text-sm font-bold text-slate-900">Tình trạng hệ thống</h2>
              <p>Chính sách Học viên được phê duyệt: <b>{d.program.student_policy_approved ? `có (${d.program.student_policy_version})` : "chưa — chương trình chưa mở"}</b></p>
              <p>Gửi tự động (cờ): <b>{d.flags.training_auto_submission_enabled ? "BẬT" : "TẮT"}</b> · Chính sách cho phép gửi tự động: <b>{d.program.standing_participation_permitted ? "có" : "không"}</b></p>
              <p>Mẫu học viên theo trạng thái: {Object.keys(d.student_samples_by_status).length === 0 ? "không có" : Object.entries(d.student_samples_by_status).map(([k, v]) => `${k}: ${v}`).join(" · ")}</p>
              <p className="text-slate-400">Cập nhật {fmtDate(d.generated_at)}</p>
            </section>
            <section className="space-y-2 rounded-xl border border-slate-200 bg-white p-5 text-xs text-slate-700">
              <h2 className="text-sm font-bold text-slate-900">Bài nộp Speaking hoàn tất gần đây ({d.recent_completed_student_submissions.evaluated})</h2>
              <p>Đủ điều kiện ngay: <b>{d.recent_completed_student_submissions.eligible_now}</b> · Đã là mẫu: <b>{d.recent_completed_student_submissions.already_candidates}</b></p>
              <ul className="list-disc pl-5">
                {Object.entries(d.recent_completed_student_submissions.reason_counts).map(([code, n]) => (
                  <li key={code}><code>{code}</code> — {REASON_LABEL[code] ?? code}: <b>{n}</b></li>
                ))}
              </ul>
            </section>
          </div>
        )}
      </Gate>
      <SubmissionCheck />
      <UserLookup />
    </AdminTrainingFrame>
  );
}
