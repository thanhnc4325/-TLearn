"use client";

import { Badge } from "@/components/ui/badge";
import { formatScore } from "@/lib/score-format";

/** The scoring versions: exact_match_v2 = Exact Word Matching (50) + AI rubric (50); legacy = the 100-point AI rubric only (free topics and every result stored before v2). Never compared silently. */
export const SCORING_VERSION_LABEL: Record<string, string> = {
  exact_match_v2: "Khớp từ chính xác 50 + AI 50 (exact_match_v2)",
  legacy: "Thang cũ: AI 100 điểm (legacy)",
};

export function ScoringVersionBadge({ version }: { version: string | null | undefined }) {
  if (!version) return null;
  return (
    <Badge variant={version === "exact_match_v2" ? "info" : "default"} className="text-[10px]" data-testid="scoring-version">
      {SCORING_VERSION_LABEL[version] ?? version}
    </Badge>
  );
}

type Raw = Record<string, unknown> | null | undefined;
const CAT: Record<string, string> = { content: "Nội dung", grammar: "Ngữ pháp", vocabulary: "Từ vựng", fluency: "Mạch lạc" };

/**
 * Compact, structured view of a STORED AI evaluation as the review/admin APIs return it (snake_case JSON). Shows the final score, the scoring version and,
 * for exact_match_v2, the word-matching part and the four criteria (raw AI score and its contribution). Renders only what is in the stored record.
 */
export function StoredAiScore({ evaluation }: { evaluation: Raw }) {
  if (!evaluation) return null;
  const sc = evaluation.scoring as Raw;
  const version = sc ? String(sc.version ?? "exact_match_v2") : "legacy";
  const items = (evaluation.rubric_breakdown as { category: string; score: number; max_score: number }[] | undefined) ?? [];
  const wm = (sc?.word_match ?? null) as { matched_words: number; reference_word_count: number; score: number; max_score: number; reference_tokens: { text: string; matched: boolean }[] } | null;
  const parts = ((sc?.rubric ?? null) as { items?: { category: string; contribution: number; contribution_max: number }[]; score: number; max_score: number } | null);
  return (
    <div className="space-y-2 text-xs text-slate-700" data-testid="stored-ai-score">
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-base font-extrabold text-indigo-700" data-testid="stored-final">
          {formatScore(Number(evaluation.overall_score))} / {formatScore(Number(evaluation.max_score ?? 100))}
        </span>
        <ScoringVersionBadge version={version} />
      </div>
      {wm && (
        <p data-testid="stored-word-match">
          Độ chính xác từ: <b>{wm.matched_words}</b> / <b>{wm.reference_word_count}</b> từ → {formatScore(wm.score)} / {formatScore(wm.max_score)} điểm
        </p>
      )}
      {wm && wm.reference_tokens?.length > 0 && (
        <p className="flex flex-wrap gap-1">
          {wm.reference_tokens.map((t, i) => (
            <span key={i} data-matched={t.matched ? "true" : "false"} className={t.matched ? "rounded bg-emerald-100 px-1 text-emerald-800" : "rounded bg-amber-100 px-1 text-amber-800 underline decoration-dotted"}>
              {t.text}
            </span>
          ))}
        </p>
      )}
      <ul className="grid grid-cols-1 gap-1 sm:grid-cols-2">
        {items.map((it) => {
          const part = parts?.items?.find((p) => p.category === it.category);
          return (
            <li key={it.category} data-testid={`stored-${it.category}`} className="rounded border border-slate-100 bg-slate-50 px-2 py-1">
              <b>{CAT[it.category] ?? it.category}</b>:{" "}
              {part ? (
                <>
                  {formatScore(part.contribution)} / {formatScore(part.contribution_max)} <span className="text-slate-400">(AI gốc {formatScore(it.score)}/{formatScore(it.max_score)})</span>
                </>
              ) : (
                <>
                  {formatScore(it.score)} / {formatScore(it.max_score)}
                </>
              )}
            </li>
          );
        })}
      </ul>
      {wm && <p className="text-[11px] text-slate-500">So khớp văn bản giữa bản nhận dạng (Vosk) và câu tham chiếu; không phải điểm phát âm.</p>}
    </div>
  );
}
