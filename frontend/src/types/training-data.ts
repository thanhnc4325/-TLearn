/**
 * Training-data API types (DS-1/DS-2/DS-3 HTTP layer). Responses are snake_case JSON exactly as the
 * backend returns them; request bodies use the camelCase aliases (see services/training-data.service.ts).
 * The whole API sits behind a server-side feature flag (default OFF): when it is off every endpoint
 * answers 404 "Not Found" and the UI shows a "not enabled" state.
 */

export type TrainingSource = "student" | "teacher" | "external";
export type TrainingTask = "asr" | "speaking_scoring" | "pronunciation" | "dialogue_evaluation";
export type SampleStatus =
  | "pending_teacher_review"
  | "pending_admin"
  | "needs_correction"
  | "approved"
  | "rejected"
  | "withdrawn";
export type ImportStatus = "uploaded" | "validating" | "validated" | "validation_failed" | "approved" | "rejected";
export type RecordStatus = "valid" | "invalid" | "duplicate";
export type TeacherTaskKind = "word" | "sentence" | "dialogue" | "passage" | "pronunciation" | "other";
export type TeacherTaskStatus = "draft" | "published" | "closed" | "cancelled";

export interface Page<T> {
  items: T[];
  total: number;
  page: number;
  page_size: number;
}

export interface SampleRow {
  id: string;
  source: TrainingSource;
  task: TrainingTask;
  status: SampleStatus;
  language: string;
  difficulty: string | null;
  created_at: string;
  has_transcript: boolean;
  owner_user_id?: string | null;
  source_group?: string;
  /** Admin list of student samples: how many of the required independent Teacher reviews exist. */
  gold_progress?: { stage: string; done: number; required: number };
  /** STUDENT sample: a stable anonymous reference, never the account id / e-mail / name. */
  student_ref?: string;
  /** exact_match_v2 | legacy: which scoring produced the stored AI result. */
  ai_scoring_version?: string | null;
}

export interface Revision {
  revision_no: number;
  author: string;
  corrected_transcript: string | null;
  comment: string | null;
  independent: boolean;
  scores: Record<string, number>;
  created_at: string;
}

export interface SampleView extends SampleRow {
  original_transcript: string | null;
  context: Record<string, unknown> | null;
  revisions: Revision[];
  annotations: { kind: string; payload: Record<string, unknown>; created_at: string }[];
  /** `reviewer_user_id` (a staff account) is present in the Admin view only. */
  reviews: { stage: string; decision: string; reason: string | null; created_at: string; reviewer_user_id?: string | null }[];
  /** the model that scored the recording; a Teacher gets it only after the AI result is revealed */
  ai_model?: string | null;
  ai_evaluation_locked: boolean;
  ai_evaluation: Record<string, unknown> | null;
  audio_url: string;
  consent?: { status: string; at: string; policy_version: string } | null;
  /** Student samples: how the recording was captured and what is (not) known about the speaker. Integrity and identity are reported separately; identity is always SPEAKER_UNVERIFIED. */
  capture?: CaptureInfo;
  /** Round 14 (owner decision B): two independent Teacher reviews for gold/training data. Teachers see only the stage (and, as adjudicator, both labels anonymised). */
  gold?: GoldView;
  // ---- Admin only (student samples): everything needed to judge dataset eligibility, nothing that identifies the student
  consent_reference?: { seq: number; status: string; policy_version: string; policy_sha256: string; effective: boolean } | null;
  participation_reference?: { seq: number; decision: string; source: string; at: string } | null;
  adult_status?: string;
  capture_verification?: { status: string; basis: string; captured_at: string | null; server_received_at: string | null; policy_approved_at: string | null };
  dataset_memberships?: { version_id: string; split: string | null }[];
  submission_events?: { event: string; actor_kind: string; actor_user_id: string | null; detail: Record<string, unknown>; at: string }[];
}

export type GoldStage = "awaiting_first_review" | "awaiting_second_review" | "awaiting_criteria" | "needs_adjudication" | "complete" | "not_applicable";

export interface GoldLabel {
  transcript: string | null;
  scores: Record<string, number>;
}

