"use client";

import { EvaluationModelLine } from "@/features/speaking/EvaluationModelLine";
import { ScoringVersionBadge } from "@/features/speaking/ScoringBreakdownView";
import { formatScore } from "@/lib/score-format";
import { useCallback, useEffect, useState } from "react";
import { useAsyncLoad } from "@/hooks/useAsyncLoad";
import Link from "next/link";
import { ChevronLeft, ChevronRight, ChevronLeft as ChevronLeftIcon } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Footer } from "@/components/layout/Footer";
import { speakingService } from "@/services/speaking.service";
import { speakingContentService } from "@/services/speaking-content.service";
import { speakingConversationService } from "@/services/speaking-conversation.service";
import type { SpeakingSubmissionHistoryItem, SpeakingSubmissionStatus } from "@/types/speaking";
import type { SpeakingSessionHistoryItem, SpeakingSession } from "@/types/speaking-session";
import { SessionEvaluationPanel } from "@/features/speaking/SessionEvaluationPanel";
import { ReviewStatusBadge } from "@/features/speaking-review/ReviewParts";
import { ReviewProgressCard } from "@/features/speaking-review/StudentReviewProgress";

const PAGE_SIZE = 10;

const STATUS_LABEL: Record<SpeakingSubmissionStatus, string> = {
  processing: "Đang xử lý",
  completed: "Hoàn thành",
  failed: "Thất bại",
};

const STATUS_VARIANT: Record<SpeakingSubmissionStatus, "info" | "success" | "destructive"> = {
  processing: "info",
  completed: "success",
  failed: "destructive",
};

function formatDate(iso: string) {
  try {
    return new Date(iso).toLocaleString("vi-VN");
  } catch {
    return iso;
  }
}

