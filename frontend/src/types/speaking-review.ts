// Review stage of a Speaking submission (backend: api/v1/speaking_review.py, services/speaking_review/). Statuses are decided by the backend only; the UI never derives or changes one.
import type { SpeakingEvaluation } from "@/types/speaking";

export type ReviewStatus =
  | "SUBMITTED"
  | "AI_PROCESSING"
  | "AI_FAILED"
  | "AI_EVALUATED"
  | "TEACHER_ASSIGNMENT_FAILED"
  | "WAITING_FOR_TEACHER"
  | "TEACHER_REVIEWING"
  | "TEACHER_REVIEW_COMPLETED"
  | "ADMIN_ASSIGNMENT_FAILED"
  | "WAITING_FOR_ADMIN"
  | "ADMIN_REVIEWING"
  | "REVISION_REQUESTED"
  | "ADMIN_APPROVED"
  | "ADMIN_REJECTED";

export type RubricKey = "content" | "grammar" | "vocabulary" | "fluency";
export type RubricScores = Record<RubricKey, number>;
export type ReviewDecision = "APPROVE" | "REJECT" | "REQUEST_REVISION";

export interface AiResult {
  evaluation: SpeakingEvaluation;
  rubricTotal: number | null;
  model: { name: string | null; digest?: string | null; latencyMs?: number | null; source: string } | null;
  evaluatedAt: string | null;
  /** Transcript words the grader did not see: the verification words read before the answer. */
  excludedWords: string[];
}

export interface ReviewLabel {
  key: string;
  text: string;
}

export interface TeacherAssessment {
  round: number;
  labelType: string;
  scores: RubricScores;
  maxScores: RubricScores;
  overall: number;
  labels: ReviewLabel[];
  /** Staff only: absent in the Student's view. */
  explanation?: string;
  feedback: string;
  submittedAt: string | null;
  difference: (RubricScores & { total: number }) | null;
}

export interface AdminDecision {
  round?: number;
  decision: ReviewDecision;
  explanation: string | null;
  decidedAt: string | null;
}

export interface Paged<T> {
  items: T[];
  total: number;
  page: number;
  pageSize: number;
}

export interface StudentReview {
  submissionId: string;
  topic: string;
  submittedAt: string | null;
  status: ReviewStatus;
  transcript: string | null;
  durationSeconds: number | null;
  ai: AiResult | null;
  failure: { message: string | null; canRetry: boolean } | null;
  teacherReview: TeacherAssessment | null;
  /** After a rejection only: the Teacher's written feedback, without scores, labels or internal notes. */
  teacherFeedback: { feedback: string; submittedAt: string | null } | null;
  adminDecision: AdminDecision | null;
  timeline: { status: ReviewStatus; at: string | null }[];
}

export interface StaffItem {
  submissionId: string;
  studentRef: string;
  topic: string;
  submittedAt: string | null;
  status: ReviewStatus;
  round: number;
  aiOverall: number | null;
  aiMax: number | null;
  updatedAt: string | null;
  failureCode: string | null;
  failureMessage: string | null;
  /** Admin list only: the state of the recording in the Training Data rules, separate from the review status. */
  dataset?: "eligible" | "blocked";
}

interface StaffCommon {
  submissionId: string;
  studentRef: string;
  topic: string;
  submittedAt: string | null;
  status: ReviewStatus;
  round: number;
  transcript: string | null;
  durationSeconds: number | null;
  ai: AiResult | null;
  assignedAt: string | null;
  reviewLabel: string;
  reviews: TeacherAssessment[];
  decisions: AdminDecision[];
}

export interface TeacherReviewData extends StaffCommon {
  labels: ReviewLabel[];
  maxScores: RubricScores;
  canReview: boolean;
}

export interface AdminReviewData extends StaffCommon {
  canDecide: boolean;
  canRecover: boolean;
  job: {
    speakingStatus: string;
    worker: "idle" | "running" | "waiting" | "unknown";
    attempts: number;
    runs: { status: string; error: string | null; latencyMs: number | null; startedAt: string | null; completedAt: string | null }[];
  };
  teacherAssignment: { assigned: boolean; at: string | null };
  adminAssignment: { assigned: boolean; at: string | null };
  failure: { code: string; message: string | null } | null;
  dataset: DatasetStatus;
  /** Seven separate facts; none of them implies the next one. */
  stages: Record<StageKey, boolean>;
  lastSuccess: { status: ReviewStatus; at: string | null } | null;
  events: { from: ReviewStatus | null; to: ReviewStatus; actor: string; note: string | null; failureCode: string | null; at: string | null }[];
}

export type StageKey = "submitted" | "aiScored" | "teacherReviewed" | "adminApproved" | "datasetEligible" | "ingested" | "usedInTraining";

export interface DatasetStatus {
  state: "eligible" | "blocked";
  sampleId: string | null;
  reasons: { code: string; source: "candidate" | "ingestion" }[];
  versions: number;
}

export type ReviewGroup =
  | "ai_processing"
  | "ai_failed"
  | "waiting_teacher"
  | "teacher_reviewing"
  | "teacher_completed"
  | "waiting_admin"
  | "admin_reviewing"
  | "approved"
  | "rejected"
  | "assignment_failed"
  | "dataset_eligible"
  | "dataset_blocked";

export interface GpuStatus {
  temperatureC: number | null;
  state: "ok" | "warning" | "stopped" | "unmonitored";
  warnC: number;
  stopC: number;
}

export interface ReviewOverview {
  enabled: boolean;
  enrolFrom: string | null;
  total: number;
  groups: Record<ReviewGroup, number>;
  teacherAvailable: boolean;
  adminAvailable: boolean;
  worker: { alive: boolean | null; queued: number | null; ongoing: number | null };
  ai: { reachable: boolean; model: string; loaded: boolean };
  gpu: GpuStatus;
  production: { autoSubmission: boolean; reconciliation: boolean };
}
