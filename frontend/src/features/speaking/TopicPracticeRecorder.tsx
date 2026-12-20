"use client";

import { useState } from "react";
import { Mic, Square, Send, RotateCcw, AlertCircle, Clock } from "lucide-react";
import { Button } from "@/components/ui/button";
import { useSpeakingPractice } from "@/features/speaking/useSpeakingPractice";
import { TeacherRescorePanel } from "@/features/speaking/TeacherRescorePanel";
import { ModelSelector } from "@/features/speaking/ModelSelector";
import { submitBlocked, type SelectorStatus } from "@/lib/model-selector-state";
import { SpeakingResultPanel } from "@/features/speaking/SpeakingResultPanel";
import { ReviewProgressCard } from "@/features/speaking-review/StudentReviewProgress";
import { SamplePronunciationButton } from "@/features/speaking/SamplePronunciationButton";

function formatSeconds(sec: number) {
  const mins = Math.floor(sec / 60);
  const s = sec % 60;
  return `${mins}:${s < 10 ? "0" : ""}${s}`;
}

/**
 * Reference-bound recorder for the Speaking Practice content catalog
 * (category -> topic -> sentence/question -> record). Reuses the exact
 * same hook (useSpeakingPractice) and backend contract as the free-topic
 * /speaking page — only the reference metadata differs. Deliberately a
 * separate component rather than modifying app/speaking/page.tsx, so the
 * existing free-topic flow stays byte-for-byte unchanged
 * (LOCAL-SPEAKUP-INTEGRATION, Phase E4).
 */
