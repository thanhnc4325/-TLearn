import { Badge } from "@/components/ui/badge";
import { Progress } from "@/components/ui/progress";
import { EvaluationModelLine } from "@/features/speaking/EvaluationModelLine";
import { TrainingConsentCard } from "@/features/training-data/TrainingConsentCard";
import { formatScore } from "@/lib/score-format";
import { ScoringVersionBadge } from "@/features/speaking/ScoringBreakdownView";
import type { PronunciationResult, ScoringBreakdown, SpeakingSubmission } from "@/types/speaking";

const CATEGORY_LABELS: Record<string, string> = {
  content: "Nội dung",
  grammar: "Ngữ pháp",
  vocabulary: "Từ vựng",
  fluency: "Mạch lạc",
};

function NoteList({ title, items }: { title: string; items: string[] }) {
  if (items.length === 0) return null;
  return (
    <div className="space-y-1.5">
      <h4 className="text-xs font-bold text-slate-800">{title}</h4>
      <ul className="space-y-1 text-xs text-slate-600">
        {items.map((item, i) => (
          <li key={i} className="flex items-start gap-2">
            <span className="text-indigo-500 font-bold">•</span>
            <span>{item}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

// Exact Word Matching (50) — a TEXT comparison of the Vosk transcript with the reference sentence. Never described as a pronunciation score.
function WordAccuracySection({ scoring }: { scoring: ScoringBreakdown }) {
  const wm = scoring.wordMatch;
  if (!wm.applicable) return null;
  const percent = wm.referenceWordCount > 0 ? (wm.matchedWords / wm.referenceWordCount) * 100 : 0;
  return (
    <div className="rounded-2xl border border-sky-200 bg-sky-50/50 p-6 shadow-xs space-y-4" data-testid="word-accuracy">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="font-bold text-slate-900 text-lg">Độ chính xác từ</h3>
        <span className="text-sm font-extrabold text-sky-700" data-testid="word-match-score">
          {formatScore(wm.score)} / {formatScore(wm.maxScore)} điểm
        </span>
      </div>
      <div className="space-y-1.5">
        <p className="text-sm text-slate-800" data-testid="word-match-count">
          Bạn nói đúng <b>{wm.matchedWords}</b> / <b>{wm.referenceWordCount}</b> từ của câu tham chiếu.
        </p>
        <Progress value={percent} className="h-2" />
      </div>
      <div className="space-y-2 text-xs">
        <p className="font-semibold text-slate-700">Câu tham chiếu (từ đúng được tô xanh)</p>
        <p className="flex flex-wrap gap-1.5" data-testid="reference-tokens">
          {wm.referenceTokens.map((t, i) => (
            <span
              key={i}
              data-matched={t.matched ? "true" : "false"}
              className={
                t.matched
                  ? "rounded-md bg-emerald-100 px-1.5 py-0.5 font-medium text-emerald-800"
                  : "rounded-md bg-amber-100 px-1.5 py-0.5 font-medium text-amber-800 underline decoration-dotted"
              }
            >
              {t.text}
            </span>
          ))}
        </p>
        <p className="pt-1 font-semibold text-slate-700">Bản nhận dạng của bạn</p>
        <p className="flex flex-wrap gap-1.5" data-testid="transcript-tokens">
          {wm.transcriptTokens.length === 0 ? (
            <span className="text-slate-500">Không nhận dạng được từ nào.</span>
          ) : (
            wm.transcriptTokens.map((t, i) => (
              <span
                key={i}
                data-matched={t.matched ? "true" : "false"}
                className={t.matched ? "rounded-md bg-emerald-100 px-1.5 py-0.5 font-medium text-emerald-800" : "rounded-md bg-slate-100 px-1.5 py-0.5 text-slate-600"}
              >
                {t.text}
              </span>
            ))
          )}
        </p>
      </div>
      <p className="text-xs leading-relaxed text-sky-800" data-testid="word-match-note">
        {wm.note} Một số từ có thể chưa khớp do hệ thống nhận dạng giọng nói chưa nghe rõ — đó chưa chắc là lỗi phát âm của bạn.
      </p>
    </div>
  );
}

// EXPERIMENTAL (LOCAL-PRONUNCIATION-PROTOTYPE) — stays quiet (renders
// nothing) for the common "not applicable" cases (feature disabled, no
// reference text, not yet computed) so the free-topic flow (which never
// has a reference sentence) never shows an empty/confusing box. Only
// renders something when there's a genuine "ok" result or a real
// diagnostic to show (dependencies unavailable, unexpected error).
function PronunciationExperimentalSection({
  pronunciation,
}: {
  pronunciation: PronunciationResult | null;
}) {
  if (!pronunciation) return null;
  if (pronunciation.status === "disabled" || pronunciation.status === "not_available") {
    return null;
  }
  if (
    pronunciation.status === "insufficient_data" &&
    pronunciation.reason === "no_reference_text"
  ) {
    return null;
  }

  return (
    <div className="rounded-2xl border border-purple-200 bg-purple-50/40 p-6 shadow-xs space-y-3">
      <div className="flex items-center justify-between gap-2">
        <h3 className="font-bold text-slate-900 text-lg">Chấm phát âm (thử nghiệm)</h3>
        <Badge variant="warning" className="text-xs">
          Experimental — chưa được kiểm định bằng người chấm
        </Badge>
      </div>

      {pronunciation.status === "ok" ? (
        <div className="space-y-3 text-xs text-slate-700">
          {pronunciation.referenceText && (
            <p>
              <span className="font-semibold">Câu tham chiếu:</span> {pronunciation.referenceText}
            </p>
          )}
          {pronunciation.alignment && (
            <p>
              <span className="font-semibold">Điểm khớp âm (chưa hiệu chỉnh):</span>{" "}
              {pronunciation.alignment.meanAlignScore.toFixed(2)}
            </p>
          )}
          {pronunciation.phoneme && (
            <p>
              <span className="font-semibold">Chuỗi âm vị nhận dạng được (IPA):</span>{" "}
              <span className="font-mono">{pronunciation.phoneme.decodedPhonemes || "—"}</span>
            </p>
          )}
          {pronunciation.prosody && (
            <p>
              <span className="font-semibold">Cao độ trung bình:</span>{" "}
              {pronunciation.prosody.meanPitchHz !== null
                ? `${pronunciation.prosody.meanPitchHz.toFixed(0)} Hz`
                : "Không xác định"}
            </p>
          )}
        </div>
      ) : (
        <p className="text-xs text-slate-500">
          Chưa thể chấm phát âm cho bài nộp này ({pronunciation.status}
          {pronunciation.reason ? `: ${pronunciation.reason}` : ""}).
        </p>
      )}
    </div>
  );
}

// Renders only real data from SpeakingSubmissionOut — never fabricates a
// score/feedback, never claims a pronunciation assessment the backend does
// not produce (LOCAL-AI-11C-12A/12B). Caller guarantees status === "completed".
export function SpeakingResultPanel({
  submission,
  pronunciation = null,
}: {
  submission: SpeakingSubmission;
  pronunciation?: PronunciationResult | null;
}) {
  const { evaluation, transcript, topic } = submission;

  if (!evaluation) {
    // Backend contract: evaluation is non-null whenever status is
    // "completed" -- if this ever happens, it's a contract violation, not
    // something to paper over with an inferred score.
    return (
      <div className="rounded-2xl border border-amber-200 bg-amber-50 p-6 text-sm text-amber-800">
        Bài nộp đã hoàn tất nhưng chưa có dữ liệu đánh giá. Vui lòng tải lại trang.
      </div>
    );
  }

  return (
    <div className="space-y-6">
      <div className="rounded-2xl border border-indigo-200 bg-gradient-to-r from-indigo-900 via-indigo-800 to-indigo-900 p-6 sm:p-8 text-white shadow-md">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-6">
          <div className="space-y-2">
            <div className="flex flex-wrap items-center gap-2">
              <Badge variant="info" className="text-xs">
                Chủ đề: {topic}
              </Badge>
              <ScoringVersionBadge version={evaluation.scoringVersion ?? (evaluation.scoring ? "exact_match_v2" : "legacy")} />
            </div>
            <p className="text-xs text-indigo-200 leading-relaxed max-w-xl">
              {evaluation.overallFeedback}
            </p>
            <EvaluationModelLine submissionId={submission.id} tone="dark" />
          </div>
          <div className="flex flex-col items-center justify-center rounded-2xl bg-white/10 p-5 backdrop-blur-xs border border-white/20 shrink-0 text-center min-w-[140px]">
            <span className="text-xs uppercase tracking-wider font-semibold text-indigo-200">
              Điểm tổng kết
            </span>
            <div className="text-4xl font-extrabold text-amber-300 my-1" data-testid="final-score">
              {formatScore(evaluation.overallScore)}
            </div>
            <span className="text-xs text-indigo-200">/ {evaluation.maxScore} điểm</span>
            {evaluation.scoring && (
              <span className="mt-1 text-[11px] leading-snug text-indigo-200" data-testid="score-split">
                Độ chính xác từ {formatScore(evaluation.scoring.wordMatch.score)} + Đánh giá tiêu chí {formatScore(evaluation.scoring.rubric.score)}
              </span>
            )}
          </div>
        </div>
      </div>

      {evaluation.scoring && <WordAccuracySection scoring={evaluation.scoring} />}

      {transcript && (
        <div className="rounded-2xl border border-slate-200 bg-white p-6 shadow-xs space-y-2">
          <h3 className="font-bold text-slate-900 text-lg">Transcript nhận dạng (Vosk)</h3>
          <p className="text-xs text-slate-600 leading-relaxed whitespace-pre-wrap">
            {transcript.text}
          </p>
          {evaluation.scoring?.wordMatch.applicable && (
            <p className="text-xs text-slate-600 leading-relaxed" data-testid="reference-sentence">
              <span className="font-semibold text-slate-700">Câu tham chiếu: </span>
              {evaluation.scoring.wordMatch.referenceText}
            </p>
          )}
        </div>
      )}

      <PronunciationExperimentalSection pronunciation={pronunciation} />

      <div className="rounded-2xl border border-slate-200 bg-white p-6 shadow-xs space-y-4" data-testid="rubric-section">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="font-bold text-slate-900 text-lg">
            {evaluation.scoring ? "Đánh giá theo tiêu chí (AI)" : "Đánh giá chi tiết theo tiêu chí"}
          </h3>
          {evaluation.scoring && (
            <span className="text-sm font-extrabold text-indigo-700" data-testid="rubric-score">
              {formatScore(evaluation.scoring.rubric.score)} / {formatScore(evaluation.scoring.rubric.maxScore)} điểm
            </span>
          )}
        </div>
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
          {evaluation.rubricBreakdown.map((item) => {
            const part = evaluation.scoring?.rubric.items.find((c) => c.category === item.category);
            return (
              <div
                key={item.category}
                data-testid={`criterion-${item.category}`}
                className="rounded-xl border border-slate-100 bg-slate-50 p-4 space-y-2"
              >
                <div className="flex items-center justify-between text-xs">
                  <span className="font-bold text-slate-800">
                    {CATEGORY_LABELS[item.category] ?? item.category}
                  </span>
                  {part ? (
                    <span className="font-extrabold text-indigo-600" data-testid={`criterion-${item.category}-contribution`}>
                      {formatScore(part.contribution)} / {formatScore(part.contributionMax)}
                    </span>
                  ) : (
                    <span className="font-extrabold text-indigo-600">
                      {item.score} / {item.maxScore}
                    </span>
                  )}
                </div>
                <Progress
                  value={part ? (part.contribution / part.contributionMax) * 100 : (item.score / item.maxScore) * 100}
                  className="h-2"
                />
                <p className="text-xs text-slate-500 leading-relaxed pt-1">{item.feedback}</p>
                {part && (
                  <details className="text-[11px] text-slate-400">
                    <summary className="cursor-pointer select-none">Chi tiết kỹ thuật</summary>
                    <span data-testid={`criterion-${item.category}-raw`}>
                      Điểm gốc do AI chấm: {formatScore(part.rawScore)} / {formatScore(part.rawMax)} (quy đổi sang thang {formatScore(part.contributionMax)} khi tính tổng điểm)
                    </span>
                  </details>
                )}
              </div>
            );
          })}
        </div>
        {evaluation.scoring && (
          <p className="text-[11px] leading-relaxed text-slate-500" data-testid="scoring-explanation">
            Điểm tổng = Độ chính xác từ (tối đa 50) + Đánh giá theo bốn tiêu chí (tối đa 50, mỗi tiêu chí tối đa 12,5). Đánh giá dựa trên văn bản nhận dạng được từ giọng nói
            (Vosk + AI); hệ thống chưa chấm phát âm từ âm thanh.
          </p>
        )}
      </div>

      <div className="rounded-2xl border border-slate-200 bg-white p-6 shadow-xs space-y-4">
        <h3 className="font-bold text-slate-900 text-lg">Bản sửa đề xuất (Corrected version)</h3>
        <p className="text-xs text-emerald-800 bg-emerald-50 border border-emerald-200 rounded-lg p-3 leading-relaxed">
          {evaluation.correctedVersion}
        </p>
        <div className="grid grid-cols-1 sm:grid-cols-3 gap-4 pt-1">
          <NoteList title="Ghi chú ngữ pháp" items={evaluation.grammarNotes} />
          <NoteList title="Ghi chú từ vựng" items={evaluation.vocabularyNotes} />
          <NoteList title="Ghi chú mạch lạc" items={evaluation.fluencyNotes} />
        </div>
      </div>

      <div className="grid grid-cols-1 sm:grid-cols-2 gap-6">
        <div className="rounded-2xl border border-emerald-200 bg-emerald-50/40 p-5 space-y-3">
          <h4 className="font-bold text-sm text-emerald-700">Điểm mạnh của bạn</h4>
          <ul className="space-y-2 text-xs text-slate-700">
            {evaluation.strengths.map((s, i) => (
              <li key={i} className="flex items-start gap-2">
                <span className="text-emerald-600 font-bold">•</span>
                <span>{s}</span>
              </li>
            ))}
          </ul>
        </div>
        <div className="rounded-2xl border border-amber-200 bg-amber-50/40 p-5 space-y-3">
          <h4 className="font-bold text-sm text-amber-700">Gợi ý cải thiện</h4>
          <ul className="space-y-2 text-xs text-slate-700">
            {evaluation.suggestions.map((s, i) => (
              <li key={i} className="flex items-start gap-2">
                <span className="text-amber-600 font-bold">•</span>
                <span>{s}</span>
              </li>
            ))}
          </ul>
        </div>
      </div>
      <TrainingConsentCard submissionId={submission.id} />
    </div>
  );
}