export interface GoldView {
  stage: GoldStage;
  reviews_done: number;
  reviews_required: number;
  outcome: "agreement" | "disagreement" | "criteria_not_approved" | null;
  adjudicated: boolean;
  /** teacher view only */
  i_reviewed?: boolean;
  /** shown ONLY to a third Teacher who may adjudicate: both labels, anonymised as A / B; never the AI result */
  adjudication?: { reviews: (GoldLabel & { reviewer: "A" | "B"; submitted_at: string })[]; evaluation?: { outcome: string; detail: Record<string, unknown> } };
  /** admin view only */
  reviews?: (GoldLabel & { reviewer_user_id: string; submitted_at: string })[];
  evaluation?: { outcome: string; detail: Record<string, unknown>; consensus: (GoldLabel & { rule: string }) | null; at: string } | null;
}

export interface IngestionCheck {
  id: string;
  ok: boolean;
  detail: string;
}

export interface IngestionEligibility {
  sample_id: string;
  version_id: string | null;
  eligible: boolean;
  failed: string[];
  checks: IngestionCheck[];
}

/** Consent & labeling workflow (2026-12-14): one state vocabulary for the Student programme and the Teacher programme (never merged). */
export type ProgramState = "NOT_DECIDED" | "GRANTED" | "DECLINED" | "WITHDRAWN" | "RECONSENT_REQUIRED";

export interface ProgramActions {
  can_join: boolean;
  can_decline: boolean;
  can_withdraw: boolean;
  can_view_text: boolean;
}

/** The student's STANDING decision (first login / settings). Not the per-recording consent. */
export interface ParticipationStatus {
  state: ProgramState;
  /** true only while an APPROVED student policy exists (a draft text never opens the programme). */
  program_open: boolean;
  actions: ProgramActions;
  /** the dialog on the first entry to Speaking is due (programme open, adult verified, no decision yet or a decision under an older text). */
  show_speaking_entry_prompt: boolean;
  /** true only when joining really makes future recordings go to Teacher review by themselves (flag ON and the approved policy permits it). */
  auto_submission_active: boolean;
  decision: "not_consented" | "granted" | "declined" | "withdrawn";
  decision_at: string | null;
  decision_source: string | null;
  decision_policy_version: string | null;
  decision_policy_sha256: string | null;
  effective: boolean;
  needs_reconfirmation: boolean;
  adult_status: "adult" | "minor" | "unknown";
  can_participate: boolean;
  reasons: string[];
  show_onboarding: boolean;
  policy: ConsentPolicyShown;
  withdrawn_recordings?: number;
}

export interface ParticipationHistoryEntry {
  decision: string;
  at: string;
  source: string;
  policy_version: string;
  policy_sha256: string;
}

export interface ImportRow {
  id: string;
  name: string;
  provider: string;
  dataset_version: string;
  language: string;
  task: TrainingTask;
  status: ImportStatus;
  license_name: string | null;
  usage_rights: string | null;
  legal_basis: string | null;
  license_reviewed: boolean;
  description: string | null;
  source_reference: string | null;
  package_sha256: string | null;
  stats: {
    files: { total: number; audio: number; annotation: number; invalid_audio: number };
    records: { total: number; valid: number; invalid: number; duplicate: number };
    unreferenced_audio: string[];
  } | null;
  validation_error: string | null;
  created_by: string;
  created_at: string;
  reviewed_by: string | null;
  reviewed_at: string | null;
  review_notes: string | null;
}

export interface ImportDetail extends ImportRow {
  approved_samples: number;
  timeline: { event: string; at: string; by: string; notes?: string | null }[];
}

export interface ImportRecord {
  index: number;
  status: RecordStatus;
  audio: string | null;
  transcript: string | null;
  speaker_id: string | null;
  errors: string[] | null;
  labels: Record<string, unknown> | null;
}

export interface ImportPreview {
  import: Pick<ImportRow, "id" | "name" | "status" | "stats" | "validation_error" | "license_reviewed">;
  records: ImportRecord[];
}

export interface TaskRow {
  id: string;
  title: string;
  instructions: string;
  kind: TeacherTaskKind;
  reference_text: string | null;
  language: string;
  difficulty: string | null;
  training_task: TrainingTask;
  evaluation_requirements: string | null;
  required_recordings: number;
  deadline: string | null;
  status: TeacherTaskStatus;
  created_at: string;
  published_at: string | null;
}

