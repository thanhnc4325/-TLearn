import { apiClient, fetchAuthorizedBlob } from "./api-client";

export type GoldScores = { content: number; grammar: number; vocabulary: number; fluency: number };
export const GOLD_MAX: GoldScores = { content: 40, grammar: 25, vocabulary: 20, fluency: 15 };

export interface GoldQueueItem { id: string; cefr_level: string; topic: string; reference_transcript: string; round: "first" | "second" | "adjudication"; annotations?: { round: string; scores: GoldScores; comment: string | null }[] }
export interface GoldItemView { id: string; cefr_level: string; topic: string; reference_transcript: string; status: string; my_annotations: { round: string; version: number; scores: GoldScores }[]; peer_annotations?: { round: string; scores: GoldScores }[] }
export interface GoldAdminItem { id: string; cefr_level: string; topic: string; usage_restriction?: string; batch: string; script_group: string; voice: string; status: string; design_intent: Record<string, unknown>; annotations: { annotator: string; round: string; version: number; scores: GoldScores; comment: string | null; reason: string | null }[]; final_scores: GoldScores | null }
export interface GoldCoverage { items: number; approved: number; rejected: number; approved_by_level: Record<string, number>; topics: number; label_kind: string; note: string }
export interface GoldAnnotator { user_id: string; role: string | null; annotations: number; kind: "human_teacher" | "human_admin" | "scripted_demo" | "rejected" | "unregistered" }
export interface GoldTeacher { user_id: string; email: string; full_name: string; active: boolean; state: "unregistered" | "human_teacher" | "scripted_demo" | "rejected" | "human_admin"; guide_acknowledged: boolean; labels: number; assigned_items: number; last_decision: { kind: string; at: string; by: string; note: string } | null }
export interface GoldDecision { kind: string; at: string; by: string; note: string }
export interface GoldAgreement { pairs: number; mean_abs_diff: Record<string, number> | null; mean_abs_diff_total_of_100?: number; needs_adjudication: number; needs_adjudication_rate: number | null; adjudications_recorded?: number; adjudication_rate_of_pairs?: number | null }
export interface GoldProgress { research_items: number; research_status: Record<string, number>; workflow_demo_items: number; workflow_demo_status: Record<string, number>; human_agreement: GoldAgreement; all_accounts_agreement_includes_scripted: GoldAgreement; annotator_kinds: Record<string, number>; note: string }
export interface GoldReadiness { eligible_items: number; by_level: Record<string, number>; topics: number; script_groups: number; ready_for_experiment: boolean; blocking_reasons: string[]; note: string }
export interface GoldAuditRow { at: string; actor: string; role: string; action: string; item_id: string | null; version_id: string | null; detail: Record<string, unknown> }
export interface GoldMe { attestation: string; state: "ready" | "guide_not_acknowledged" | "demo_account" | "pending_admin_verification"; guide_version: string; guide_acknowledged: boolean; open_items: number; items_labelled_by_me: number; message: string }
export interface GoldFunnel { research_items: number; first_review: number; second_review: number; disagreement: number; adjudicated: number; approved: number; rejected: number; missing_first: number; missing_second: number; items_with_cannot_assess: number; items_flagged_by_two_or_more_teachers: number; inter_rater_agreement: string }
export interface GoldPlan { applied: boolean; items: number; load: Record<string, number>; plan: { item_id: string; teachers: string[] }[] }
export interface GoldExport { version: { id: string; name: string; version_no: number; label_kind: string; seed: number | null }; content_sha256: string; recomputed_sha256: string; hash_verified: boolean; members: number; split_counts: Record<string, number>; split_leakage_groups: string[]; eligible_for_evaluation: boolean; workflow_demo_only: boolean; caveat: string; rows: unknown[] }
export interface GoldVersion { id: string; name: string; version_no: number; status: string; label_kind: string; members: number; content_sha256: string | null; seed: number | null }

const T = "/teacher/synthetic-gold";
const A = "/admin/synthetic-gold";
const post = <R,>(p: string, body: unknown) => apiClient<R>(p, { method: "POST", body: JSON.stringify(body) });

export const goldTeacher = {
  me: () => apiClient<GoldMe>(`${T}/me`),
  acknowledge: () => post(`${T}/guide/acknowledge`, {}),
  cannotAssess: (id: string, reason: string) => post(`${T}/items/${id}/cannot-assess`, { reason }),
  queue: () => apiClient<GoldQueueItem[]>(`${T}/queue`),
  adjudicationQueue: () => apiClient<GoldQueueItem[]>(`${T}/adjudication-queue`),
  item: (id: string) => apiClient<GoldItemView>(`${T}/items/${id}`),
  audio: (id: string) => fetchAuthorizedBlob(`${T}/items/${id}/audio`),
  annotate: (id: string, scores: GoldScores, comment?: string) => post<{ round: string; version: number }>(`${T}/items/${id}/annotations`, { scores, comment }),
  adjudicate: (id: string, scores: GoldScores, reason: string, comment?: string) => post(`${T}/items/${id}/adjudication`, { scores, reason, comment }),
};

export const goldAdmin = {
  items: () => apiClient<GoldAdminItem[]>(`${A}/items`),
  coverage: () => apiClient<GoldCoverage>(`${A}/coverage`),
  versions: () => apiClient<GoldVersion[]>(`${A}/dataset-versions`),
  exportVersion: (id: string) => apiClient<GoldExport>(`${A}/dataset-versions/${id}/export`),
  funnel: () => apiClient<GoldFunnel>(`${A}/funnel`),
  assign: (item_ids: string[], teacher_id: string, action: "assign" | "unassign", note?: string) => post(`${A}/assignments`, { item_ids, teacher_id, action, note }),
  plan: (teacher_ids: string[], apply: boolean) => post<GoldPlan>(`${A}/assignments/plan`, { teacher_ids, apply }),
  annotators: () => apiClient<GoldAnnotator[]>(`${A}/annotators`),
  teachers: () => apiClient<GoldTeacher[]>(`${A}/teachers`),
  history: (userId: string) => apiClient<GoldDecision[]>(`${A}/annotators/${userId}/history`),
  attest: (user_id: string, kind: string, note: string) => post(`${A}/annotators/attest`, { user_id, kind, note }),
  progress: () => apiClient<GoldProgress>(`${A}/progress`),
  readiness: () => apiClient<GoldReadiness>(`${A}/readiness`),
  audit: () => apiClient<GoldAuditRow[]>(`${A}/audit?limit=50`),
  decide: (id: string, decision: "approve" | "reject", reason?: string) => post(`${A}/items/${id}/decision`, { decision, reason }),
};