export function TopicPracticeRecorder({
  topic,
  referenceText,
  sentenceId,
  questionId,
}: {
  topic: string;
  referenceText?: string;
  sentenceId?: string;
  questionId?: string;
}) {
  const {
    micPhase,
    recordingSeconds,
    audioUrl,
    micError,
    startRecording,
    stopRecording,
    submitPhase,
    submission,
    pronunciation,
    submitError,
    pollTimedOut,
    pollTakingLong,
    canSubmit,
    submit,
    retryPollNow,
    startOver,
    modelOptionId,
    setModelOptionId,
  } = useSpeakingPractice({ initialTopic: topic, sentenceId, questionId });
  const [selectorStatus, setSelectorStatus] = useState<SelectorStatus>("off");

  const showRecorder = submitPhase === "idle" || submitPhase === "error";
  const isRecording = micPhase === "recording";
  const isProcessing = submitPhase === "uploading" || submitPhase === "processing";
  // a reference SENTENCE is read aloud; a reference question is answered freely and keeps the original box
  const isReadAloud = Boolean(sentenceId) && !questionId;

  return (
    <div className="space-y-4">
      {referenceText && showRecorder && isReadAloud && (
        // Read-aloud exercise (a reference sentence): large sentence, sample pronunciation from the device's English voice, three short steps.
        <section aria-labelledby="speaking-reference-label" className="rounded-xl border border-indigo-200 bg-indigo-50 p-4 sm:p-5 space-y-4">
          <div className="space-y-2">
            <h2 id="speaking-reference-label" className="text-xs font-semibold text-indigo-700 uppercase tracking-wide">
              Câu mẫu luyện nói
            </h2>
            <p lang="en" className="text-xl sm:text-2xl font-semibold leading-snug text-indigo-950 break-words [overflow-wrap:anywhere]">
              {referenceText}
            </p>
          </div>
          <SamplePronunciationButton text={referenceText} />
          <div className="space-y-2 border-t border-indigo-100 pt-3">
            <p className="text-sm leading-relaxed text-indigo-900">
              Hãy nhấn nút nghe để tham khảo cách phát âm. Sau đó luyện đọc câu mẫu và nhấn Bắt đầu ghi âm để lưu
              giọng nói của bạn.
            </p>
            <ol className="grid gap-2 text-sm text-indigo-900 sm:grid-cols-3">
              {["Nghe câu mẫu", "Luyện đọc theo phát âm", "Ghi âm giọng nói của bạn"].map((step, i) => (
                <li key={step} className="flex items-center gap-2 rounded-lg bg-white/70 px-3 py-2">
                  <span aria-hidden="true" className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-indigo-600 text-xs font-bold text-white">
                    {i + 1}
                  </span>
                  <span>{step}</span>
                </li>
              ))}
            </ol>
          </div>
        </section>
      )}

      {referenceText && showRecorder && !isReadAloud && (
        <div className="rounded-xl border border-indigo-200 bg-indigo-50 p-4 space-y-1">
          <span className="text-xs font-semibold text-indigo-700 uppercase tracking-wide">
            Nội dung tham chiếu
          </span>
          <p className="text-sm text-indigo-900 leading-relaxed">{referenceText}</p>
        </div>
      )}

      {showRecorder && (
        <div className="rounded-2xl border border-slate-200 bg-white p-6 shadow-xs space-y-5">
          <div className="py-2 flex flex-col items-center justify-center">
            <div
              className={`flex h-24 w-24 items-center justify-center rounded-full border-4 transition-all ${
                isRecording
                  ? "border-rose-500 bg-rose-50 animate-pulse ring-8 ring-rose-100"
                  : "border-indigo-100 bg-indigo-50 text-indigo-600"
              }`}
            >
              <Mic className={`h-10 w-10 ${isRecording ? "text-rose-600" : "text-indigo-600"}`} />
            </div>
            <div className="mt-3 font-mono text-lg font-bold text-slate-800">
              {formatSeconds(recordingSeconds)}
            </div>
            {isRecording && (
              <span className="mt-1 text-xs font-semibold text-rose-600 animate-pulse">
                ● Đang ghi âm...
              </span>
            )}
          </div>

          {micError && (
            <div className="rounded-xl border border-rose-200 bg-rose-50 p-3 text-xs text-rose-700 flex items-start gap-2">
              <AlertCircle className="h-4 w-4 shrink-0 mt-0.5" />
              <span>{micError}</span>
            </div>
          )}

          <div className="flex items-center justify-center gap-3">
            {!isRecording ? (
              <Button
                onClick={startRecording}
                disabled={micPhase === "requesting"}
                className="min-h-[44px] bg-indigo-600 hover:bg-indigo-700 text-white px-6 gap-2"
              >
                <Mic className="h-4 w-4" />
                <span>{audioUrl ? "Ghi âm lại" : "Bắt đầu ghi âm"}</span>
              </Button>
            ) : (
              <Button onClick={stopRecording} variant="destructive" className="min-h-[44px] px-6 gap-2">
                <Square className="h-4 w-4 fill-white" />
                <span>Dừng ghi âm</span>
              </Button>
            )}
          </div>

          {audioUrl && !isRecording && (
            <div className="rounded-xl border border-slate-200 bg-slate-50 p-4 space-y-3">
              <span className="text-xs font-semibold text-slate-700">Nghe lại bản thu âm:</span>
              <audio src={audioUrl} controls className="w-full h-10" />
              <ModelSelector value={modelOptionId} onChange={setModelOptionId} onStatus={setSelectorStatus} />
              <Button
                onClick={submit}
                disabled={!canSubmit || submitBlocked(selectorStatus, modelOptionId)}
                className="w-full bg-emerald-600 hover:bg-emerald-700 text-white shadow-xs gap-1.5"
              >
                <Send className="h-4 w-4" />
                <span>Nộp bài nói để AI đánh giá</span>
              </Button>
            </div>
          )}

          {submitPhase === "error" && submitError && (
            <div className="rounded-xl border border-rose-200 bg-rose-50 p-3 text-xs text-rose-700 flex items-start gap-2">
              <AlertCircle className="h-4 w-4 shrink-0 mt-0.5" />
              <span>{submitError}</span>
            </div>
          )}
        </div>
      )}

      {isProcessing && (
        <div className="rounded-2xl border border-slate-200 bg-white p-8 shadow-xs text-center space-y-3">
          <div className="mx-auto h-10 w-10 rounded-full border-4 border-indigo-200 border-t-indigo-600 animate-spin" />
          <p className="text-sm font-semibold text-slate-700">
            {submitPhase === "uploading" ? "Đang gửi bản ghi âm..." : "Đang xử lý bài nói..."}
          </p>
          {pollTakingLong && !pollTimedOut && (
            <p className="text-xs text-amber-600 flex items-center justify-center gap-1.5">
              <Clock className="h-3.5 w-3.5" />
              Quá trình này đang mất nhiều thời gian hơn bình thường, vui lòng tiếp tục chờ...
            </p>
          )}
          {pollTimedOut && (
            <div className="space-y-2 pt-1">
              <p className="text-xs text-amber-700">
                Chưa nhận được kết quả sau một thời gian dài. Bạn có thể kiểm tra lại hoặc thử lại
                sau.
              </p>
              <Button size="sm" variant="outline" onClick={retryPollNow}>
                Kiểm tra lại
              </Button>
            </div>
          )}
        </div>
      )}

      {submitPhase === "failed" && submission && (
        <div className="rounded-2xl border border-rose-200 bg-rose-50 p-6 shadow-xs space-y-3">
          <div className="flex items-center gap-2 text-rose-700">
            <AlertCircle className="h-5 w-5" />
            <h3 className="font-bold text-sm">Xử lý bài nói thất bại</h3>
          </div>
          <p className="text-xs text-rose-800">
            {submission.processingError ||
              "Hệ thống không thể xử lý bản ghi âm này. Vui lòng ghi âm lại và thử lại."}
          </p>
          <Button size="sm" onClick={startOver} className="gap-1.5">
            <RotateCcw className="h-3.5 w-3.5" />
            <span>Ghi âm lại</span>
          </Button>
          <ReviewProgressCard submissionId={submission.id} />
        </div>
      )}

      {submitPhase === "completed" && submission && (
        <div className="space-y-4">
          <ReviewProgressCard submissionId={submission.id} />
          {submission.textComparison && !submission.evaluation?.scoring && (
            <div className="rounded-2xl border border-sky-200 bg-sky-50 p-5 space-y-3">
              <h3 className="font-bold text-sm text-sky-900">So sánh văn bản (không phải điểm phát âm)</h3>
              <p className="text-xs text-sky-700 leading-relaxed">
                {submission.textComparison.note}
              </p>
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-xs">
                <div className="rounded-lg bg-white border border-sky-100 p-3">
                  <span className="font-semibold text-slate-700">Transcript nhận dạng:</span>
                  <p className="mt-1 text-slate-600">{submission.textComparison.transcript}</p>
                </div>
                <div className="rounded-lg bg-white border border-sky-100 p-3">
                  <span className="font-semibold text-slate-700">Câu tham chiếu:</span>
                  <p className="mt-1 text-slate-600">{submission.textComparison.referenceText}</p>
                </div>
              </div>
              <div className="flex items-center gap-2 text-xs">
                <span className="font-semibold text-slate-700">Độ tương đồng văn bản:</span>
                <span className="font-bold text-sky-700">
                  {Math.round(submission.textComparison.textSimilarity * 100)}%
                </span>
              </div>
              {submission.textComparison.wordsMissing.length > 0 && (
                <p className="text-xs text-slate-600">
                  <span className="font-semibold">Từ còn thiếu: </span>
                  {submission.textComparison.wordsMissing.join(", ")}
                </p>
              )}
              {submission.textComparison.wordsDifferent.length > 0 && (
                <p className="text-xs text-slate-600">
                  <span className="font-semibold">Từ khác biệt: </span>
                  {submission.textComparison.wordsDifferent.join(", ")}
                </p>
              )}
            </div>
          )}
          <SpeakingResultPanel submission={submission} pronunciation={pronunciation} />
          <TeacherRescorePanel submissionId={submission.id} />
          <div className="flex justify-end pt-2">
            <Button onClick={startOver} variant="outline" size="sm" className="gap-1.5">
              <RotateCcw className="h-3.5 w-3.5" />
              <span>Luyện lại</span>
            </Button>
          </div>
        </div>
      )}
    </div>
  );
}