export interface TaskProgress {
  task_id: string;
  title: string;
  status: TeacherTaskStatus;
  deadline: string | null;
  teachers: {
    teacher_id: string;
    assignment: string;
    group: string | null;
    recorded: number;
    required: number;
    pending_teacher_review: number;
    pending_admin: number;
    approved: number;
    rejected: number;
    complete: boolean;
  }[];
}

export interface TeacherOption {
  id: string;
  full_name: string;
  email: string;
}

export interface MyTask {
  task_id: string;
  title: string;
  kind: TeacherTaskKind;
  status: TeacherTaskStatus;
  deadline: string | null;
  required: number;
  recorded: number;
}

export interface MyTaskDetail extends TaskRow {
  recordings: { recording_no: number; sample_id: string; status: SampleStatus; has_transcript: boolean; created_at: string }[];
}

export interface CaptureInfo {
  capture_status: "CAPTURED" | "CAPTURE_INTEGRITY_CHECKED";
  capture_integrity: "passed" | "failed" | "not_checked";
  speaker_verification: "SPEAKER_UNVERIFIED";
  speaker_limits: string[];
  capture_details?: { reasons: string[]; verifier_version: string; audio_ms: number; chunk_count: number; trusted_capture_not_before: string | null; session_id: string };
}

export interface QueueEntry {
  sample_id: string;
  /** anonymous code of the student (never an id, e-mail or name) */
  student_ref?: string | null;
  topic?: string | null;
  task: TrainingTask;
  language: string;
  created_at: string;
  capture_status?: CaptureInfo["capture_status"];
  speaker_verification?: CaptureInfo["speaker_verification"];
  /** Round 14: which step this claim would be (first or second independent review, or adjudication of a disagreement) */
  gold_slot?: "review_1" | "review_2" | "adjudication" | "review";
}

export interface ClaimEntry {
  sample_id: string;
  task: TrainingTask;
  language: string;
  status: SampleStatus;
  claimed_at: string;
}

export interface DatasetVersionBrief {
  id: string;
  version_no: number;
  status: "draft" | "locked";
  member_count: number | null;
  content_sha256: string | null;
  locked_at: string | null;
}

export interface DatasetRow {
  id: string;
  name: string;
  task: TrainingTask;
  description: string | null;
  created_at: string;
  versions: DatasetVersionBrief[];
}

export interface VersionDetail {
  id: string;
  dataset: { id: string; name: string; task: TrainingTask };
  version_no: number;
  status: "draft" | "locked";
  seed: number | null;
  split_ratios: Record<string, number> | null;
  member_count: number | null;
  content_sha256: string | null;
  locked_at: string | null;
  stats_by_source_and_split: Record<string, Record<string, number>>;
  total_members: number;
  members_with_withdrawn_consent: number;
  members: { sample_id: string; source: TrainingSource; split: string | null; source_group: string }[];
  page: number;
  page_size: number;
  /** Master 4.2: members that may no longer be used (withdrawn, audio deleted, consent not effective) */
  blockers?: { sample_id: string; reason: string }[];
}

export interface Exclusion {
  id: string;
  kind: string;
  value: string;
  reason: string;
  created_at: string;
}

export interface Overview {
  samples_by_source_and_status: Record<string, Record<string, number>>;
  external_imports_by_status: Record<string, number>;
  teacher_tasks_by_status: Record<string, number>;
  datasets: number;
  locked_versions: number;
  consents_granted_now: number;
  exclusions: number;
  /** Stage-by-stage counts straight from the database (final-workflow Phase 4). Absent on an older API. */
  pipeline?: {
    student_recordings_completed: number;
    student_samples_awaiting_teacher: number;
    student_samples_needs_correction: number;
    student_samples_awaiting_admin: number;
    student_samples_rejected: number;
    student_samples_withdrawn: number;
    student_samples_approved: number;
    student_samples_approved_and_consent_effective: number;
    gold_label_proposals: number;
  };
}

