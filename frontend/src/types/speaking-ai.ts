export interface ModelOption {
  optionId: string;
  displayName: string;
  label: string; // e.g. "Qwen3:8B (Khuyến nghị)" - built by the server
  badge: string | null;
  selectable: boolean;
  disabledReason?: string | null;
  /** decided by the server: the deployed baseline that is the default and eligible */
  recommended: boolean;
}

export interface ModelOptionsPayload {
  options: ModelOption[];
  recommendedAvailable: boolean;
}

/** The model that REALLY produced a stored evaluation (from the persisted run). */
export interface EvaluationModel {
  runKind: string;
  label: string;
  modelRef: string | null;
  versionLabel: string | null;
  digestShort: string | null;
  completedAt: string | null;
}

export interface RescoreResult {
  runId: string;
  correlationId: string;
  kind: string;
  optionId: string;
  versionLabel: string;
  artifactDigest: string;
  evaluation: Record<string, unknown>;
  quotaCharged: boolean;
  latencyMs: number;
  authorizedBy: string;
}

export interface ShareTeacher {
  teacherId: string;
  fullName: string;
}

export interface ShareRecord {
  shareId: string;
  submissionId: string;
  teacherId: string;
  createdAt: string;
  expiresAt: string;
  revokedAt: string | null;
  state: "active" | "expired" | "revoked";
}

export interface SharedWithMe {
  shareId: string;
  submissionId: string;
  topic: string;
  submittedAt: string;
  expiresAt: string;
}

export interface StudentRescoreView {
  kind: "teacher_rescore";
  label: string;
  isOfficialGrade: false;
  completedAt: string | null;
  overallScore: number | null;
  maxScore: number | null;
  rubricBreakdown: unknown;
  overallFeedback: string | null;
  suggestions: string[] | null;
  /** exact_match_v2 | legacy */
  scoringVersion?: string;
  scoring?: import("@/types/speaking").ScoringBreakdown | null;
}
