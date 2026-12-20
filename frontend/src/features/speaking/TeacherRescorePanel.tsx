"use client";

import { useEffect, useState } from "react";
import { speakingAiService } from "@/services/speaking-ai.service";
import { formatScore } from "@/lib/score-format";
import { ScoringVersionBadge } from "@/features/speaking/ScoringBreakdownView";
import type { StudentRescoreView } from "@/types/speaking-ai";

const CAT: Record<string, string> = { content: "Nội dung", grammar: "Ngữ pháp", vocabulary: "Từ vựng", fluency: "Mạch lạc" };

/**
 * Teacher-initiated AI re-scores of the student's OWN recording. Always shown separately from the original
 * evaluation and explicitly labelled as not the official grade. Renders nothing when the feature is off or there is none.
 */
export function TeacherRescorePanel({ submissionId }: { submissionId: string }) {
  const [items, setItems] = useState<StudentRescoreView[]>([]);

  useEffect(() => {
    let alive = true;
    speakingAiService
      .myTeacherRescores(submissionId)
      .then((r) => {
        if (alive) setItems(r);
      })
      .catch(() => {
        if (alive) setItems([]); // feature off / not available: show nothing
      });
    return () => {
      alive = false;
    };
  }, [submissionId]);

  if (items.length === 0) return null;
  return (
    <section aria-label="Kết quả chấm lại của giáo viên" className="space-y-3 rounded-xl border border-amber-200 bg-amber-50 p-4">
      <h3 className="text-sm font-semibold text-amber-900">Chấm lại bằng AI do giáo viên thực hiện</h3>
      <p className="text-xs text-amber-800">Đây là kết quả tham khảo, không thay thế đánh giá ban đầu và không phải điểm chính thức.</p>
      {items.map((r, i) => (
        <div key={`${r.completedAt}-${i}`} className="rounded-md bg-white p-3 text-sm">
          <p className="flex flex-wrap items-center gap-2 font-medium">
            <span data-testid="rescore-final">{r.overallScore != null ? formatScore(r.overallScore) : "-"}/{r.maxScore ?? 100}</span>
            <ScoringVersionBadge version={r.scoringVersion} />
            {r.completedAt && <span className="text-xs font-normal text-slate-500">{new Date(r.completedAt).toLocaleString("vi-VN")}</span>}
          </p>
          {r.scoring?.wordMatch.applicable && (
            <p className="mt-1 text-xs text-slate-700" data-testid="rescore-word-match">
              Độ chính xác từ: <b>{r.scoring.wordMatch.matchedWords}</b> / <b>{r.scoring.wordMatch.referenceWordCount}</b> từ → {formatScore(r.scoring.wordMatch.score)} / {formatScore(r.scoring.wordMatch.maxScore)} điểm
              <span className="text-slate-400"> (so khớp văn bản, không phải điểm phát âm)</span>
            </p>
          )}
          {r.scoring && (
            <ul className="mt-1 grid gap-1 text-xs text-slate-700 sm:grid-cols-2" data-testid="rescore-criteria">
              {r.scoring.rubric.items.map((it) => (
                <li key={it.category}>
                  <b>{CAT[it.category] ?? it.category}:</b> {formatScore(it.contribution)} / {formatScore(it.contributionMax)}
                </li>
              ))}
            </ul>
          )}
          {r.overallFeedback && <p className="mt-1 text-slate-700">{r.overallFeedback}</p>}
        </div>
      ))}
    </section>
  );
}