export default function SpeakingHistoryPage() {
  const [page, setPage] = useState(1);
  const [expandedId, setExpandedId] = useState<string | null>(null);
  const [topicTitleById, setTopicTitleById] = useState<Record<string, string>>({});

  // AI Speaking Partner conversation history — separate backend resource
  // (GET /speaking/sessions/history) from the pronunciation-submission
  // history above; own loading/pagination state, same page.
  const [sessionPage, setSessionPage] = useState(1);
  const [expandedSessionId, setExpandedSessionId] = useState<string | null>(null);

  const fetchHistory = useCallback(() => speakingService.getHistory(page, PAGE_SIZE), [page]);
  const {
    data: historyData,
    error,
    loading: isLoading,
  } = useAsyncLoad(fetchHistory, "Không thể tải lịch sử luyện tập.");
  const items: SpeakingSubmissionHistoryItem[] = historyData?.items ?? [];
  const totalPages = historyData?.pageInfo.totalPages ?? 0;

  // Best-effort topic-title lookup for rows that have a topicId -- never
  // blocks or fails the history list itself if a lookup fails. Re-fetches on
  // every page change rather than tracking a cache (each lookup is a cheap
  // idempotent GET).
  useEffect(() => {
    if (!historyData) return;
    let cancelled = false;
    historyData.items.forEach((item) => {
      if (!item.topicId) return;
      const topicId = item.topicId;
      speakingContentService
        .getTopic(topicId)
        .then((topic) => {
          if (!cancelled) {
            setTopicTitleById((prev) => ({ ...prev, [topicId]: topic.title }));
          }
        })
        .catch(() => undefined);
    });
    return () => {
      cancelled = true;
    };
  }, [historyData]);

  const fetchSessions = useCallback(
    () => speakingConversationService.getHistory(sessionPage, PAGE_SIZE),
    [sessionPage]
  );
  const {
    data: sessionData,
    error: sessionError,
    loading: isSessionLoading,
  } = useAsyncLoad(fetchSessions, "Không thể tải lịch sử hội thoại AI.");
  const sessionItems: SpeakingSessionHistoryItem[] = sessionData?.items ?? [];
  const sessionTotalPages = sessionData?.pageInfo.totalPages ?? 0;

  return (
    <div className="flex flex-col min-h-screen">
      <div className="flex-1 bg-slate-50 py-10">
        <div className="mx-auto max-w-4xl px-4 sm:px-6 lg:px-8">
          <Link
            href="/speaking/practice"
            className="flex w-fit items-center gap-1 text-xs font-medium text-slate-500 hover:text-slate-700 mb-4"
          >
            <ChevronLeftIcon className="h-3.5 w-3.5" />
            Speaking Practice
          </Link>
          <h1 className="text-2xl font-bold tracking-tight text-slate-900">
            Lịch sử luyện tập
          </h1>
          <p className="mt-1 text-sm text-slate-500 mb-8">
            Chỉ hiển thị các bài luyện nói của chính bạn.
          </p>

          {isLoading && (
            <div className="py-16 text-center text-sm text-slate-500">Đang tải lịch sử...</div>
          )}
          {!isLoading && error && (
            <div className="py-16 text-center text-sm text-red-600">{error}</div>
          )}
          {!isLoading && !error && items.length === 0 && (
            <div className="py-16 text-center text-sm text-slate-500">
              Bạn chưa có bài luyện nói nào.
            </div>
          )}

          {!isLoading && !error && items.length > 0 && (
            <>
              <div className="space-y-3">
                {items.map((item) => (
                  <div
                    key={item.id}
                    className="rounded-xl border border-slate-200 bg-white p-4 cursor-pointer hover:border-indigo-200"
                    onClick={() => setExpandedId(expandedId === item.id ? null : item.id)}
                  >
                    <div className="flex flex-wrap items-center justify-between gap-3">
                      <div className="min-w-0 space-y-0.5">
                        <p className="text-sm font-semibold text-slate-900">
                          {item.topicId && topicTitleById[item.topicId]
                            ? topicTitleById[item.topicId]
                            : item.topic}
                        </p>
                        <p className="text-xs text-slate-400">{formatDate(item.submittedAt)}</p>
                      </div>
                      <div className="flex flex-wrap items-center gap-2">
                        {item.overallScore !== null && (
                          <span className="text-sm font-bold text-indigo-600" data-testid="history-score">
                            {formatScore(item.overallScore)}/100
                          </span>
                        )}
                        {item.overallScore !== null && <ScoringVersionBadge version={item.scoringVersion ?? "legacy"} />}
                        {item.reviewStatus && <ReviewStatusBadge status={item.reviewStatus} />}
                        <Badge variant={STATUS_VARIANT[item.status]} className="text-xs">
                          {STATUS_LABEL[item.status]}
                        </Badge>
                      </div>
                    </div>
                    {expandedId === item.id && (
                      <div className="mt-3 space-y-3 border-t border-slate-100 pt-3" onClick={(e) => e.stopPropagation()}>
                        <SubmissionDetailInline submissionId={item.id} />
                        {item.reviewStatus && <ReviewProgressCard submissionId={item.id} full />}
                      </div>
                    )}
                  </div>
                ))}
              </div>

              {totalPages > 1 && (
                <div className="mt-6 flex items-center justify-center gap-3">
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={page <= 1}
                    onClick={() => setPage((p) => Math.max(1, p - 1))}
                  >
                    <ChevronLeft className="h-3.5 w-3.5" />
                  </Button>
                  <span className="text-xs text-slate-500">
                    Trang {page} / {totalPages}
                  </span>
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={page >= totalPages}
                    onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
                  >
                    <ChevronRight className="h-3.5 w-3.5" />
                  </Button>
                </div>
              )}
            </>
          )}

          <h2 className="text-xl font-bold tracking-tight text-slate-900 mt-12">
            Lịch sử hội thoại AI Speaking Partner
          </h2>
          <p className="mt-1 text-sm text-slate-500 mb-6">
            Các phiên luyện hội thoại với AI, tách riêng khỏi luyện phát âm từng câu phía trên.
          </p>

          {isSessionLoading && (
            <div className="py-16 text-center text-sm text-slate-500">Đang tải lịch sử hội thoại...</div>
          )}
          {!isSessionLoading && sessionError && (
            <div className="py-16 text-center text-sm text-red-600">{sessionError}</div>
          )}
          {!isSessionLoading && !sessionError && sessionItems.length === 0 && (
            <div className="py-16 text-center text-sm text-slate-500">
              Bạn chưa có phiên hội thoại AI Partner nào.{" "}
              <Link href="/speaking/ai-partner" className="font-semibold text-indigo-600 hover:underline">
                Bắt đầu luyện tập
              </Link>
            </div>
          )}

          {!isSessionLoading && !sessionError && sessionItems.length > 0 && (
            <>
              <div className="space-y-3">
                {sessionItems.map((item) => (
                  <div
                    key={item.id}
                    className="rounded-xl border border-slate-200 bg-white p-4 cursor-pointer hover:border-indigo-200"
                    onClick={() => setExpandedSessionId(expandedSessionId === item.id ? null : item.id)}
                  >
                    <div className="flex flex-wrap items-center justify-between gap-3">
                      <div className="min-w-0 space-y-0.5">
                        <p className="text-sm font-semibold text-slate-900">{item.topic}</p>
                        <p className="text-xs text-slate-400">
                          {formatDate(item.startedAt)} · {item.turnCount} lượt nói
                        </p>
                      </div>
                      <div className="flex flex-wrap items-center gap-2">
                        {item.overallScore !== null && (
                          <span className="text-sm font-bold text-indigo-600">
                            {item.overallScore}/{item.maxScore ?? 100}
                          </span>
                        )}
                        <Badge variant={item.status === "ended" ? "success" : "info"} className="text-xs">
                          {item.status === "ended" ? "Đã kết thúc" : "Đang diễn ra"}
                        </Badge>
                      </div>
                    </div>
                    {expandedSessionId === item.id && (
                      <div className="mt-3 pt-3 border-t border-slate-100">
                        <SessionDetailInline sessionId={item.id} />
                      </div>
                    )}
                  </div>
                ))}
              </div>

              {sessionTotalPages > 1 && (
                <div className="mt-6 flex items-center justify-center gap-3">
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={sessionPage <= 1}
                    onClick={() => setSessionPage((p) => Math.max(1, p - 1))}
                  >
                    <ChevronLeft className="h-3.5 w-3.5" />
                  </Button>
                  <span className="text-xs text-slate-500">
                    Trang {sessionPage} / {sessionTotalPages}
                  </span>
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={sessionPage >= sessionTotalPages}
                    onClick={() => setSessionPage((p) => Math.min(sessionTotalPages, p + 1))}
                  >
                    <ChevronRight className="h-3.5 w-3.5" />
                  </Button>
                </div>
              )}
            </>
          )}
        </div>
      </div>
      <Footer />
    </div>
  );
}

