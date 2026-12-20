"use client";

import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { Gate, TeacherTrainingShell, useLoad } from "@/components/training-data/common";
import { GOLD_MAX, GoldItemView, GoldMe, GoldQueueItem, GoldScores, goldTeacher } from "@/services/synthetic-gold.service";

const DIMS = ["content", "grammar", "vocabulary", "fluency"] as const;
const LABEL: Record<(typeof DIMS)[number], string> = { content: "Nội dung", grammar: "Ngữ pháp", vocabulary: "Từ vựng", fluency: "Độ trôi chảy" };

function Labeller({ item, round, onDone }: { item: GoldQueueItem; round: string; onDone: () => void }) {
  const [view, setView] = useState<GoldItemView | null>(null);
  const [audioUrl, setAudioUrl] = useState<string | null>(null);
  const [scores, setScores] = useState<Record<string, string>>({});
  const [comment, setComment] = useState("");
  const [reason, setReason] = useState("");
  const [msg, setMsg] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let url: string | null = null;
    let alive = true;
    goldTeacher.item(item.id).then((v) => alive && setView(v)).catch(() => alive && setMsg("Không tải được mục."));
    goldTeacher.audio(item.id).then((b) => { if (alive) { url = URL.createObjectURL(b); setAudioUrl(url); } }).catch(() => undefined);
    return () => { alive = false; if (url) URL.revokeObjectURL(url); };
  }, [item.id]);

  const parsed = (): GoldScores | null => {
    const out: Partial<GoldScores> = {};
    for (const d of DIMS) {
      const n = Number(scores[d]);
      if (scores[d] === undefined || scores[d] === "" || Number.isNaN(n) || n < 0 || n > GOLD_MAX[d] || n * 2 !== Math.floor(n * 2)) return null;
      out[d] = n;
    }
    return out as GoldScores;
  };
  const ready = parsed() !== null && (round !== "adjudication" || reason.trim().length > 0);

  async function submit() {
    const s = parsed();
    if (!s || busy) return;
    setBusy(true);
    setMsg(null);
    try {
      if (round === "adjudication") await goldTeacher.adjudicate(item.id, s, reason, comment || undefined);
      else await goldTeacher.annotate(item.id, s, comment || undefined);
      onDone();
    } catch (e) {
      setMsg(e instanceof Error ? e.message : "Không lưu được.");
      setBusy(false);
    }
  }

  async function cannotAssess() {
    const why = window.prompt("Vì sao bạn không thể đánh giá đáng tin cậy mẫu này? (ví dụ: âm thanh không nghe rõ, ngoài khả năng của bạn)") ?? "";
    if (!why.trim() || busy) return;
    setBusy(true);
    try {
      await goldTeacher.cannotAssess(item.id, why.trim());
      onDone();
    } catch (e) {
      setMsg(e instanceof Error ? e.message : "Không ghi nhận được.");
      setBusy(false);
    }
  }

  return (
    <section className="space-y-3 rounded-xl border border-slate-200 bg-white p-4" data-testid="gold-labeller">
      <header className="flex flex-wrap items-center gap-2 text-xs text-slate-500">
        <span className="rounded bg-indigo-50 px-2 py-0.5 font-semibold text-indigo-700">{item.cefr_level}</span>
        <span>{item.topic}</span>
        <span>· vòng: {round === "first" ? "1 (độc lập)" : round === "second" ? "2 (độc lập)" : "phân xử"}</span>
      </header>
      <p className="rounded-lg bg-slate-50 p-3 text-sm text-slate-800"><span className="text-xs font-semibold text-slate-500">Văn bản tham chiếu: </span>{item.reference_transcript}</p>
      {audioUrl ? <audio controls src={audioUrl} className="w-full" aria-label="Bản ghi" /> : <p className="text-xs text-slate-400">Đang tải âm thanh...</p>}
      <p className="text-[11px] text-amber-700">Chấm độc lập theo nghe của bạn. Không có kết quả của mô hình AI hay giáo viên khác ở bước này.</p>
      {round === "adjudication" && (
        <div className="space-y-1 text-xs text-slate-600" data-testid="gold-peers">
          {item.annotations?.map((a, i) => <p key={i}>{a.round === "first" ? "Vòng 1" : "Vòng 2"}: {DIMS.map((d) => `${LABEL[d]} ${a.scores[d]}`).join(" · ")}</p>)}
        </div>
      )}
      {view?.peer_annotations && <p className="text-xs text-slate-500">Người chấm khác: {view.peer_annotations.map((a) => DIMS.map((d) => a.scores[d]).join("/")).join("; ")}</p>}
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        {DIMS.map((d) => (
          <label key={d} className="space-y-1 text-xs font-semibold text-slate-700">
            {LABEL[d]} (0–{GOLD_MAX[d]})
            <input type="number" step={0.5} min={0} max={GOLD_MAX[d]} value={scores[d] ?? ""} onChange={(e) => setScores({ ...scores, [d]: e.target.value })}
              className="w-full rounded-md border border-slate-300 px-2 py-1.5 text-sm font-normal" />
          </label>
        ))}
      </div>
      {round === "adjudication" && (
        <label className="block space-y-1 text-xs font-semibold text-slate-700">Lý do phân xử (bắt buộc)
          <textarea value={reason} onChange={(e) => setReason(e.target.value)} rows={2} className="w-full rounded-md border border-slate-300 px-2 py-1.5 text-sm font-normal" />
        </label>
      )}
      <label className="block space-y-1 text-xs font-semibold text-slate-700">Ghi chú (tùy chọn)
        <textarea value={comment} onChange={(e) => setComment(e.target.value)} rows={2} className="w-full rounded-md border border-slate-300 px-2 py-1.5 text-sm font-normal" />
      </label>
      {msg && <p className="text-xs text-red-600" role="alert">{msg}</p>}
      <div className="flex flex-wrap gap-2">
        <Button type="button" disabled={!ready || busy} onClick={submit} className="bg-indigo-600 text-white hover:bg-indigo-700" data-testid="gold-submit">{busy ? "Đang lưu..." : "Gửi điểm"}</Button>
        {round !== "adjudication" && <Button type="button" variant="outline" disabled={busy} onClick={cannotAssess} data-testid="gold-cannot-assess">Tôi không thể đánh giá mẫu này</Button>}
      </div>
    </section>
  );
}

