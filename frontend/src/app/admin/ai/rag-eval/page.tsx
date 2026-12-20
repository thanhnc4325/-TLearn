"use client";

import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { AlertCircle, FileText, FlaskConical, Search, Sparkles } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Footer } from "@/components/layout/Footer";
import { useAuthStore } from "@/stores/useAuthStore";
import { adminAiService } from "@/services/admin-ai.service";
import type { AiDocument, RagEvalResult } from "@/types/admin-ai";

export default function AiCenterRagEvalPage() {
  const { user, hydrate } = useAuthStore();
  const isAdmin = user?.role === "admin";
  const [isRoleReady, setIsRoleReady] = useState(false);

  const [documents, setDocuments] = useState<AiDocument[]>([]);
  const [lessonId, setLessonId] = useState("");
  const [query, setQuery] = useState("");
  const [generateAnswer, setGenerateAnswer] = useState(false);
  const [isRunning, setIsRunning] = useState(false);
  const [result, setResult] = useState<RagEvalResult | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    hydrate().finally(() => {
      if (!cancelled) setIsRoleReady(true);
    });
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (!isRoleReady || !isAdmin) return;
    adminAiService
      .listDocuments(1, 100)
      .then((res) => setDocuments(res.items))
      .catch(() => {
        // Lesson picker is a convenience only -- a failure here doesn't
        // block typing a lessonId manually isn't supported in this UI,
        // so just leave the list empty and let the error show on submit.
      });
  }, [isRoleReady, isAdmin]);

  // Dedup by lesson -- several documents (re-uploads) can share one lesson.
  const lessons = useMemo(() => {
    const seen = new Map<string, { lessonId: string; lessonTitle: string; courseTitle: string }>();
    for (const doc of documents) {
      if (!seen.has(doc.lessonId)) {
        seen.set(doc.lessonId, {
          lessonId: doc.lessonId,
          lessonTitle: doc.lessonTitle,
          courseTitle: doc.courseTitle,
        });
      }
    }
    return Array.from(seen.values());
  }, [documents]);

  const runQuery = async () => {
    if (!lessonId || !query.trim()) return;
    setIsRunning(true);
    setError(null);
    setResult(null);
    try {
      const res = await adminAiService.runRagEvalQuery({
        lessonId,
        query: query.trim(),
        topK: 5,
        generateAnswer,
      });
      setResult(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Không thể chạy truy vấn kiểm thử.");
    } finally {
      setIsRunning(false);
    }
  };

  if (!isRoleReady) {
    return (
      <div className="flex flex-col min-h-screen">
        <div className="flex-1 bg-slate-50 py-16 text-center text-sm text-slate-500">Đang tải...</div>
        <Footer />
      </div>
    );
  }

  if (!isAdmin) {
    return (
      <div className="flex flex-col min-h-screen">
        <div className="flex-1 bg-slate-50 py-16 text-center text-sm text-slate-500">
          Bạn không có quyền truy cập AI Center.
        </div>
        <Footer />
      </div>
    );
  }

  return (
    <div className="flex flex-col min-h-screen">
      <div className="flex-1 bg-slate-50 py-10">
        <div className="mx-auto max-w-4xl px-4 sm:px-6 lg:px-8 space-y-6">
          <div className="flex items-center justify-between gap-4 border-b border-slate-200 pb-5">
            <div>
              <h1 className="text-2xl sm:text-3xl font-bold tracking-tight text-slate-900 flex items-center gap-2">
                <FlaskConical className="h-6 w-6 text-indigo-600" />
                Đánh giá RAG
              </h1>
              <p className="text-xs sm:text-sm text-slate-500 mt-1">
                Kiểm thử chất lượng truy xuất tri thức ad-hoc — không lưu lịch sử trong bản MVP này.
              </p>
            </div>
            <Link
              href="/admin/ai"
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50 shrink-0"
            >
              <Sparkles className="h-3.5 w-3.5" />
              Tổng quan
            </Link>
          </div>

          <div className="rounded-xl border border-slate-200 bg-white p-6 shadow-xs space-y-4">
            <div className="space-y-1.5">
              <label className="text-xs font-semibold text-slate-700">Bài học</label>
              <select
                value={lessonId}
                onChange={(e) => setLessonId(e.target.value)}
                className="w-full rounded-lg border border-slate-200 p-2.5 text-sm text-slate-800 focus:border-indigo-500 focus:outline-none"
              >
                <option value="">-- Chọn bài học --</option>
                {lessons.map((l) => (
                  <option key={l.lessonId} value={l.lessonId}>
                    {l.lessonTitle} ({l.courseTitle})
                  </option>
                ))}
              </select>
            </div>
            <div className="space-y-1.5">
              <label className="text-xs font-semibold text-slate-700">Câu hỏi kiểm thử</label>
              <textarea
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                rows={3}
                placeholder="Ví dụ: Bài học này dạy từ vựng gì?"
                className="w-full rounded-lg border border-slate-200 p-2.5 text-sm text-slate-800 focus:border-indigo-500 focus:outline-none"
              />
            </div>
            <label className="flex items-center gap-2 text-xs text-slate-600 cursor-pointer">
              <input
                type="checkbox"
                checked={generateAnswer}
                onChange={(e) => setGenerateAnswer(e.target.checked)}
                className="rounded"
              />
              Sinh câu trả lời bằng Ollama (ngoài việc truy xuất đoạn trích)
            </label>
            <Button
              onClick={() => void runQuery()}
              disabled={!lessonId || !query.trim() || isRunning}
              className="w-full bg-indigo-600 hover:bg-indigo-700 text-white gap-2"
            >
              <Search className="h-4 w-4" />
              {isRunning ? "Đang chạy..." : "Chạy truy vấn kiểm thử"}
            </Button>
          </div>

          {error && (
            <div className="rounded-xl border border-red-200 bg-red-50 p-4 text-xs text-red-700 flex items-start gap-2">
              <AlertCircle className="h-4 w-4 shrink-0 mt-0.5" />
              {error}
            </div>
          )}

          {result && (
            <div className="space-y-4">
              <div className="rounded-xl border border-slate-200 bg-white p-5 shadow-xs flex items-center justify-between">
                <span className="text-xs text-slate-600">
                  Trạng thái embedding của bài học: <strong>{result.embeddingStatus}</strong> (
                  {result.embeddingReadyChunks}/{result.embeddingTotalChunks} chunk)
                </span>
                <Badge variant={result.embeddingStatus === "ready" ? "success" : "warning"} className="text-[10px]">
                  {result.embeddingStatus}
                </Badge>
              </div>

              {generateAnswer && (
                <div className="rounded-xl border border-indigo-200 bg-indigo-50 p-5 space-y-2">
                  <h3 className="font-bold text-sm text-indigo-900">Câu trả lời do Ollama sinh ra</h3>
                  {result.answer ? (
                    <p className="text-sm text-indigo-900 whitespace-pre-wrap">{result.answer}</p>
                  ) : (
                    <p className="text-xs text-rose-600">{result.answerError}</p>
                  )}
                  <p className="text-[11px] text-indigo-600 italic">
                    Đây là chất lượng câu trả lời, KHÔNG đồng nghĩa với chất lượng truy xuất hay việc hệ thống
                    &quot;hiểu đúng&quot; tài liệu — hãy đối chiếu với các đoạn trích thực tế dưới đây.
                  </p>
                </div>
              )}

              <div className="rounded-xl border border-slate-200 bg-white shadow-xs">
                <div className="flex items-center gap-2 border-b border-slate-100 px-5 py-3">
                  <FileText className="h-4 w-4 text-indigo-600" />
                  <h3 className="font-bold text-sm text-slate-900">
                    Đoạn trích được truy xuất ({result.retrievedChunks.length})
                  </h3>
                </div>
                {result.retrievedChunks.length === 0 ? (
                  <p className="p-5 text-xs text-slate-500">
                    Không truy xuất được đoạn trích nào — có thể bài học chưa có embedding sẵn sàng.
                  </p>
                ) : (
                  <div className="divide-y divide-slate-100">
                    {result.retrievedChunks.map((c) => (
                      <div key={c.chunkId} className="px-5 py-3 space-y-1">
                        <div className="flex items-center justify-between text-xs">
                          <span className="font-semibold text-slate-700">
                            Trang {c.pageNumber} — {c.pageTitle}
                          </span>
                          <span className="font-mono text-indigo-600">
                            similarity={c.similarity.toFixed(3)}
                          </span>
                        </div>
                        <p className="text-xs text-slate-600 whitespace-pre-wrap">{c.chunkText}</p>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </div>
          )}
        </div>
      </div>
      <Footer />
    </div>
  );
}
