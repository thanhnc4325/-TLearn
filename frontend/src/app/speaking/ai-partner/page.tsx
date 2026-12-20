"use client";

import { useEffect, useRef } from "react";
import Link from "next/link";
import {
  Mic,
  Square,
  Send,
  RotateCcw,
  AlertCircle,
  Clock,
  Volume2,
  VolumeX,
  LogOut,
  Mic2,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent } from "@/components/ui/card";
import { Footer } from "@/components/layout/Footer";
import { useSpeakingConversation } from "@/features/speaking/useSpeakingConversation";
import { SessionEvaluationPanel } from "@/features/speaking/SessionEvaluationPanel";
import type { CourseLevel } from "@/types/course";

function formatSeconds(sec: number) {
  const mins = Math.floor(sec / 60);
  const s = sec % 60;
  return `${mins}:${s < 10 ? "0" : ""}${s}`;
}

const LEVEL_LABELS: Record<CourseLevel, string> = {
  beginner: "Cơ bản",
  intermediate: "Trung cấp",
  advanced: "Cao cấp",
};

export default function SpeakingAiPartnerPage() {
  const {
    topic,
    setTopic,
    level,
    setLevel,
    sessionPhase,
    startError,
    session,
    startSession,

    micPhase,
    recordingSeconds,
    micError,
    startRecording,
    stopRecording,
    canRecord,

    turnPhase,
    turnError,
    pollTimedOut,
    pollTakingLong,
    canSubmitTurn,
    submitTurn,
    retryPollNow,

    playingTurnId,
    audioPlaybackError,
    playTurnAudio,
    stopAudio,

    isRetryingEvaluation,
    retryEvaluationError,
    retryEvaluationNow,

    endSession,
    startOver,
  } = useSpeakingConversation();

  const transcriptEndRef = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    transcriptEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [session?.turns.length]);

  const isRecording = micPhase === "recording";
  const isProcessingTurn = turnPhase === "uploading" || turnPhase === "processing";

  return (
    <div className="flex flex-col min-h-screen">
      <div className="flex-1 bg-slate-50 py-8">
        <div className="mx-auto max-w-3xl px-4 sm:px-6 lg:px-8 space-y-6">
          <div className="flex items-center justify-between">
            <Link
              href="/speaking"
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50"
            >
              <Mic2 className="h-3.5 w-3.5" />
              Luyện nói tự do (1 lượt)
            </Link>
            {session && sessionPhase === "active" && (
              <Button
                size="sm"
                variant="outline"
                onClick={() => void endSession()}
                className="gap-1.5 text-xs"
              >
                <LogOut className="h-3.5 w-3.5" />
                Kết thúc phiên
              </Button>
            )}
          </div>

          <div className="rounded-2xl border border-slate-200 bg-white p-6 shadow-xs space-y-3">
            <div className="flex items-center justify-between">
              <Badge variant="destructive" className="text-xs">
                AI Speaking Partner
              </Badge>
            </div>
            <h1 className="text-xl sm:text-2xl font-bold tracking-tight text-slate-900">
              Luyện hội thoại với AI
            </h1>
            <p className="text-xs text-slate-500 leading-relaxed">
              Chọn chủ đề và trình độ — AI sẽ chuẩn bị một tình huống nhập vai, mở đầu hội
              thoại, và phản hồi theo đúng ngữ cảnh mỗi lượt bạn nói.
            </p>
          </div>

          {/* --- Topic/level selection --- */}
          {sessionPhase === "selecting" && (
            <Card>
              <CardContent className="p-6 space-y-5">
                <div className="space-y-1.5">
                  <label htmlFor="ai-partner-topic" className="text-xs font-semibold text-slate-700">
                    Chủ đề hội thoại
                  </label>
                  <input
                    id="ai-partner-topic"
                    type="text"
                    value={topic}
                    onChange={(e) => setTopic(e.target.value)}
                    placeholder="Ví dụ: Ordering food at a restaurant"
                    className="w-full rounded-xl border border-slate-200 p-3 text-sm text-slate-800 focus:border-indigo-500 focus:outline-none"
                  />
                </div>
                <div className="space-y-1.5">
                  <span className="text-xs font-semibold text-slate-700">Trình độ</span>
                  <div className="flex gap-2">
                    {(Object.keys(LEVEL_LABELS) as CourseLevel[]).map((lvl) => (
                      <button
                        key={lvl}
                        onClick={() => setLevel(lvl)}
                        className={`flex-1 rounded-xl border px-3 py-2.5 text-xs font-semibold transition-colors cursor-pointer ${
                          level === lvl
                            ? "border-indigo-500 bg-indigo-50 text-indigo-700"
                            : "border-slate-200 text-slate-600 hover:border-slate-300"
                        }`}
                      >
                        {LEVEL_LABELS[lvl]}
                      </button>
                    ))}
                  </div>
                </div>
                <Button
                  onClick={() => void startSession()}
                  disabled={!topic.trim()}
                  className="w-full bg-indigo-600 hover:bg-indigo-700 text-white"
                >
                  Bắt đầu hội thoại
                </Button>
              </CardContent>
            </Card>
          )}

          {sessionPhase === "starting" && (
            <Card>
              <CardContent className="p-8 text-center space-y-3">
                <div className="mx-auto h-10 w-10 rounded-full border-4 border-indigo-200 border-t-indigo-600 animate-spin" />
                <p className="text-sm font-semibold text-slate-700">
                  AI đang chuẩn bị tình huống, vai trò và mục tiêu luyện tập...
                </p>
              </CardContent>
            </Card>
          )}

          {sessionPhase === "start_error" && (
            <Card>
              <CardContent className="p-6 space-y-3">
                <div className="flex items-center gap-2 text-rose-700">
                  <AlertCircle className="h-5 w-5" />
                  <h3 className="font-bold text-sm">Không thể bắt đầu phiên</h3>
                </div>
                <p className="text-xs text-rose-800">{startError}</p>
                <Button size="sm" onClick={() => void startSession()} className="gap-1.5">
                  <RotateCcw className="h-3.5 w-3.5" />
                  Thử lại
                </Button>
              </CardContent>
            </Card>
          )}

          {/* --- Active / ended conversation --- */}
          {session && (sessionPhase === "active" || sessionPhase === "ended") && (
            <>
              <Card>
                <CardContent className="p-5 space-y-2">
                  <div className="flex items-center justify-between">
                    <span className="text-xs font-bold uppercase tracking-wide text-indigo-600">
                      {session.scenario.aiRole} ↔ {session.scenario.learnerRole}
                    </span>
                    <Badge variant="secondary" className="text-xs">
                      {LEVEL_LABELS[session.level]}
                    </Badge>
                  </div>
                  <p className="text-xs text-slate-600">{session.scenario.scenarioDescription}</p>
                  {sessionPhase === "ended" && (
                    <p className="text-xs font-semibold text-emerald-700 pt-1">
                      Phiên đã kết thúc{session.endReason ? ` (${session.endReason})` : ""}.
                    </p>
                  )}
                </CardContent>
              </Card>

              <div className="space-y-3">
                {session.turns.map((turn) => (
                  <div
                    key={turn.id}
                    className={`flex ${turn.role === "assistant" ? "justify-start" : "justify-end"}`}
                  >
                    <div
                      className={`max-w-[80%] rounded-2xl px-4 py-3 text-sm shadow-xs ${
                        turn.role === "assistant"
                          ? "bg-white border border-slate-200 text-slate-800"
                          : "bg-indigo-600 text-white"
                      }`}
                    >
                      {turn.status === "processing" && (
                        <span className="text-xs italic opacity-70">Đang xử lý...</span>
                      )}
                      {turn.status === "failed" && (
                        <span className="text-xs text-rose-500">
                          {turn.processingError || "Không thể xử lý lượt này."}
                        </span>
                      )}
                      {turn.status === "completed" && (
                        <div className="flex items-start gap-2">
                          <p className="whitespace-pre-wrap">{turn.content}</p>
                          {turn.hasAudio && turn.role === "assistant" && (
                            <button
                              onClick={() =>
                                playingTurnId === turn.id
                                  ? stopAudio()
                                  : void playTurnAudio(session.id, turn)
                              }
                              className="shrink-0 text-indigo-600 hover:text-indigo-800 cursor-pointer"
                              aria-label="Phát âm thanh"
                            >
                              {playingTurnId === turn.id ? (
                                <VolumeX className="h-4 w-4" />
                              ) : (
                                <Volume2 className="h-4 w-4" />
                              )}
                            </button>
                          )}
                        </div>
                      )}
                    </div>
                  </div>
                ))}
                <div ref={transcriptEndRef} />
              </div>

              {audioPlaybackError && (
                <p className="text-xs text-amber-600 text-center">{audioPlaybackError}</p>
              )}

              {sessionPhase === "active" && (
                <Card>
                  <CardContent className="p-5 space-y-4">
                    {micError && (
                      <div className="rounded-xl border border-rose-200 bg-rose-50 p-3 text-xs text-rose-700 flex items-start gap-2">
                        <AlertCircle className="h-4 w-4 shrink-0 mt-0.5" />
                        <span>{micError}</span>
                      </div>
                    )}

                    {!isProcessingTurn && (
                      <div className="flex flex-col items-center gap-3">
                        <div
                          className={`flex h-20 w-20 items-center justify-center rounded-full border-4 transition-all ${
                            isRecording
                              ? "border-rose-500 bg-rose-50 animate-pulse ring-8 ring-rose-100"
                              : "border-indigo-100 bg-indigo-50 text-indigo-600"
                          }`}
                        >
                          <Mic className={`h-8 w-8 ${isRecording ? "text-rose-600" : "text-indigo-600"}`} />
                        </div>
                        <div className="font-mono text-base font-bold text-slate-800">
                          {formatSeconds(recordingSeconds)}
                        </div>
                        {!isRecording ? (
                          <Button
                            onClick={() => void startRecording()}
                            disabled={!canRecord || micPhase === "requesting"}
                            className="bg-indigo-600 hover:bg-indigo-700 text-white gap-2"
                          >
                            <Mic className="h-4 w-4" />
                            {micPhase === "recorded" ? "Ghi âm lại" : "Nói lượt của bạn"}
                          </Button>
                        ) : (
                          <Button onClick={stopRecording} variant="destructive" className="gap-2">
                            <Square className="h-4 w-4 fill-white" />
                            Dừng ghi âm
                          </Button>
                        )}
                        {micPhase === "recorded" && (
                          <Button
                            onClick={() => void submitTurn()}
                            disabled={!canSubmitTurn}
                            className="w-full bg-emerald-600 hover:bg-emerald-700 text-white gap-1.5"
                          >
                            <Send className="h-4 w-4" />
                            Gửi lượt nói
                          </Button>
                        )}
                      </div>
                    )}

                    {isProcessingTurn && (
                      <div className="text-center space-y-2 py-2">
                        <div className="mx-auto h-8 w-8 rounded-full border-4 border-indigo-200 border-t-indigo-600 animate-spin" />
                        <p className="text-xs font-semibold text-slate-600">
                          {turnPhase === "uploading"
                            ? "Đang gửi bản ghi âm..."
                            : "Đang nhận dạng giọng nói và chờ AI phản hồi..."}
                        </p>
                        {pollTakingLong && !pollTimedOut && (
                          <p className="text-xs text-amber-600 flex items-center justify-center gap-1.5">
                            <Clock className="h-3.5 w-3.5" />
                            Quá trình này đang mất nhiều thời gian hơn bình thường...
                          </p>
                        )}
                        {pollTimedOut && (
                          <div className="space-y-2">
                            <p className="text-xs text-amber-700">
                              Chưa nhận được kết quả sau một thời gian dài.
                            </p>
                            <Button size="sm" variant="outline" onClick={retryPollNow}>
                              Kiểm tra lại
                            </Button>
                          </div>
                        )}
                      </div>
                    )}

                    {turnPhase === "error" && turnError && (
                      <div className="rounded-xl border border-rose-200 bg-rose-50 p-3 text-xs text-rose-700 flex items-start gap-2">
                        <AlertCircle className="h-4 w-4 shrink-0 mt-0.5" />
                        <span>{turnError}</span>
                      </div>
                    )}
                  </CardContent>
                </Card>
              )}

              {sessionPhase === "ended" && (
                <>
                  <SessionEvaluationPanel
                    evaluation={session.evaluation}
                    evaluationError={session.evaluationError}
                    isRetrying={isRetryingEvaluation}
                    retryError={retryEvaluationError}
                    onRetry={() => void retryEvaluationNow()}
                  />
                  <div className="flex justify-end">
                    <Button onClick={startOver} variant="outline" size="sm" className="gap-1.5">
                      <RotateCcw className="h-3.5 w-3.5" />
                      Luyện phiên mới
                    </Button>
                  </div>
                </>
              )}
            </>
          )}
        </div>
      </div>
      <Footer />
    </div>
  );
}
