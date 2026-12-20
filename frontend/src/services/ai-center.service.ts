/** Admin AI Center service (real API: /admin/ai/center/*). Every write sends an Idempotency-Key so a double click or a retry cannot repeat the side effect. */
import { apiClient } from "./api-client";
import type {
  Lineage,
  DatasetSource,
  ApprovalPackage,
  AuditItem,
  AiHealth,
  Governance,
  SpeakingReliability,
  SpeakingRunsPage,
  Dashboard,
  DatasetListItem,
  DatasetVersionDetail,
  EvaluationRequestRow,
  EvaluationRunRow,
  JobDetail,
  JobEvent,
  RegistryModel,
  Serving,
  TrainingJobRow,
} from "@/types/ai-center";

const B = "/admin/ai/center";

export function newIdempotencyKey(): string {
  const c = typeof crypto !== "undefined" ? crypto : undefined;
  return c && "randomUUID" in c ? c.randomUUID() : `k-${Date.now()}-${Math.random().toString(36).slice(2, 12)}`;
}

function post<T>(path: string, body: unknown, key: string): Promise<T> {
  return apiClient<T>(`${B}${path}`, { method: "POST", body: JSON.stringify(body), headers: { "Idempotency-Key": key } });
}

/** The whole center is feature-flagged server-side: with the flag off its routes do not exist (404 "Not Found"). */
export function isCenterDisabled(error: unknown): boolean {
  const e = error as { status?: number; message?: string } | null;
  return !!e && e.status === 404 && e.message === "Not Found";
}

export const aiCenter = {
  dashboard: () => apiClient<Dashboard>(`${B}/dashboard`),
  serving: () => apiClient<Serving>(`${B}/serving`),
  speakingRuns: (q: { status?: string; retried?: boolean; offset?: number } = {}) => {
    const p = new URLSearchParams({ limit: "25", offset: String(q.offset ?? 0) });
    if (q.status) p.set("status", q.status);
    if (q.retried !== undefined) p.set("retried", String(q.retried));
    return apiClient<SpeakingRunsPage>(`${B}/speaking-runs?${p.toString()}`);
  },
  speakingReliability: (days = 7) => apiClient<SpeakingReliability>(`${B}/speaking-reliability?days=${days}`),
  health: () => apiClient<AiHealth>(`${B}/health`),
  governance: () => apiClient<Governance>(`${B}/governance`),
  audit: (entityType?: string) => apiClient<{ items: AuditItem[] }>(`${B}/audit?limit=100${entityType ? `&entity_type=${entityType}` : ""}`),

  datasets: () => apiClient<DatasetListItem[]>(`${B}/datasets`),
  datasetVersion: (id: string) => apiClient<DatasetVersionDetail>(`${B}/datasets/versions/${id}`),
  createDataset: (body: { name: string; description: string; source: DatasetSource; reason: string }, key: string) =>
    post<{ dataset_id: string; version_id: string; version_no: number; status: string; note: string }>("/datasets", body, key),
  createDatasetVersion: (datasetId: string, body: { source: DatasetSource; reason: string }, key: string) =>
    post<{ version_id: string; version_no: number; status: string }>(`/datasets/${datasetId}/versions`, body, key),
  updateDeclaration: (versionId: string, body: { source: DatasetSource; reason: string }, key: string) =>
    post<{ revision: number; status: string }>(`/datasets/versions/${versionId}/declaration`, body, key),

  jobs: () => apiClient<{ total: number; items: TrainingJobRow[] }>(`${B}/training/jobs?limit=50`),
  job: (id: string) => apiClient<JobDetail>(`${B}/training/jobs/${id}`),
  jobEvents: (id: string, kind?: string) => apiClient<{ items: JobEvent[]; next_after: number }>(`${B}/training/jobs/${id}/events?limit=200${kind ? `&kind=${kind}` : ""}`),
  createJob: (body: { dataset_version_id: string; config?: Record<string, unknown>; expected_config_sha256?: string; reason: string }, key: string) =>
    post<{ job_id: string; status: string; config_sha256: string; plan: Record<string, number> }>("/training/jobs", body, key),
  resumeJob: (id: string, body: { step?: number; reason: string }, key: string) =>
    post<{ request_id: string; resume_from_step: number; state: string; note: string }>(`/training/jobs/${id}/resume`, body, key),
  cancelResume: (requestId: string, reason: string, key: string) => post<{ result: string }>(`/training/resume-requests/${requestId}/cancel`, { reason }, key),
  cancelJob: (id: string, reason: string, key: string) => post<{ result: string }>(`/training/jobs/${id}/cancel`, { reason }, key),

  evaluations: () => apiClient<{ runs: EvaluationRunRow[]; total_runs: number; requests: EvaluationRequestRow[] }>(`${B}/evaluations?limit=50`),
  evaluation: (id: string) =>
    apiClient<{ run: EvaluationRunRow & { eval_config: Record<string, unknown>; metrics: Record<string, unknown> | null }; immutable: boolean; limits: string }>(`${B}/evaluations/${id}`),
  compare: (candidate: string, baseline: string) =>
    apiClient<{ candidate: { run: EvaluationRunRow; metrics: Record<string, unknown> }; baseline: { run: EvaluationRunRow; metrics: Record<string, unknown> }; same: Record<string, string> }>(
      `${B}/evaluations/compare?candidate_run_id=${candidate}&baseline_run_id=${baseline}`,
    ),
  requestEvaluation: (body: { candidate_version_id: string; baseline_version_id: string; dataset_version_id: string; split: string; reason: string }, key: string) =>
    post<{ request_id: string; status: string; note: string }>("/evaluations/requests", body, key),
  cancelEvaluation: (id: string, reason: string, key: string) => post<{ result: string }>(`/evaluations/requests/${id}/cancel`, { reason }, key),

  models: () => apiClient<RegistryModel[]>(`${B}/models`),
  lineage: (id: string) => apiClient<Lineage>(`${B}/models/${id}/lineage`),
  approvalPackage: (id: string) => apiClient<ApprovalPackage>(`${B}/models/${id}/approval-package`),
  approve: (id: string, body: { expected_fingerprint: string; expected_artifact_digest?: string; evaluation_run_id: string; reason: string }, key: string) =>
    post<{ status: string }>(`/models/${id}/approve`, body, key),
  reject: (id: string, body: { expected_fingerprint: string; reason: string }, key: string) => post<{ status: string }>(`/models/${id}/reject`, body, key),
};