/** One row of the teacher's own review history (anonymous metadata only). */
export interface MyReviewEntry {
  sample_id: string;
  task: TrainingTask;
  language: string;
  status: string;
  in_review: boolean;
  created_at: string;
}

export type AssessmentVerdict = "agree" | "too_high" | "too_low" | "wrong";
export interface AssessmentPayload {
  aiCorrect: boolean;
  asrCorrect: boolean;
  errorSource: "none" | "asr" | "model" | "both";
  criteria: Record<"content" | "grammar" | "vocabulary" | "fluency", AssessmentVerdict>;
  gold: boolean;
  reason?: string;
}

export type ConsentState = "none" | "declined" | "granted" | "withdrawn";

/** The policy a student/teacher would consent to: the single APPROVED version (null fields when none is approved). */
export interface ConsentPolicyShown {
  version: string | null;
  title: string | null;
  text: string | null;
  sha256: string | null;
  approved_at: string | null;
  approved_for_use: boolean;
}

export interface ConsentEligibility {
  can_consent: boolean;
  /** policy_not_approved | recording_not_ready | adult_not_verified | recorded_before_policy_approval | capture_time_untrusted | already_withdrawn | audio_deleted | not_a_student */
  reasons: string[];
}

export interface ConsentStatus {
  submission_id: string;
  eligible: boolean;
  eligibility: ConsentEligibility;
  consent: ConsentState;
  consent_at: string | null;
  consent_policy_version: string | null;
  consent_policy_sha256: string | null;
  /** granted AND given under the currently approved policy version */
  consent_effective: boolean;
  /** granted under an older/revoked version: must be confirmed again */
  needs_reconfirmation: boolean;
  sample_status: SampleStatus | null;
  processing: ConsentProcessing;
  policy: ConsentPolicyShown;
}

export type ConsentProcessingState =
  | "not_shared"
  | "awaiting_review"
  | "under_teacher_review"
  | "teacher_reviewed"
  | "approved_for_training"
  | "not_used"
  | "audio_deleted"
  | "withdrawn_removed"
  | "withdrawn_pending_dataset_replacement";

export interface ConsentProcessing {
  state: ConsentProcessingState;
  in_released_datasets: number;
}

export interface ConsentRecording {
  submission_id: string;
  topic: string;
  recorded_at: string;
  eligible: boolean;
  consent: ConsentState;
  consent_at: string | null;
  consent_effective: boolean;
  needs_reconfirmation: boolean;
  can_consent: boolean;
  reasons: string[];
  processing: ConsentProcessing;
}

export interface ConsentHistoryEntry {
  consent: "granted" | "declined" | "withdrawn";
  at: string;
  policy_version: string;
  policy_sha256: string;
}

/** E2E (2026-12-09): the Teacher's participation in the AI data-labelling programme (backend: labeling_consent_service). The backend is the only authority. */
export interface LabelingConsentStatus {
  /** false = the server has no storage for this consent yet (migration not applied): nothing can be granted and no student recording is shown. */
  ready: boolean;
  state: ProgramState;
  consent: "none" | "granted" | "declined" | "withdrawn";
  consent_effective: boolean;
  consent_at: string | null;
  consent_version: string | null;
  needs_reconfirmation: boolean;
  /** true = show the one-time modal (no decision yet, or the text changed since the Teacher agreed). */
  should_prompt: boolean;
  document: { type: "teacher_labeling"; version: string; title: string; body: string; sha256: string };
}

export interface StaffConsentStatus {
  /** D6 ("accounts"): staff consent also needs an Admin adult attestation. */
  adult_status: "adult" | "minor" | "unknown";
  eligible: boolean;
  ineligible_reason: string | null;
  consent: ConsentState;
  consent_at: string | null;
  consent_policy_version: string | null;
  consent_policy_sha256: string | null;
  consent_effective: boolean;
  needs_reconfirmation: boolean;
  can_record_for_training: boolean;
  policy: ConsentPolicyShown;
}

export type PolicyAudience = "student" | "staff";
export type PolicyStatus = "draft" | "approved" | "superseded" | "revoked";

