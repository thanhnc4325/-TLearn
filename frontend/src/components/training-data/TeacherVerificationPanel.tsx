"use client";

import { useCallback, useState } from "react";
import { Button } from "@/components/ui/button";
import { Gate, useLoad } from "@/components/training-data/common";
import { goldAdmin, type GoldDecision, type GoldTeacher } from "@/services/synthetic-gold.service";

const STATE_LABEL: Record<GoldTeacher["state"], string> = {
  unregistered: "chưa xác minh",
  human_teacher: "giáo viên thật (đã xác nhận)",
  scripted_demo: "tài khoản kịch bản (demo)",
  rejected: "đã từ chối xác minh",
  human_admin: "quản trị thật",
};

/** Admin-only. Nobody is verified by default and nothing here verifies on the Admin's behalf: every decision needs a typed note (who checked the person and how) and is stored append-only. */
export function TeacherVerificationPanel({ onChanged }: { onChanged?: () => void }) {
  const teachers = useLoad(goldAdmin.teachers);
  const [target, setTarget] = useState<{ teacher: GoldTeacher; kind: "human_teacher" | "rejected" } | null>(null);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [history, setHistory] = useState<{ id: string; rows: GoldDecision[] } | null>(null);

  const submit = useCallback(async () => {
    if (!target || !note.trim()) return;
    setBusy(true);
    setErr(null);
    try {
      await goldAdmin.attest(target.teacher.user_id, target.kind, note.trim());
      setTarget(null);
      setNote("");
      teachers.reload();
      onChanged?.();
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Thao tác bị từ chối.");
    } finally {
      setBusy(false);
    }
  }, [target, note, teachers, onChanged]);

  async function showHistory(userId: string) {
    if (history?.id === userId) return setHistory(null);
    try {
      setHistory({ id: userId, rows: await goldAdmin.history(userId) });
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Không tải được lịch sử.");
    }
  }

  return (
    <section className="space-y-2 rounded-lg border border-slate-200 bg-white p-3 text-xs text-slate-700" data-testid="gold-teachers">
      <h2 className="text-sm font-bold text-slate-900">Giáo viên và xác minh</h2>
      <p>Chỉ xác nhận một người là giáo viên thật khi bạn đã kiểm tra bên ngoài hệ thống. Hệ thống không tự xác minh ai; mọi quyết định cần ghi chú và được lưu vĩnh viễn.</p>
      {err && <p role="alert" className="rounded border border-rose-200 bg-rose-50 p-2 text-rose-800">{err}</p>}
      <Gate state={teachers}>
        {(rows) =>
          rows.length === 0 ? (
            <p data-testid="gold-teachers-empty">Chưa có tài khoản giáo viên nào trong hệ thống.</p>
          ) : (
            <div className="max-w-full overflow-x-auto">
              <table className="w-full text-left">
                <caption className="sr-only">Danh sách giáo viên và trạng thái xác minh</caption>
                <thead className="text-slate-500"><tr><th className="p-2">Giáo viên</th><th className="p-2">Trạng thái</th><th className="p-2">Đã đọc hướng dẫn</th><th className="p-2">Nhãn</th><th className="p-2">Được giao</th><th className="p-2" /></tr></thead>
                <tbody>
                  {rows.map((t) => (
                    <tr key={t.user_id} className="border-t border-slate-100 align-top">
                      <td className="p-2"><div className="font-medium">{t.full_name}</div><div className="text-slate-500">{t.email}</div></td>
                      <td className="p-2">{STATE_LABEL[t.state]}{t.last_decision ? <div className="text-slate-500">{new Date(t.last_decision.at).toLocaleString("vi-VN")}</div> : null}</td>
                      <td className="p-2">{t.guide_acknowledged ? "có" : "chưa"}</td>
                      <td className="p-2">{t.labels}</td>
                      <td className="p-2">{t.assigned_items}</td>
                      <td className="p-2 space-x-1 whitespace-nowrap">
                        {t.state !== "human_teacher" && <Button size="sm" variant="outline" onClick={() => { setTarget({ teacher: t, kind: "human_teacher" }); setNote(""); setErr(null); }}>Xác minh…</Button>}
                        {t.state !== "rejected" && <Button size="sm" variant="outline" onClick={() => { setTarget({ teacher: t, kind: "rejected" }); setNote(""); setErr(null); }}>Từ chối…</Button>}
                        <Button size="sm" variant="ghost" onClick={() => showHistory(t.user_id)}>{history?.id === t.user_id ? "Ẩn lịch sử" : "Lịch sử"}</Button>
                        {history?.id === t.user_id && (
                          <ul className="mt-1 whitespace-normal rounded border border-slate-200 bg-slate-50 p-2 text-left" data-testid="gold-teacher-history">
                            {history.rows.length === 0 ? <li>Chưa có quyết định nào.</li> : history.rows.map((h, i) => <li key={i}>{new Date(h.at).toLocaleString("vi-VN")} · <b>{h.kind}</b> · {h.note}</li>)}
                          </ul>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )
        }
      </Gate>
      {target && (
        <form className="space-y-2 rounded border border-indigo-200 bg-indigo-50 p-3" data-testid="gold-verify-form" onSubmit={(e) => { e.preventDefault(); void submit(); }}>
          <p className="font-semibold">{target.kind === "human_teacher" ? "Xác minh" : "Từ chối xác minh"}: {target.teacher.full_name} ({target.teacher.email})</p>
          <label className="block">Ghi chú bắt buộc — ai đã kiểm tra người này, bằng cách nào
            <textarea className="mt-1 w-full rounded border border-slate-300 p-2" rows={3} maxLength={500} value={note} onChange={(e) => setNote(e.target.value)} />
          </label>
          <div className="flex gap-2">
            <Button type="submit" size="sm" disabled={busy || !note.trim()}>{busy ? "Đang lưu…" : target.kind === "human_teacher" ? "Xác nhận là giáo viên thật" : "Ghi nhận từ chối"}</Button>
            <Button type="button" size="sm" variant="ghost" onClick={() => setTarget(null)}>Hủy</Button>
          </div>
        </form>
      )}
    </section>
  );
}