function SessionDetailInline({ sessionId }: { sessionId: string }) {
  const [session, setSession] = useState<SpeakingSession | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [isRetrying, setIsRetrying] = useState(false);
  const [retryError, setRetryError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    speakingConversationService
      .getSession(sessionId)
      .then((result) => {
        if (!cancelled) setSession(result);
      })
      .catch((err) => {
        if (!cancelled)
          setLoadError(err instanceof Error ? err.message : "Không thể tải chi tiết phiên hội thoại.");
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [sessionId]);

  const handleRetryEvaluation = async () => {
    setIsRetrying(true);
    setRetryError(null);
    try {
      const updated = await speakingConversationService.retryEvaluation(sessionId);
      setSession(updated);
    } catch (err) {
      setRetryError(err instanceof Error ? err.message : "Không thể đánh giá lại phiên hội thoại.");
    } finally {
      setIsRetrying(false);
    }
  };

  if (loading) {
    return <p className="text-xs text-slate-400">Đang tải chi tiết...</p>;
  }
  if (loadError || !session) {
    return <p className="text-xs text-red-600">{loadError || "Không tìm thấy phiên hội thoại."}</p>;
  }

  return (
    <div className="space-y-4">
      <div className="space-y-2">
        <p className="text-xs font-semibold text-slate-700">Hội thoại:</p>
        {session.turns.map((turn) => (
          <div key={turn.id} className="text-xs">
            <span className={turn.role === "user" ? "font-semibold text-indigo-700" : "font-semibold text-slate-700"}>
              {turn.role === "user" ? "Bạn: " : "AI: "}
            </span>
            <span className="text-slate-600">
              {turn.content || (turn.status === "failed" ? "(Lỗi xử lý)" : "(Đang xử lý...)")}
            </span>
          </div>
        ))}
      </div>
      {session.status === "active" ? (
        <div className="rounded-2xl border border-slate-200 bg-slate-50 p-6 text-xs text-slate-500">
          Phiên này vẫn đang diễn ra, chưa kết thúc nên chưa có đánh giá cuối cùng.
        </div>
      ) : (
        <SessionEvaluationPanel
          evaluation={session.evaluation}
          evaluationError={retryError || session.evaluationError}
          isRetrying={isRetrying}
          retryError={retryError}
          onRetry={handleRetryEvaluation}
        />
      )}
    </div>
  );
}

function SubmissionDetailInline({ submissionId }: { submissionId: string }) {
  const [transcript, setTranscript] = useState<string | null>(null);
  const [feedback, setFeedback] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let cancelled = false;
    speakingService
      .getSubmission(submissionId)
      .then((result) => {
        if (cancelled) return;
        setTranscript(result.transcript?.text ?? null);
        setFeedback(result.evaluation?.overallFeedback ?? result.processingError ?? null);
      })
      .catch(() => {
        if (!cancelled) setFeedback("Không thể tải chi tiết bài nộp.");
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [submissionId]);

  if (loading) {
    return <p className="text-xs text-slate-400">Đang tải chi tiết...</p>;
  }

  return (
    <div className="space-y-1.5 text-xs">
      <EvaluationModelLine submissionId={submissionId} />
      {transcript && (
        <p className="text-slate-600">
          <span className="font-semibold text-slate-700">Transcript: </span>
          {transcript}
        </p>
      )}
      {feedback && (
        <p className="text-slate-600">
          <span className="font-semibold text-slate-700">Nhận xét: </span>
          {feedback}
        </p>
      )}
      {!transcript && !feedback && (
        <p className="text-slate-400">Chưa có dữ liệu chi tiết.</p>
      )}
    </div>
  );
}
