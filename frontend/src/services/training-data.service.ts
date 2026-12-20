/**
 * Training-data service (DS-1/DS-2/DS-3). Every call goes through the shared `apiClient`, so the
 * Bearer token and error handling are the same as the rest of the app. The backend enforces ALL
 * permissions; nothing here is a security boundary.
 *
 *   Admin   /admin/training-data/...
 *   Teacher /teacher/training-data/...
 *   Student /speaking/submissions/{id}/training-consent
 */

import { apiClient, fetchAuthorizedBlob } from "./api-client";
import { isTrainingFeatureDisabled } from "@/lib/feature-disabled";
import type {
  GoldView,
  ClaimEntry,
  MyReviewEntry,
  ConsentHistoryEntry,
  ConsentRecording,
  ConsentStatus,
  AdultAttestationRow,
  IngestionEligibility,
  ConsentStatusSummary,
  LabelingPipelineDiagnostics,
  ParticipationHistoryEntry,
  SubmissionEligibility,
  TeacherQueueOverview,
  UserConsentDetail,
  ParticipationStatus,
  PolicyAudience,
  PolicyDetail,
  PolicyRow,
  GoldConfigList,
  GoldCriteria,
  StaffConsentStatus,
  LabelingConsentStatus,
  VersionEligibility,
  DatasetRow,
  Exclusion,
  ImportDetail,
  ImportPreview,
  ImportRow,
  MyTask,
  MyTaskDetail,
  Overview,
  Page,
  QueueEntry,
  RecordStatus,
  SampleRow,
  SampleStatus,
  SampleView,
  TaskProgress,
  TaskRow,
  TeacherOption,
  TeacherTaskKind,
  TeacherTaskStatus,
  TrainingSource,
  TrainingTask,
  VersionDetail,
} from "@/types/training-data";

const A = "/admin/training-data";
const T = "/teacher/training-data";

function qs(params: Record<string, string | number | undefined | null>): string {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== null && v !== "") q.set(k, String(v));
  const s = q.toString();
  return s ? `?${s}` : "";
}

const post = <T,>(url: string, body?: unknown) =>
  apiClient<T>(url, { method: "POST", body: body === undefined ? undefined : JSON.stringify(body) });

/**
 * True only when the Training-Data API is switched off server-side: HTTP 404 + FastAPI's route-not-found body
 * (`{"detail":"Not Found"}`) + a Training-Data endpoint. A missing sample/task (404 with an application `message`),
 * 401/403, 5xx and unparsable bodies are NOT "disabled" and keep their real error. See lib/feature-disabled.ts.
 */
export const isFeatureDisabled = isTrainingFeatureDisabled;

