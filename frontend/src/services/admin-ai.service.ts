/**
 * AI Center (admin) service — real backend integration
 * (AI_CENTER_IMPLEMENTATION_PLAN.md). Deliberately a NEW, separate file
 * from admin.service.ts (users/stats/support requests, untouched):
 *   GET  /admin/ai/overview
 *   GET  /admin/ai/analytics
 *   GET  /admin/ai/documents
 *   GET  /admin/ai/documents/{deckId}
 *   POST /admin/ai/documents/{deckId}/retry
 *   GET  /admin/ai/jobs
 *   POST /admin/ai/rag-eval/query
 */

import { apiClient } from "./api-client";
import type {
  AiAnalytics,
  AiDocument,
  AiDocumentDetail,
  AiDocumentList,
  AiJobList,
  AiOverview,
  RagEvalResult,
} from "@/types/admin-ai";

export const adminAiService = {
  async getAnalytics(days: number = 30): Promise<AiAnalytics> {
    return apiClient<AiAnalytics>(`/admin/ai/analytics?days=${days}`);
  },

  async getOverview(): Promise<AiOverview> {
    return apiClient<AiOverview>("/admin/ai/overview");
  },

  async listDocuments(page: number = 1, pageSize: number = 20): Promise<AiDocumentList> {
    const query = new URLSearchParams();
    query.set("page", String(page));
    query.set("page_size", String(pageSize));
    return apiClient<AiDocumentList>(`/admin/ai/documents?${query.toString()}`);
  },

  async getDocumentDetail(deckId: string): Promise<AiDocumentDetail> {
    return apiClient<AiDocumentDetail>(`/admin/ai/documents/${deckId}`);
  },

  async retryDocument(deckId: string): Promise<AiDocument> {
    return apiClient<AiDocument>(`/admin/ai/documents/${deckId}/retry`, { method: "POST" });
  },

  async listJobs(): Promise<AiJobList> {
    return apiClient<AiJobList>("/admin/ai/jobs");
  },

  async runRagEvalQuery(params: {
    lessonId: string;
    query: string;
    topK?: number;
    generateAnswer?: boolean;
  }): Promise<RagEvalResult> {
    return apiClient<RagEvalResult>("/admin/ai/rag-eval/query", {
      method: "POST",
      body: JSON.stringify({
        lessonId: params.lessonId,
        query: params.query,
        topK: params.topK ?? 5,
        generateAnswer: params.generateAnswer ?? false,
      }),
    });
  },
};