/** Two-Teacher gold review agreement criteria (backend app/services/training_data/gold_review.py::validate_criteria). */
export interface GoldCriteria {
  max_dimension_diff: number;
  max_total_diff: number;
  transcript_rule: "normalized_equal";
  consensus_rule: "mean_half_step_down";
}
export interface GoldConfigRow {
  id: string;
  version: string;
  criteria: GoldCriteria;
  note: string | null;
  created_at: string;
  status: "proposed" | "approved" | "revoked";
  authorization_ref: string | null;
  current: boolean;
}
export interface GoldConfigList {
  current: { version: string; criteria: GoldCriteria } | null;
  configs: GoldConfigRow[];
  note: string;
}

export interface PolicyRow {
  audience: PolicyAudience;
  version: string;
  title: string;
  sha256: string;
  status: PolicyStatus;
  created_by: string;
  created_at: string;
  approved_by: string | null;
  approved_at: string | null;
  approval_reason: string | null;
  legal_review_reference: string | null;
  superseded_at: string | null;
  revoked_by: string | null;
  revoked_at: string | null;
  revoke_reason: string | null;
  blocked_for_activation: boolean;
  placeholders: string[];
  text?: string;
}

export interface PolicyEvent {
  id: number;
  at: string;
  event: string;
  actor_user_id: string | null;
  detail: Record<string, unknown>;
}

export interface PolicyDetail extends PolicyRow {
  text: string;
  events: PolicyEvent[];
}

export interface AdultAttestationRow {
  user_id: string;
  email: string | null; // null = archived login identity
  status: "adult" | "minor" | "unknown";
  basis: string;
  note: string | null;
  /** Round 14: approved verification method and opaque evidence reference (never a document) */
  method?: string | null;
  evidence_ref?: string | null;
  set_by: string;
  at: string;
}

export interface VersionEligibility {
  version_id: string;
  trainable: boolean;
  blockers: { sample_id: string; reason: string }[];
}

/** Consent & labeling workflow (2026-12-14): the Teacher queue page in one answer. */
export type QueueEmptyReason = "SCHEMA_NOT_READY" | "NOT_PARTICIPATING" | "RECONSENT_REQUIRED" | "NO_PENDING_SAMPLES" | "ALL_PENDING_CLAIMED" | "NOTHING_ASSIGNABLE_TO_YOU";

export interface ProgramStateView {
  audience: "student" | "teacher";
  program: string;
  ready: boolean;
  state: ProgramState;
  effective: boolean;
  program_open: boolean;
  current_version: string | null;
  decision_version: string | null;
  decision_source: string | null;
  decision_at: string | null;
}

export interface TeacherQueueOverview {
  participation: ProgramStateView;
  my_active_claims: number;
  available_to_claim: number;
  my_reviews: number;
  empty_reason: QueueEmptyReason | null;
  auto_assignment: false;
}

export type ConsentStateCounts = Record<ProgramState, number>;

export interface ConsentStatusSummary {
  student: ConsentStateCounts;
  teacher: ConsentStateCounts;
}

export interface UserConsentDetail {
  user_id: string;
  role: string;
  student: ProgramStateView | null;
  teacher: ProgramStateView | null;
  history: { audience: string; seq: number; decision: string; policy_version: string; source: string; at: string }[];
  audit_events: { id: number; event: string; actor_kind: string; detail: Record<string, unknown>; at: string }[];
}

export interface EligibilityReason {
  code: string;
  category: "student" | "submission" | "governance" | "system";
}

export interface SubmissionEligibility {
  submission_id: string;
  already_candidate: boolean;
  eligible: boolean;
  reasons: EligibilityReason[];
  blocks_only_automatic_path: boolean;
  facts: Record<string, unknown>;
}

export interface LabelingPipelineDiagnostics {
  generated_at: string;
  flags: { training_data_api_enabled: boolean; training_auto_submission_enabled: boolean };
  program: { student_policy_approved: boolean; student_policy_version: string | null; standing_participation_permitted: boolean };
  consent_summary: ConsentStatusSummary;
  student_samples_by_status: Record<string, number>;
  recent_completed_student_submissions: {
    evaluated: number;
    eligible_now: number;
    already_candidates: number;
    reason_counts: Record<string, number>;
    example_submission_ids: Record<string, string[]>;
  };
}