export const trainingDataAdmin = {
  // Consent & labeling workflow (2026-12-14): centralized consent status and diagnostics (read-only, Admin only)
  consentSummary: () => apiClient<ConsentStatusSummary>(`${A}/consent-status/summary`),
  consentUser: (userId: string) => apiClient<UserConsentDetail>(`${A}/consent-status/users/${encodeURIComponent(userId)}`),
  labelingDiagnostics: () => apiClient<LabelingPipelineDiagnostics>(`${A}/diagnostics/labeling-pipeline`),
  submissionEligibility: (submissionId: string) => apiClient<SubmissionEligibility>(`${A}/diagnostics/submissions/${encodeURIComponent(submissionId)}/eligibility`),
  overview: () => apiClient<Overview>(`${A}/overview`),

  listSamples: (p: { source?: TrainingSource; status?: SampleStatus; task?: TrainingTask; page?: number }) =>
    apiClient<Page<SampleRow>>(`${A}/samples${qs({ ...p, page_size: 20 })}`),
  getSample: (id: string) => apiClient<SampleView>(`${A}/samples/${id}`),
  decide: (id: string, decision: "approved" | "rejected" | "needs_correction", reason?: string) =>
    post<{ id: string; status: SampleStatus }>(`${A}/samples/${id}/decision`, { decision, reason }),
  ingestionEligibility: (id: string, versionId?: string) =>
    apiClient<IngestionEligibility>(`${A}/samples/${id}/ingestion-eligibility${qs({ version_id: versionId })}`),
  ingest: (id: string, versionId: string) => post<{ ingested: boolean; member_id: string }>(`${A}/samples/${id}/ingest`, { versionId }),
  releaseClaim: (id: string) => apiClient<{ ok: boolean }>(`${A}/samples/${id}/release-claim`, { method: "POST" }),
  audio: (audioUrl: string) => fetchAuthorizedBlob(`${audioUrl}`),

  // External dataset import
  listImports: (p: { status?: string; page?: number }) =>
    apiClient<Page<ImportRow>>(`${A}/external-imports${qs({ ...p, page_size: 20 })}`),
  createImport: (b: {
    name: string;
    provider: string;
    datasetVersion: string;
    language: string;
    intendedTask: TrainingTask;
    description?: string;
    sourceReference?: string;
  }) => post<ImportRow>(`${A}/external-imports`, b),
  getImport: (id: string) => apiClient<ImportDetail>(`${A}/external-imports/${id}`),
  importRecords: (id: string, p: { status?: RecordStatus; page?: number }) =>
    apiClient<ImportPreview>(`${A}/external-imports/${id}/records${qs({ ...p, page_size: 25 })}`),
  uploadPackage: (id: string, file: File) => {
    const fd = new FormData();
    fd.append("file", file);
    return apiClient<ImportRow>(`${A}/external-imports/${id}/package`, { method: "POST", body: fd });
  },
  reviewLicense: (
    id: string,
    b: { licenseName: string; usageRights: string; legalBasis?: string; confirmed: boolean }
  ) => post<ImportRow>(`${A}/external-imports/${id}/license-review`, b),
  approveImport: (id: string) => post<ImportRow>(`${A}/external-imports/${id}/approve`),
  rejectImport: (id: string, reason: string) => post<ImportRow>(`${A}/external-imports/${id}/reject`, { reason }),

  // Teacher tasks
  listTeachers: () => apiClient<TeacherOption[]>(`${A}/teachers`),
  listTasks: (p: { status?: TeacherTaskStatus; page?: number }) =>
    apiClient<Page<TaskRow>>(`${A}/teacher-tasks${qs({ ...p, page_size: 20 })}`),
  getTask: (id: string) => apiClient<TaskRow & { progress: TaskProgress }>(`${A}/teacher-tasks/${id}`),
  createTask: (b: {
    title: string;
    instructions: string;
    taskKind: TeacherTaskKind;
    language: string;
    trainingTaskType: TrainingTask;
    requiredRecordings: number;
    referenceText?: string;
    difficulty?: string;
    evaluationRequirements?: string;
    deadline?: string;
  }) => post<TaskRow>(`${A}/teacher-tasks`, b),
  assign: (id: string, teacherIds: string[], groupLabel?: string) =>
    post<{ assigned: number }>(`${A}/teacher-tasks/${id}/assign`, { teacherIds, groupLabel }),
  taskAction: (id: string, action: "publish" | "close" | "cancel") => post<TaskRow>(`${A}/teacher-tasks/${id}/${action}`),

  // Approved pool + datasets
  approved: (p: { source?: TrainingSource; task?: TrainingTask; page?: number }) =>
    apiClient<Page<SampleRow>>(`${A}/approved${qs({ ...p, page_size: 20 })}`),
  listDatasets: () => apiClient<DatasetRow[]>(`${A}/datasets`),
  createDataset: (b: { name: string; taskType: TrainingTask; description?: string }) =>
    post<{ id: string; name: string }>(`${A}/datasets`, b),
  createVersion: (datasetId: string) => post<{ id: string; version_no: number }>(`${A}/datasets/${datasetId}/versions`),
  getVersion: (id: string, page = 1) => apiClient<VersionDetail>(`${A}/dataset-versions/${id}${qs({ page, page_size: 50 })}`),
  addMembers: (versionId: string, sampleIds: string[]) =>
    post<{ added: number; refused: { sample_id: string; code: string; message: string }[] }>(
      `${A}/dataset-versions/${versionId}/members`,
      { sampleIds }
    ),
  lockVersion: (versionId: string, b: { seed: number; train: number; validation: number; test: number }) =>
    post<{ id: string; status: string; member_count: number; content_sha256: string }>(
      `${A}/dataset-versions/${versionId}/lock`,
      b
    ),
  // Master 4.2: consent policy governance (the approving Admin types the exact version, the exact SHA-256, a reason and the legal review reference)
  listPolicies: (audience?: PolicyAudience) => apiClient<PolicyRow[]>(`${A}/consent-policies${qs({ audience })}`),
  // Two-Teacher gold review: agreement criteria (Round 14 backend; Admin UI added in Round 16, R16-D05).
  // Values are the owner's decision; approval needs the owner's authorization reference (DB-enforced).
  goldConfigs: () => apiClient<GoldConfigList>(`${A}/gold-review/configs`),
  proposeGoldConfig: (b: { version: string; criteria: GoldCriteria; note?: string }) =>
    apiClient<{ id: string; version: string; status: string }>(`${A}/gold-review/configs`, { method: "POST", body: JSON.stringify(b) }),
  decideGoldConfig: (version: string, b: { decision: "approved" | "revoked"; reason: string; authorizationRef?: string }) =>
    apiClient<{ version: string; decision: string; rejudged: number }>(`${A}/gold-review/configs/${encodeURIComponent(version)}/decision`, { method: "POST", body: JSON.stringify(b) }),

  getPolicy: (audience: PolicyAudience, version: string) => apiClient<PolicyDetail>(`${A}/consent-policies/${audience}/${encodeURIComponent(version)}`),
  createPolicyFromProposal: (audience: PolicyAudience, version: string) => post<PolicyRow>(`${A}/consent-policies/from-proposal`, { audience, version }),
  createPolicy: (b: { audience: PolicyAudience; version: string; title: string; text: string }) => post<PolicyRow>(`${A}/consent-policies`, b),
  editPolicyDraft: (audience: PolicyAudience, version: string, b: { title: string; text: string }) =>
    apiClient<PolicyRow>(`${A}/consent-policies/${audience}/${encodeURIComponent(version)}`, { method: "PUT", body: JSON.stringify(b) }),
  approvePolicy: (audience: PolicyAudience, version: string, b: { confirmVersion: string; confirmSha256: string; reason: string; legalReviewReference: string }) =>
    post<PolicyRow>(`${A}/consent-policies/${audience}/${encodeURIComponent(version)}/approve`, b),
  revokePolicy: (audience: PolicyAudience, version: string, reason: string) =>
    post<PolicyRow>(`${A}/consent-policies/${audience}/${encodeURIComponent(version)}/revoke`, { reason }),
  listAdultAttestations: () => apiClient<AdultAttestationRow[]>(`${A}/adult-attestations`),
  attestAdult: (b: { userId: string; status: "adult" | "minor" | "unknown"; basis: string; note?: string; method?: string; evidenceRef?: string }) =>
    post<{ user_id: string; status: string }>(`${A}/adult-attestations`, b),
  versionEligibility: (id: string) => apiClient<VersionEligibility>(`${A}/dataset-versions/${id}/training-eligibility`),
  replaceVersion: (id: string) => post<{ new_version_id: string; kept_members: number; removed_members: number }>(`${A}/dataset-versions/${id}/replacement`),
  retentionRun: (dryRun: boolean) => post<Record<string, unknown>>(`${A}/retention/run?dry_run=${dryRun ? "true" : "false"}`),
  eraseSample: (id: string, reason: string) => post<{ outcome: string }>(`${A}/samples/${id}/erase`, { reason }),
  listExclusions: () => apiClient<Exclusion[]>(`${A}/exclusions`),
  addExclusion: (b: { kind: "sample_id" | "audio_sha256" | "source_group"; value: string; reason: string }) =>
    post<Exclusion>(`${A}/exclusions`, b),
};

