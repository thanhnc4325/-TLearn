/** Admin AI Center API (backend: /admin/ai/center, flag AI_CENTER_API_ENABLED). Field names are the server's snake_case; nothing here is mocked. */

export interface LifecycleVersion {
  id: string;
  label: string;
  status: string;
  evaluation_status: string;
  origin: string;
  bootstrap: boolean;
  is_baseline: boolean;
  lifecycle_label: string;
}
export interface RegistryModel {
  id: string;
  key: string;
  display_name: string;
  provider: string;
  model_type: string;
  versions: LifecycleVersion[];
}

export interface TrainingJobRow {
  id: string;
  dataset_version_id: string;
  dataset_sha256: string;
  base_model_ref: string;
  base_model_revision: string;
  method: string;
  config_sha256: string;
  seed: number;
  status: "queued" | "running" | "completed" | "failed" | "cancelled";
  cancel_requested: boolean;
  requested_by: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  heartbeat_at: string | null;
  failure_reason: string | null;
  artifact_sha256: string | null;
  parent_job_id: string | null;
  resume_from_step: number | null;
}
export interface EvaluationRunRow {
  id: string;
  model_version_id: string | null;
  subject_ref: string;
  subject_digest: string;
  is_baseline: boolean;
  dataset_version_id: string;
  split: string;
  eval_config_sha256: string;
  status: string;
  item_count: number | null;
  label_kind: string;
  artifact_digest_verified: boolean;
  model_fingerprint: string | null;
  verdict: string | null;
  started_at: string;
  finished_at: string | null;
  duration_seconds: number | null;
  notes: string | null;
}
export interface EvaluationRequestRow {
  id: string;
  candidate_version_id: string;
  baseline_version_id: string;
  dataset_version_id: string;
  split: string;
  status: string;
  cancel_requested: boolean;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  failure_reason: string | null;
  candidate_run_id: string | null;
  baseline_run_id: string | null;
  lifecycle: string;
  phase: string;
  attempt: number;
  max_attempts: number;
  next_attempt_at: string | null;
  lease_owner: string | null;
  last_error: string | null;
  actual_candidate_digest: string | null;
  actual_baseline_digest: string | null;
  result_summary: { verdict?: string; verdict_reason?: string; gates?: Record<string, boolean> } | null;
}
export interface AuditItem {
  id: number;
  ts: string;
  action: string;
  entity_type: string;
  entity_id: string | null;
  outcome: "ok" | "rejected";
  actor: string;
  detail: Record<string, unknown>;
}
export interface Dashboard {
  active_baseline: LifecycleVersion | null;
  candidates: LifecycleVersion[];
  training: { by_status: Record<string, number>; recent: TrainingJobRow[] };
  evaluation: { requests_by_status: Record<string, number>; recent_runs: EvaluationRunRow[] };
  registry: { models: number; versions: number };
  datasets: { versions: number };
  pending_approvals: LifecycleVersion[];
  failed_jobs: { id: string; failure_reason: string | null; finished_at: string | null }[];
  gpu: { ts: string; gpu_temp_c: number | null; gpu_mem_mb: number | null; gpu_util_pct: number | null; job_id: string; source: string } | null;
  recent_events: AuditItem[];
}
export interface DatasetListItem {
  id: string;
  name: string;
  task: string;
  kind: string;
  created_at: string;
  versions: { id: string; version_no: number; status: string; item_count: number | null; content_sha256: string | null; locked_at: string | null }[] | null;
}
export interface DatasetVersionDetail {
  version: { id: string; dataset_id: string; version_no: number; status: string; seed: number | null; split_ratios: Record<string, number> | null; item_count: number | null; content_sha256: string | null; locked_at: string | null };
  dataset: { name: string; task: string; kind: string };
  manifest: Record<string, unknown> | null;
  validation: Record<string, unknown> | null;
  statistics: { by_split_and_label_kind: { split: string; label_kind: string; items: number }[]; by_split: Record<string, number>; source_groups: number; synthetic_items: number };
  provenance: { label_kinds: string[]; label_sources: string[] };
  eligible_for_training: boolean;
  training_ineligible_reasons: string[];
  eligible_for_evaluation: boolean;
  evaluation_ineligible_reasons: string[];
  declaration: DatasetDeclaration | null;
  record_count: number;
  history: { id: number; ts: string; action: string; outcome: string; actor: string; detail: Record<string, unknown> }[];
}
export interface DatasetSource {
  origin: "synthetic_generated" | "baseline_pseudo_labels";
  description: string;
  contains_personal_data: boolean;
  license?: string | null;
  expected_records?: number | null;
}
export interface DatasetDeclaration {
  source: DatasetSource;
  schema: { record_schema: string; label_kind: string; categories: Record<string, number> };
  declared_by: string;
  declared_at: string;
  revision: number;
}
export interface JobDetail {
  job: TrainingJobRow & { config: Record<string, unknown>; metrics: Record<string, unknown> | null };
  progress: { last_train_step: number | null; last_train_loss: number | null; last_val_step: number | null; last_val_loss: number | null; total_steps_estimate: number | null; last_event_at: string | null };
  checkpoints: number[];
  resume_requests: { id: string; created_at: string; resume_from_step: number; fulfilled_by_job: string | null; lifecycle: string; state: string; phase: string; attempt: number; max_attempts: number; checkpoint_sha256: string | null; last_error: string | null; failure_reason: string | null; status: string }[];
  gpu: { ts: string; gpu_temp_c: number | null; gpu_mem_mb: number | null; gpu_util_pct: number | null } | null;
  lineage: { ancestors: { id: string; status: string; resume_from_step: number | null }[]; children: { id: string; status: string; resume_from_step: number | null }[] };
  artifact: { sha256: string; location: string[]; note: string } | null;
  runner_note: string;
}
export interface JobEvent {
  id: number;
  ts: string;
  kind: string;
  step: number | null;
  loss: number | null;
  gpu_temp_c: number | null;
  gpu_mem_mb: number | null;
  message: string;
}
export interface ApprovalPackage {
  version: LifecycleVersion & { artifact_ref: string; artifact_digest: string | null; fingerprint: string; tasks: string[]; events: { from: string | null; to: string; actor: string | null; reason: string | null; at: string }[] };
  evaluation_runs: EvaluationRunRow[];
  checks: { id: string; ok: boolean; advisory?: boolean; detail: string }[];
  approvable: boolean;
  activation: string;
}
export interface Serving {
  provider: string;
  serving_model_setting: string;
  installed_digest: string | null;
  health: string;
  registered_baseline: { id: string; version_label: string; status: string; artifact_ref: string; artifact_digest: string | null } | null;
  baseline_digest_matches_installed: boolean;
  tasks: { task: string; resolution_mode: string; fallback_policy: string }[];
  fallback_default: string;
  request_history_7d: { status: string; run_kind: string; fallback_used: boolean; n: number }[] | null;
  failure_reasons_7d: { error: string; n: number }[] | null;
  controls: string;
}

