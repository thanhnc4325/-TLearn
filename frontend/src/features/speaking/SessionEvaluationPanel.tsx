import { CheckCircle2, XCircle, AlertCircle, RotateCcw } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Progress } from "@/components/ui/progress";
import { Button } from "@/components/ui/button";
import type { SpeakingSessionEvaluation } from "@/types/speaking-session";

const CATEGORY_LABELS: Record<string, string> = {
  topic_relevance: "Bám sát chủ đề",
  clarity_coherence: "Rõ ràng, mạch lạc",
  grammar_vocabulary: "Ngữ pháp & từ vựng",
  contextual_responsiveness: "Phản hồi đúng ngữ cảnh",
};

// Renders only real data from SpeakingSessionOut.evaluation -- never
// fabricates a score, and never shows a pronunciation/accent criterion
// (there is none in the rubric: a text transcript carries no acoustic
// information, see backend session_evaluation_service.py's own docstring).
export function SessionEvaluationPanel({
  evaluation,
  evaluationError,
  isRetrying,
  retryError,
  onRetry,
}: {
  evaluation: SpeakingSessionEvaluation | null;
  evaluationError: string | null;
  isRetrying: boolean;
  retryError: string | null;
  onRetry: () => void;
}) {
  if (isRetrying) {
    return (
      <div className="rounded-2xl border border-slate-200 bg-white p-6 shadow-xs text-center space-y-2">
        <div className="mx-auto h-8 w-8 rounded-full border-4 border-indigo-200 border-t-indigo-600 animate-spin" />
        <p className="text-xs font-semibold text-slate-600">AI đang đánh giá phiên hội thoại...</p>
      </div>
    );
  }

  if (evaluationError) {
    return (
      <div className="rounded-2xl border border-rose-200 bg-rose-50 p-6 space-y-3">
        <div className="flex items-center gap-2 text-rose-700">
          <AlertCircle className="h-5 w-5" />
          <h3 className="font-bold text-sm">Không thể đánh giá phiên này</h3>
        </div>
        <p className="text-xs text-rose-800">{evaluationError}</p>
        <Button size="sm" onClick={onRetry} className="gap-1.5">
          <RotateCcw className="h-3.5 w-3.5" />
          Thử đánh giá lại
        </Button>
        {retryError && <p className="text-xs text-rose-700">{retryError}</p>}
      </div>
    );
  }

  if (!evaluation) {
    // Genuinely nothing to evaluate (session ended with zero completed
    // learner turns, e.g. right after the opening line) -- not an error,
    // see backend NoTurnsToEvaluateError's own docstring.
    return (
      <div className="rounded-2xl border border-slate-200 bg-slate-50 p-6 text-xs text-slate-500">
        Phiên này chưa có lượt nói nào được hoàn tất, nên chưa có dữ liệu để đánh giá.
      </div>
    );
  }

  return (
    <div className="space-y-4">
      <div className="rounded-2xl border border-indigo-200 bg-gradient-to-r from-indigo-900 via-indigo-800 to-indigo-900 p-6 text-white shadow-md">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-6">
          <div className="space-y-2">
            <Badge variant="info" className="text-xs">
              Đánh giá phiên hội thoại
            </Badge>
            <p className="text-xs text-indigo-200 leading-relaxed max-w-xl">
              {evaluation.overallSummary}
            </p>
          </div>
          <div className="flex flex-col items-center justify-center rounded-2xl bg-white/10 p-5 backdrop-blur-xs border border-white/20 shrink-0 text-center min-w-[140px]">
            <span className="text-xs uppercase tracking-wider font-semibold text-indigo-200">
              Điểm tổng kết
            </span>
            <div className="text-4xl font-extrabold text-amber-300 my-1">
              {evaluation.overallScore}
            </div>
            <span className="text-xs text-indigo-200">/ {evaluation.maxScore} điểm</span>
          </div>
        </div>
      </div>

      <div className="rounded-2xl border border-slate-200 bg-white p-6 shadow-xs space-y-4">
        <h3 className="font-bold text-slate-900 text-base">Đánh giá chi tiết theo tiêu chí</h3>
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
          {evaluation.rubricBreakdown.map((item) => (
            <div
              key={item.category}
              className="rounded-xl border border-slate-100 bg-slate-50 p-4 space-y-2"
            >
              <div className="flex items-center justify-between text-xs">
                <span className="font-bold text-slate-800">
                  {CATEGORY_LABELS[item.category] ?? item.category}
                </span>
                <span className="font-extrabold text-indigo-600">
                  {item.score} / {item.maxScore}
                </span>
              </div>
              <Progress value={(item.score / item.maxScore) * 100} className="h-2" />
              <p className="text-xs text-slate-500 leading-relaxed pt-1">{item.feedback}</p>
            </div>
          ))}
        </div>
      </div>

      <div className="grid grid-cols-1 sm:grid-cols-2 gap-6">
        <div className="rounded-2xl border border-emerald-200 bg-emerald-50/40 p-5 space-y-3">
          <h4 className="font-bold text-sm text-emerald-700 flex items-center gap-1.5">
            <CheckCircle2 className="h-4 w-4" />
            Mục tiêu đã đạt
          </h4>
          {evaluation.objectivesMet.length === 0 ? (
            <p className="text-xs text-slate-500">Chưa đạt mục tiêu nào.</p>
          ) : (
            <ul className="space-y-2 text-xs text-slate-700">
              {evaluation.objectivesMet.map((o, i) => (
                <li key={i} className="flex items-start gap-2">
                  <span className="text-emerald-600 font-bold">•</span>
                  <span>{o}</span>
                </li>
              ))}
            </ul>
          )}
        </div>
        <div className="rounded-2xl border border-amber-200 bg-amber-50/40 p-5 space-y-3">
          <h4 className="font-bold text-sm text-amber-700 flex items-center gap-1.5">
            <XCircle className="h-4 w-4" />
            Mục tiêu chưa đạt
          </h4>
          {evaluation.objectivesNotMet.length === 0 ? (
            <p className="text-xs text-slate-500">Đã đạt mọi mục tiêu luyện tập.</p>
          ) : (
            <ul className="space-y-2 text-xs text-slate-700">
              {evaluation.objectivesNotMet.map((o, i) => (
                <li key={i} className="flex items-start gap-2">
                  <span className="text-amber-600 font-bold">•</span>
                  <span>{o}</span>
                </li>
              ))}
            </ul>
          )}
        </div>
      </div>

      {evaluation.suggestions.length > 0 && (
        <div className="rounded-2xl border border-slate-200 bg-white p-6 shadow-xs space-y-2">
          <h3 className="font-bold text-slate-900 text-base">Gợi ý cải thiện</h3>
          <ul className="space-y-2 text-xs text-slate-700">
            {evaluation.suggestions.map((s, i) => (
              <li key={i} className="flex items-start gap-2">
                <span className="text-indigo-500 font-bold">•</span>
                <span>{s}</span>
              </li>
            ))}
          </ul>
        </div>
      )}

      {evaluation.naturalPhrasingExamples.length > 0 && (
        <div className="rounded-2xl border border-slate-200 bg-white p-6 shadow-xs space-y-2">
          <h3 className="font-bold text-slate-900 text-base">Câu nói tự nhiên hơn</h3>
          <ul className="space-y-2 text-xs text-slate-700">
            {evaluation.naturalPhrasingExamples.map((s, i) => (
              <li key={i} className="flex items-start gap-2">
                <span className="text-indigo-500 font-bold">•</span>
                <span>{s}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}