export const trainingDataTeacher = {
  myTasks: () => apiClient<MyTask[]>(`${T}/tasks`),
  myTask: (id: string) => apiClient<MyTaskDetail>(`${T}/tasks/${id}`),
  submitRecording: (taskId: string, audio: Blob, filename: string) => {
    const fd = new FormData();
    fd.append("audio", audio, filename);
    return apiClient<{ recording_no: number; sample_id: string; status: SampleStatus }>(
      `${T}/tasks/${taskId}/recordings`,
      { method: "POST", body: fd }
    );
  },
  queue: (offset = 0) => apiClient<QueueEntry[]>(`${T}/student-queue${qs({ limit: 20, offset })}`),
  claim: (sampleId: string) => post<{ sample_id: string }>(`${T}/student-queue/${sampleId}/claim`),
  claims: () => apiClient<ClaimEntry[]>(`${T}/claims`),
  myReviews: (status?: string) => apiClient<MyReviewEntry[]>(`${T}/my-reviews${status ? `?status=${encodeURIComponent(status)}` : ""}`),
  release: (sampleId: string) => apiClient<{ ok: boolean }>(`${T}/samples/${sampleId}/release`, { method: "POST" }),
  getSample: (id: string) => apiClient<SampleView>(`${T}/samples/${id}`),
  audio: (audioUrl: string) => fetchAuthorizedBlob(audioUrl),
  saveRevision: (
    id: string,
    b: { correctedTranscript?: string; scores?: Record<string, number>; comment?: string; independent: boolean }
  ) => post<{ revision_no: number; independent: boolean }>(`${T}/samples/${id}/revisions`, b),
  annotate: (id: string, kind: "note" | "ai_wrong" | "pronunciation_label" | "dialogue_evaluation_label" | "assessment", payload: object) =>
    post<{ id: string }>(`${T}/samples/${id}/annotations`, { kind, payload }),
  revealAi: (id: string) => post<{ ai_evaluation: Record<string, unknown> | null }>(`${T}/samples/${id}/reveal-ai`),
  submit: (id: string) => post<{ id: string; status: SampleStatus; gold?: GoldView }>(`${T}/samples/${id}/submit`),
  /** Round 14 (decision B): a THIRD Teacher resolves a disagreement of the two independent reviews (rationale required). */
  adjudicate: (id: string, body: { scores: Record<string, number>; correctedTranscript?: string; rationale: string }) =>
    post<{ id: string; status: SampleStatus }>(`${T}/samples/${id}/adjudication`, body),
  resume: (id: string) => post<{ id: string; status: SampleStatus }>(`${T}/samples/${id}/resume`),
  reject: (id: string, reason: string) => post<{ id: string; status: SampleStatus }>(`${T}/samples/${id}/reject`, { reason }),
  // Master 4.2 (D10): the teacher's own consent for task recordings
  staffConsent: () => apiClient<StaffConsentStatus>(`${T}/staff-consent`),
  staffGrant: (version: string, sha256: string) =>
    apiClient<StaffConsentStatus>(`${T}/staff-consent`, { method: "PUT", body: JSON.stringify({ acknowledged: true, policyVersion: version, policySha256: sha256 }) }),
  staffDecline: () => post<StaffConsentStatus>(`${T}/staff-consent/decline`),
  staffWithdraw: () => apiClient<StaffConsentStatus>(`${T}/staff-consent`, { method: "DELETE" }),
  // E2E (2026-12-09): participation in the AI data-labelling programme (asked once; stored by the backend, never in the browser)
  labelingConsent: () => apiClient<LabelingConsentStatus>(`${T}/labeling-consent`),
  labelingGrant: (version: string, sha256: string) =>
    apiClient<LabelingConsentStatus>(`${T}/labeling-consent`, { method: "PUT", body: JSON.stringify({ acknowledged: true, version, sha256 }) }),
  labelingDecline: () => post<LabelingConsentStatus>(`${T}/labeling-consent/decline`),
  labelingWithdraw: () => apiClient<LabelingConsentStatus>(`${T}/labeling-consent`, { method: "DELETE" }),
  // Consent & labeling workflow (2026-12-14): participation status + section counts + why the queue is empty
  queueOverview: () => apiClient<TeacherQueueOverview>(`${T}/queue-overview`),
};

