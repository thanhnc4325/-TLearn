// Types for the AI Center (admin) API (backend: api/v1/admin_ai.py,
// schemas/admin_ai.py) — a NEW, separate file from types/admin.ts
// (users/stats/support requests, untouched by this feature). Field names
// mirror the backend's CamelModel output exactly.

export interface AiOllamaStatus {
  reachable: boolean;
  error: string | null;
  pulledModels: string[];
  chatModelConfigured: string;
  // null = UNKNOWN (Ollama unreachable) -- never rendered as "not pulled".
  chatModelPulled: boolean | null;
  embeddingModelConfigured: string;
  embeddingModelPulled: boolean | null;
}

export interface AiRedisStatus {
  reachable: boolean;
  error: string | null;
  // null (not 0) whenever reachable is false -- "unknown", never a
  // fabricated zero.
  inFlightRequests: number | null;
  waitingRequests: number | null;
}

export interface AiWorkerStatus {
  // null = unknown (Redis unreachable)
  alive: boolean | null;
  error: string | null;
  rawHealth: string | null;
  jobsCompleted: number | null;
  jobsFailed: number | null;
  jobsRetried: number | null;
  jobsOngoing: number | null;
  queuedJobs: number | null;
}

export interface AiEmbeddingIdentity {
  providerName: string;
  model: string;
  embeddingVersion: string;
  dimension: number;
}

export interface AiOverview {
  ollama: AiOllamaStatus;
  redis: AiRedisStatus;
  worker: AiWorkerStatus;
  embeddingIdentity: AiEmbeddingIdentity;
  documentsTotal: number;
  documentsReady: number;
  documentsProcessing: number;
  documentsFailed: number;
  totalChunks: number;
  totalEmbeddings: number;
  totalSpeakingSubmissions: number;
  totalSpeakingSessionTurns: number;
  // No GPU/RAM collection mechanism exists in this environment yet --
  // always false in the MVP, shown as "chưa hỗ trợ", never faked.
  gpuRamMonitoringSupported: boolean;
}

export type AiDocumentStatus = "processing" | "ready" | "failed";
export type AiDocumentFileType = "pdf" | "pptx" | "md";

export interface AiDocument {
  id: string;
  lessonId: string;
  lessonTitle: string;
  courseTitle: string;
  fileType: AiDocumentFileType;
  status: AiDocumentStatus;
  processingError: string | null;
  chunkCount: number;
  createdAt: string;
  updatedAt: string;
}

export interface AiPageInfo {
  page: number;
  pageSize: number;
  totalItems: number;
  totalPages: number;
}

export interface AiDocumentList {
  items: AiDocument[];
  pageInfo: AiPageInfo;
}

export interface AiDocumentPagePreview {
  pageNumber: number;
  title: string;
  extractedTextPreview: string;
}

export interface AiDocumentDetail {
  document: AiDocument;
  pages: AiDocumentPagePreview[];
  embeddingStatus: "ready" | "not_ready" | "no_chunks";
  embeddingTotalChunks: number;
  embeddingReadyChunks: number;
}

export type AiJobKind = "document_ingestion" | "speaking_submission" | "speaking_session_turn";

export interface AiJob {
  id: string;
  kind: AiJobKind;
  label: string;
  status: string;
  processingError: string | null;
  createdAt: string;
}

export interface AiJobList {
  items: AiJob[];
}

export interface RagEvalRetrievedChunk {
  chunkId: string;
  pageNumber: number;
  pageTitle: string;
  chunkText: string;
  similarity: number;
}

export interface RagEvalResult {
  lessonId: string;
  embeddingStatus: "ready" | "not_ready" | "no_chunks";
  embeddingTotalChunks: number;
  embeddingReadyChunks: number;
  retrievedChunks: RagEvalRetrievedChunk[];
  answer: string | null;
  answerError: string | null;
}

export interface AiActivityPoint {
  date: string;
  chatQuestions: number;
  speakingSubmissions: number;
  speakingPartnerTurns: number;
}

export interface AiCount {
  key: string;
  count: number;
}

export interface AiEmbeddingGroup {
  provider: string;
  model: string;
  embeddingVersion: string;
  count: number;
}

/** GET /admin/ai/analytics -- read-only, computed from existing rows. */
export interface AiAnalytics {
  days: number;
  activity: AiActivityPoint[];
  usageByFeature: AiCount[];
  speakingSubmissionOutcomes: AiCount[];
  speakingTurnOutcomes: AiCount[];
  documentStatuses: AiCount[];
  embeddingsByIdentity: AiEmbeddingGroup[];
  // Not recorded anywhere in the backend -- always false, shown as unavailable.
  latencyAvailable: boolean;
  requestLogAvailable: boolean;
}
