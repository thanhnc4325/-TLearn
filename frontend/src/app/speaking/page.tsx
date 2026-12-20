"use client";

import { useState } from "react";
import Link from "next/link";
import { Mic, Square, Send, RotateCcw, AlertCircle, Clock, BookOpen, History, Sparkles } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Footer } from "@/components/layout/Footer";
import { useSpeakingPractice } from "@/features/speaking/useSpeakingPractice";
import { TeacherRescorePanel } from "@/features/speaking/TeacherRescorePanel";
import { ModelSelector } from "@/features/speaking/ModelSelector";
import { submitBlocked, type SelectorStatus } from "@/lib/model-selector-state";
import { SpeakingResultPanel } from "@/features/speaking/SpeakingResultPanel";
import { ReviewProgressCard } from "@/features/speaking-review/StudentReviewProgress";

function formatSeconds(sec: number) {
  const mins = Math.floor(sec / 60);
  const s = sec % 60;
  return `${mins}:${s < 10 ? "0" : ""}${s}`;
}

export default function SpeakingPracticePage() {
  const {
    topic,
    setTopic,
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
  } = useSpeakingPractice();
  const [selectorStatus, setSelectorStatus] = useState<SelectorStatus>("off");

  const showRecorder = submitPhase === "idle" || submitPhase === "error";
  const isRecording = micPhase === "recording";
  const isProcessing = submitPhase === "uploading" || submitPhase === "processing";

  return (
    <div className="flex flex-col min-h-screen">
      <div className="flex-1 bg-slate-50 py-8">
        <div className="mx-auto max-w-4xl px-4 sm:px-6 lg:px-8 space-y-6">
          <div className="flex flex-wrap items-center justify-end gap-2">
            <Link
              href="/speaking/ai-partner"
              className="inline-flex items-center gap-1.5 rounded-lg border border-indigo-200 bg-indigo-50 px-3 py-2 text-xs font-semibold text-indigo-700 hover:bg-indigo-100"
            >
              <Sparkles className="h-3.5 w-3.5" />
              Hội thoại với AI (mới)
            </Link>
            <Link
              href="/speaking/practice"
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50"
            >
              <BookOpen className="h-3.5 w-3.5" />
              Luyện theo chủ đề có sẵn
            </Link>
            <Link
              href="/speaking/history"
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50"
            >
              <History className="h-3.5 w-3.5" />
              Lịch sử
            </Link>
          </div>
          <div className="rounded-2xl border border-slate-200 bg-white p-6 shadow-xs space-y-3">
            <div className="flex items-center justify-between">
              <Badge variant="destructive" className="text-xs">
                Luyện Nói (Speaking)
              </Badge>
              <span className="text-xs font-bold text-slate-600">Thang điểm: 100</span>
            </div>
            <h1 className="text-xl sm:text-2xl font-bold tracking-tight text-slate-900">
              Luyện nói tự do với AI
            </h1>
            <p className="text-xs text-slate-500 leading-relaxed">
              Nhập chủ đề bạn muốn luyện nói, ghi âm câu trả lời trong khoảng 45-60 giây, và nhận
              đánh giá thật từ hệ thống (Vosk nhận dạng giọng nói + AI chấm điểm theo 4 tiêu chí:
              nội dung, ngữ pháp, từ vựng, mạch lạc).
            </p>
          </div>

          {showRecorder && (
            <div className="rounded-2xl border border-slate-200 bg-white p-6 shadow-xs space-y-5">
              <div className="space-y-1.5">
                <label htmlFor="speaking-topic" className="text-xs font-semibold text-slate-700">
                  Chủ đề bài nói
                </label>
                <input
                  id="speaking-topic"
                  type="text"
                  value={topic}
                  onChange={(e) => setTopic(e.target.value)}
                  placeholder="Ví dụ: My last weekend"
                  className="w-full rounded-xl border border-slate-200 p-3 text-sm text-slate-800 focus:border-indigo-500 focus:outline-none"
                />
              </div>

              <div className="py-4 flex flex-col items-center justify-center">
                <div
                  className={`flex h-28 w-28 items-center justify-center rounded-full border-4 transition-all ${
                    isRecording
                      ? "border-rose-500 bg-rose-50 animate-pulse ring-8 ring-rose-100"
                      : "border-indigo-100 bg-indigo-50 text-indigo-600"
                  }`}
                >
                  <Mic className={`h-12 w-12 ${isRecording ? "text-rose-600" : "text-indigo-600"}`} />
                </div>
                <div className="mt-4 font-mono text-xl font-bold text-slate-800">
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
                    size="lg"
                    disabled={micPhase === "requesting"}
                    className="bg-indigo-600 hover:bg-indigo-700 text-white px-6 gap-2"
                  >
                    <Mic className="h-4 w-4" />
                    <span>{audioUrl ? "Ghi âm lại" : "Bắt đầu ghi âm"}</span>
                  </Button>
                ) : (
                  <Button onClick={stopRecording} size="lg" variant="destructive" className="px-6 gap-2">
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
              <SpeakingResultPanel submission={submission} pronunciation={pronunciation} />
              <TeacherRescorePanel submissionId={submission.id} />
              <div className="flex justify-end pt-2">
                <Button onClick={startOver} variant="outline" size="sm" className="gap-1.5">
                  <RotateCcw className="h-3.5 w-3.5" />
                  <span>Luyện bài mới</span>
                </Button>
              </div>
            </div>
          )}
        </div>
      </div>
      <Footer />
    </div>
  );
}