/** Where the Student answered: the Speaking-entry dialog (2026-12-14), the management page, or the older first-login dialog. */
export type ParticipationSource = "student_speaking_entry" | "settings" | "first_login";

/** First-login STUDENT participation (standing decision). The backend decides everything; closing the dialog is never an answer. */
export const trainingParticipation = {
  get: () => apiClient<ParticipationStatus>(`/speaking/training-participation`),
  history: () => apiClient<ParticipationHistoryEntry[]>(`/speaking/training-participation/history`),
  grant: (policyVersion: string, policySha256: string, source: ParticipationSource) =>
    apiClient<ParticipationStatus>(`/speaking/training-participation`, {
      method: "PUT",
      body: JSON.stringify({ acknowledged: true, policyVersion, policySha256, source }),
    }),
  decline: (source: ParticipationSource) => post<ParticipationStatus>(`/speaking/training-participation/decline`, { source }),
  withdraw: () => apiClient<ParticipationStatus>(`/speaking/training-participation`, { method: "DELETE" }),
};

export const trainingConsent = {
  list: () => apiClient<ConsentRecording[]>(`/speaking/training-consents`),
  history: (submissionId: string) =>
    apiClient<ConsentHistoryEntry[]>(`/speaking/submissions/${submissionId}/training-consent/history`),
  get: (submissionId: string) => apiClient<ConsentStatus>(`/speaking/submissions/${submissionId}/training-consent`),
  grant: (submissionId: string, policyVersion: string, policySha256: string) =>
    apiClient<ConsentStatus>(`/speaking/submissions/${submissionId}/training-consent`, {
      method: "PUT",
      body: JSON.stringify({ acknowledged: true, policyVersion, policySha256 }),
    }),
  decline: (submissionId: string) => post<ConsentStatus>(`/speaking/submissions/${submissionId}/training-consent/decline`),
  withdraw: (submissionId: string) =>
    apiClient<ConsentStatus>(`/speaking/submissions/${submissionId}/training-consent`, { method: "DELETE" }),
};
