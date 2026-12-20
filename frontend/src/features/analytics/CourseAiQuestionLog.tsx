"use client";

// Round 16 (R16-D08): questions students asked the AI tutor in this course (Requirements 2.2) and the answers they
// disliked / reported (Requirements 7). Read-only; the API never returns who asked (purpose: where the class gets stuck).
import { useEffect, useState } from "react";
import { analyticsService, type CourseAiQuestionPage } from "@/services/analytics.service";

const PAGE = 20;

export function CourseAiQuestionLog({ courseId }: { courseId: string }) {
  const [onlyFlagged, setOnlyFlagged] = useState(false);
  const [offset, setOffset] = useState(0);
  const [state, setState] = useState<{ key: string; data: CourseAiQuestionPage | null; error: string | null } | null>(null);
  const key = `${courseId}:${onlyFlagged}:${offset}`;

  useEffect(() => {
    let alive = true;
    analyticsService
      .getCourseAiQuestions(courseId, { onlyFlagged, limit: PAGE, offset })
      .then((data) => alive && setState({ key, data, error: null }))
      .catch((e) => alive && setState({ key, data: null, error: e instanceof Error ? e.message : "Không tải được nhật ký câu hỏi." }));
    return () => {
      alive = false;
    };
  }, [courseId, onlyFlagged, offset, key]);

  const cur = state && state.key === key ? state : null;
  return (
    <div className="rounded-xl border border-slate-200 bg-white shadow-xs p-6 space-y-3" data-testid="ai-question-log">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="font-bold text-slate-900 text-lg">Câu hỏi học viên hỏi Trợ giảng AI</h2>
        <label className="flex items-center gap-2 text-xs text-slate-600">
          <input type="checkbox" checked={onlyFlagged} onChange={(e) => { setOnlyFlagged(e.target.checked); setOffset(0); }} data-testid="ai-question-only-flagged" />
          Chỉ câu trả lời bị đánh giá “không hữu ích” hoặc bị báo lỗi
        </label>
      </div>
      <p className="text-xs text-slate-500">Không hiển thị danh tính học viên. Dùng để biết lớp hay vướng ở đâu và rà soát câu trả lời AI chưa tốt.</p>
      {!cur && <p className="text-xs text-slate-500">Đang tải…</p>}
      {cur?.error && <p className="text-xs text-red-600" role="alert">{cur.error}</p>}
      {cur?.data && cur.data.items.length === 0 && <p className="text-xs text-slate-500" data-testid="ai-question-empty">Chưa có câu hỏi nào{onlyFlagged ? " bị đánh giá không hữu ích" : ""}.</p>}
      {cur?.data && cur.data.items.length > 0 && (
        <ul className="divide-y divide-slate-100">
          {cur.data.items.map((q) => (
            <li key={q.messageId} className="py-3 text-sm">
              <div className="flex flex-wrap items-center gap-2 text-xs text-slate-500">
                <span>{q.askedAt ? new Date(q.askedAt).toLocaleString("vi-VN") : "—"}</span>
                <span>· {q.lessonTitle}</span>
                {q.rating === "like" && <span className="rounded bg-emerald-50 px-1.5 text-emerald-700">hữu ích</span>}
                {q.rating === "dislike" && <span className="rounded bg-red-50 px-1.5 text-red-700">không hữu ích</span>}
                {q.reported && <span className="rounded bg-amber-50 px-1.5 text-amber-700">bị báo lỗi</span>}
              </div>
              <p className="mt-1 font-medium text-slate-900">{q.question}</p>
              {q.answerExcerpt && (
                <details className="mt-1">
                  <summary className="cursor-pointer text-xs text-indigo-700">Xem câu trả lời của AI</summary>
                  <p className="mt-1 whitespace-pre-wrap text-xs text-slate-600">{q.answerExcerpt}</p>
                </details>
              )}
            </li>
          ))}
        </ul>
      )}
      {cur?.data && cur.data.total > PAGE && (
        <div className="flex items-center gap-3 text-xs">
          <button className="text-indigo-700 disabled:text-slate-300" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>← Trước</button>
          <span className="text-slate-500">{offset + 1}–{Math.min(offset + PAGE, cur.data.total)} / {cur.data.total}</span>
          <button className="text-indigo-700 disabled:text-slate-300" disabled={offset + PAGE >= cur.data.total} onClick={() => setOffset(offset + PAGE)}>Sau →</button>
        </div>
      )}
    </div>
  );
}