function Onboarding({ me, onChanged }: { me: GoldMe; onChanged: () => void }) {
  const [checked, setChecked] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  async function ack() {
    setBusy(true);
    setErr(null);
    try {
      await goldTeacher.acknowledge();
      onChanged();
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Không ghi nhận được.");
      setBusy(false);
    }
  }
  return (
    <section className="space-y-3 rounded-xl border border-amber-200 bg-amber-50 p-4 text-sm text-amber-900" data-testid="gold-onboarding">
      <p className="font-semibold">{me.message}</p>
      {me.state === "guide_not_acknowledged" && (
        <>
          <details className="rounded-lg bg-white p-3 text-xs text-slate-700" open>
            <summary className="cursor-pointer font-semibold">Hướng dẫn gán nhãn (phiên bản {me.guide_version})</summary>
            <ul className="mt-2 list-disc space-y-1 pl-5">
              <li>Nghe toàn bộ bản ghi, rồi chấm 4 tiêu chí theo bậc 0,5 điểm: Nội dung /40, Ngữ pháp /25, Từ vựng /20, Độ trôi chảy /15.</li>
              <li>Chấm độc lập: bạn không thấy điểm của mô hình AI hay giáo viên khác. Không trao đổi điểm với đồng nghiệp trước khi gửi.</li>
              <li>Phân biệt lỗi nhận dạng giọng nói (ASR) với lỗi của người nói: chỉ chấm điều bạn NGHE được, không chấm theo văn bản máy.</li>
              <li>Nếu không nghe rõ hoặc ngoài khả năng đánh giá, chọn &quot;Tôi không thể đánh giá mẫu này&quot; và ghi lý do — không đoán điểm.</li>
              <li>Phân xử (người thứ ba) bắt buộc có lý do bằng văn bản. Quản trị viên là người duyệt cuối cùng.</li>
              <li>Toàn văn: ROUND9_TEACHER_LABELLING_GUIDE_20261117.md.</li>
            </ul>
          </details>
          <label className="flex items-start gap-2 text-xs"><input type="checkbox" checked={checked} onChange={(e) => setChecked(e.target.checked)} data-testid="gold-guide-check" />Tôi đã đọc và hiểu hướng dẫn gán nhãn.</label>
          {err && <p className="text-xs text-red-600" role="alert">{err}</p>}
          <Button type="button" disabled={!checked || busy} onClick={ack} data-testid="gold-guide-ack">Xác nhận đã đọc</Button>
        </>
      )}
    </section>
  );
}

export default function TeacherSyntheticGoldPage() {
  const me = useLoad(goldTeacher.me);
  const queue = useLoad(goldTeacher.queue);
  const adj = useLoad(goldTeacher.adjudicationQueue);
  const [openId, setOpenId] = useState<string | null>(null);
  const done = () => { setOpenId(null); queue.reload(); adj.reload(); };
  return (
    <TeacherTrainingShell title="Gán nhãn dữ liệu tổng hợp" subtitle="Bản ghi TTS do nhóm tạo cho nghiên cứu (không phải giọng học viên). Hai giáo viên chấm độc lập; chênh lệch lớn sẽ được phân xử; Admin duyệt.">
      <Gate state={me}>
        {(m) => (m.state === "pending_admin_verification" || m.state === "guide_not_acknowledged" ? <Onboarding me={m} onChanged={() => { me.reload(); queue.reload(); }} /> : m.state === "demo_account" ? <p className="rounded-lg border border-slate-200 bg-slate-50 p-3 text-xs text-slate-600" data-testid="gold-demo-note">{m.message}</p> : null)}
      </Gate>
      <Gate state={queue}>
        {(q) => (
          <Gate state={adj}>
            {(a) => {
              const all = [...q.map((x) => ({ ...x })), ...a];
              if (all.length === 0) return <p className="rounded-lg border border-dashed border-slate-300 p-6 text-center text-sm text-slate-500" data-testid="gold-empty">Không có bản ghi nào đang chờ bạn chấm.</p>;
              return (
                <ul className="space-y-3">
                  {all.map((x) => (
                    <li key={`${x.id}-${x.round}`}>
                      {openId === `${x.id}-${x.round}` ? <Labeller item={x} round={x.round} onDone={done} /> : (
                        <button type="button" onClick={() => setOpenId(`${x.id}-${x.round}`)} className="flex w-full items-center justify-between gap-3 rounded-lg border border-slate-200 bg-white p-3 text-left text-sm hover:border-indigo-300">
                          <span className="min-w-0 truncate"><b>{x.cefr_level}</b> · {x.topic}</span>
                          <span className="shrink-0 text-xs text-slate-500">{x.round === "adjudication" ? "phân xử" : `vòng ${x.round === "first" ? 1 : 2}`}</span>
                        </button>
                      )}
                    </li>
                  ))}
                </ul>
              );
            }}
          </Gate>
        )}
      </Gate>
    </TeacherTrainingShell>
  );
}
