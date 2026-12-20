"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import {
  Activity,
  AlertCircle,
  CheckCircle2,
  Clock,
  FileText,
  FlaskConical,
  GraduationCap,
  RotateCcw,
  Sparkles,
  XCircle,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Footer } from "@/components/layout/Footer";
import { useAuthStore } from "@/stores/useAuthStore";
import { adminAiService } from "@/services/admin-ai.service";
import type { AiDocument, AiDocumentDetail, AiJob } from "@/types/admin-ai";

const STATUS_BADGE: Record<string, { variant: "success" | "warning" | "destructive"; label: string }> = {
  ready: { variant: "success", label: "Sẵn sàng" },
  processing: { variant: "warning", label: "Đang xử lý" },
  failed: { variant: "destructive", label: "Lỗi" },
};

export default function AiCenterDocumentsPage() {
  const { user, hydrate } = useAuthStore();
  const isAdmin = user?.role === "admin";
  const [isRoleReady, setIsRoleReady] = useState(false);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [documents, setDocuments] = useState<AiDocument[]>([]);
  const [jobs, setJobs] = useState<AiJob[]>([]);
  const [selected, setSelected] = useState<AiDocumentDetail | null>(null);
  const [retryingId, setRetryingId] = useState<string | null>(null);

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

  const loadData = () => {
    // isLoading starts true and only gates the first load; later polls
    // refresh in place (no state is set synchronously from the effect).
    Promise.all([adminAiService.listDocuments(1, 50), adminAiService.listJobs()])
      .then(([docsResult, jobsResult]) => {
        setError(null);
        setDocuments(docsResult.items);
        setJobs(jobsResult.items);
      })
      .catch((err) => setError(err instanceof Error ? err.message : "Không thể tải dữ liệu."))
      .finally(() => setIsLoading(false));
  };

  useEffect(() => {
    if (!isRoleReady || !isAdmin) return;
    loadData();
    const interval = setInterval(loadData, 10_000);
    return () => clearInterval(interval);
  }, [isRoleReady, isAdmin]);

  const openDetail = async (deckId: string) => {
    setError(null);
    try {
      const detail = await adminAiService.getDocumentDetail(deckId);
      setSelected(detail);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Không thể tải chi tiết tài liệu.");
    }
  };

  const retry = async (deckId: string) => {
    setRetryingId(deckId);
    setError(null);
    try {
      await adminAiService.retryDocument(deckId);
      loadData();
      setSelected(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Không thể xử lý lại tài liệu này.");
    } finally {
      setRetryingId(null);
    }
  };

  if (!isRoleReady || (isAdmin && isLoading)) {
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
        <div className="mx-auto max-w-7xl px-4 sm:px-6 lg:px-8 space-y-6">
          <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4 border-b border-slate-200 pb-5">
            <div>
              <h1 className="text-2xl sm:text-3xl font-bold tracking-tight text-slate-900">
                Tài liệu & Tiến trình xử lý
              </h1>
              <p className="text-xs sm:text-sm text-slate-500 mt-1">
                Tái sử dụng pipeline nạp tài liệu hiện có (upload qua từng bài học) — không có luồng upload riêng.
              </p>
            </div>
            <div className="flex gap-2">
              <Link
                href="/admin/ai"
                className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50"
              >
                <Sparkles className="h-3.5 w-3.5" />
                Tổng quan
              </Link>
              <Button size="sm" variant="outline" onClick={loadData} className="gap-1.5 text-xs">
                <RotateCcw className="h-3.5 w-3.5" />
                Tải lại
              </Button>
            </div>
          </div>

          {error && (
            <div className="rounded-xl border border-red-200 bg-red-50 p-4 text-xs text-red-700">{error}</div>
          )}

          <div className="rounded-xl border border-slate-200 bg-white shadow-xs">
            <div className="flex items-center justify-between border-b border-slate-100 px-6 py-4">
              <div className="flex items-center gap-2">
                <FileText className="h-4 w-4 text-indigo-600" />
                <h2 className="font-bold text-slate-900 text-sm">Tài liệu ({documents.length})</h2>
              </div>
            </div>
            {documents.length === 0 ? (
              <div className="p-8 text-center text-sm text-slate-400">
                Chưa có tài liệu nào được nạp qua bất kỳ bài học nào.
              </div>
            ) : (
            <div className="divide-y divide-slate-100">
              {documents.map((doc) => {
                const badge = STATUS_BADGE[doc.status];
                return (
                  <div key={doc.id} className="flex items-center justify-between gap-4 px-6 py-3">
                    <div className="min-w-0">
                      <button
                        onClick={() => void openDetail(doc.id)}
                        className="text-sm font-semibold text-indigo-700 hover:underline truncate block text-left cursor-pointer"
                      >
                        {doc.lessonTitle}
                      </button>
                      <p className="text-xs text-slate-400 truncate">
                        {doc.courseTitle} · {doc.fileType.toUpperCase()} · {doc.chunkCount} chunk
                      </p>
                      {doc.processingError && (
                        <p className="text-xs text-rose-600 mt-1 [overflow-wrap:anywhere]">{doc.processingError}</p>
                      )}
                    </div>
                    <div className="flex items-center gap-2 shrink-0">
                      <Badge variant={badge.variant} className="text-[10px]">
                        {badge.label}
                      </Badge>
                      {doc.status === "failed" && (
                        <Button
                          size="sm"
                          variant="outline"
                          disabled={retryingId === doc.id}
                          onClick={() => void retry(doc.id)}
                          className="text-xs gap-1.5"
                        >
                          <RotateCcw className="h-3 w-3" />
                          {retryingId === doc.id ? "Đang gửi lại..." : "Xử lý lại"}
                        </Button>
                      )}
                    </div>
                  </div>
                );
              })}
            </div>
            )}
          </div>

          <div className="rounded-xl border border-slate-200 bg-white shadow-xs">
            <div className="flex items-center justify-between border-b border-slate-100 px-6 py-4">
              <div className="flex items-center gap-2">
                <Activity className="h-4 w-4 text-amber-600" />
                <h2 className="font-bold text-slate-900 text-sm">
                  Công việc đang xử lý / gặp lỗi gần đây ({jobs.length})
                </h2>
              </div>
            </div>
            {jobs.length === 0 ? (
              <div className="p-8 text-center text-sm text-slate-400">
                Không có công việc nào đang xử lý hoặc gặp lỗi.
              </div>
            ) : (
              <div className="divide-y divide-slate-100">
                {jobs.map((job) => (
                  <div key={job.id} className="flex items-start justify-between gap-4 px-6 py-3">
                    <div className="min-w-0 space-y-0.5">
                      <p className="text-sm text-slate-800">{job.label}</p>
                      <p className="text-xs text-slate-400">
                        {job.kind} · {new Date(job.createdAt).toLocaleString("vi-VN")}
                      </p>
                      {job.processingError && (
                        <p className="text-xs text-rose-600 [overflow-wrap:anywhere]">{job.processingError}</p>
                      )}
                    </div>
                    <span className="shrink-0 flex items-center gap-1.5 text-xs">
                      {job.status === "failed" ? (
                        <XCircle className="h-3.5 w-3.5 text-rose-500" />
                      ) : (
                        <Clock className="h-3.5 w-3.5 text-amber-500" />
                      )}
                      {job.status}
                    </span>
                  </div>
                ))}
              </div>
            )}
          </div>

          {selected && (
            <div
              className="fixed inset-0 bg-black/30 flex items-center justify-center p-4 z-50"
              onClick={() => setSelected(null)}
            >
              <div
                className="bg-white rounded-2xl shadow-xl max-w-2xl w-full max-h-[80vh] overflow-y-auto p-6 space-y-4"
                onClick={(e) => e.stopPropagation()}
              >
                <div className="flex items-center justify-between">
                  <h3 className="font-bold text-slate-900">{selected.document.lessonTitle}</h3>
                  <button onClick={() => setSelected(null)} className="text-slate-400 hover:text-slate-600 cursor-pointer">
                    ✕
                  </button>
                </div>
                <div className="flex items-center gap-2 text-xs">
                  {selected.embeddingStatus === "ready" ? (
                    <CheckCircle2 className="h-3.5 w-3.5 text-emerald-600" />
                  ) : (
                    <AlertCircle className="h-3.5 w-3.5 text-amber-600" />
                  )}
                  <span>
                    Embedding: {selected.embeddingStatus} ({selected.embeddingReadyChunks}/
                    {selected.embeddingTotalChunks} chunk đã có embedding Ollama)
                  </span>
                </div>
                <div className="space-y-3">
                  {selected.pages.map((p) => (
                    <div key={p.pageNumber} className="rounded-lg border border-slate-100 bg-slate-50 p-3">
                      <p className="text-xs font-bold text-slate-700">
                        Trang {p.pageNumber}: {p.title}
                      </p>
                      <p className="text-xs text-slate-500 mt-1 whitespace-pre-wrap">
                        {p.extractedTextPreview}
                      </p>
                    </div>
                  ))}
                </div>
              </div>
            </div>
          )}

          <div className="flex gap-2 flex-wrap">
            <Link
              href="/admin/ai/rag-eval"
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50"
            >
              <FlaskConical className="h-3.5 w-3.5" />
              Đánh giá RAG
            </Link>
            <Link
              href="/admin/ai/training"
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50"
            >
              <GraduationCap className="h-3.5 w-3.5" />
              Huấn luyện mô hình
            </Link>
          </div>
        </div>
      </div>
      <Footer />
    </div>
  );
}