export interface Lineage {
  version: { id: string; model_key: string; status: string; origin: string; artifact_ref: string; artifact_digest: string | null; artifact_sha256: string | null; fingerprint: string; is_baseline: boolean };
  training_job: { id: string; status: string; config_sha256: string; dataset_sha256: string; base_model_ref: string; artifact_sha256: string | null; parent_job_id: string | null } | null;
  dataset: { id: string; version_no: number; status: string; content_sha256: string | null; name: string } | null;
  evaluation_runs: { id: string; status: string; verdict: string | null; label_kind: string; model_fingerprint: string | null }[];
  status_history: { from_status: string | null; to_status: string; reason: string | null; created_at: string }[];
  bindings: { id: string; task: string; active: boolean; public_option_id: string }[];
  consistency: { id: string; ok: boolean; detail: string }[];
  consistent: boolean;
}

// ---- Round 10 operations views (read-only)
export interface SpeakingAttempt {
  attempt_no: number;
  kind: "initial" | "format_retry";
  retry_reason: string | null;
  outcome: "valid" | "malformed" | "failed" | "interrupted";
  failure_reason: string | null;
  problems: string[];
  started_at: string;
  completed_at: string | null;
}
export interface SpeakingRunRow {
  ref: string;
  run_kind: string;
  status: string;
  model_option_id: string | null;
  actual_model_ref: string | null;
  model_digest: string | null;
  fallback_used: boolean;
  quota_charged: boolean | null;
  quota_refunded: boolean | null;
  latency_ms: number | null;
  error: string | null;
  created_at: string;
  completed_at: string | null;
  attempts: SpeakingAttempt[];
}
export interface SpeakingRunsPage {
  total: number;
  items: SpeakingRunRow[];
  limit: number;
  offset: number;
}
export interface SpeakingReliability {
  window_days: number;
  runs: number;
  with_audit: number;
  first_valid: number;
  first_malformed: number;
  first_infra_failed: number;
  retried: number;
  retry_recovered: number;
  retry_failed: number;
  failed_runs: number;
  completed_runs: number;
  refunded_runs: number;
  runs_without_attempt_rows: number;
  first_attempt_malformed_rate: number | null;
  first_attempt_malformed_ci95: { low: number; high: number } | null;
  retry_recovery_rate: number | null;
  final_failure_rate: number | null;
  note: string;
}
interface HealthPart {
  ok: boolean;
  ms: number;
  error?: string;
}
export interface AiHealth {
  ok: boolean;
  database: HealthPart & { revision?: string | null; code_head?: string | null; in_sync?: boolean | null; revision_note?: string };
  redis_and_worker: HealthPart & { queue_length?: number; worker_heartbeat?: string | null; worker_alive?: boolean };
  ollama: HealthPart & { model?: string; installed_digest?: string | null; model_installed?: boolean; baseline_status?: string | null; baseline_digest_matches?: boolean };
  local_tools: { ffmpeg: boolean; ffprobe: boolean; vosk_model_visible_from_api: boolean; vosk_note: string };
  speaking_pipeline_7d: { completed?: number; failed?: number; last_completed?: string | null };
}
export interface Governance {
  gates: { gate: string; state: string; why: string }[];
  d9_capture_time_function_returns_null: boolean;
  baseline: { version_label: string; status: string; artifact_ref: string; digest: string } | null;
  consent_policy_latest: { audience: string; version: string; status: string }[];
  synthetic_gold: { items: number; attested_human_teachers: number; research_labels: number; approved_items: number } | null;
  feature_flags: { flag: string; enabled: boolean; locked_note: string | null }[];
  note: string;
}
