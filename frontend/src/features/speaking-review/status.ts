// Display rules of the Speaking review stage (pure, unit-tested in tests/speaking-review.test.mjs). A status always comes from the backend; this file only names it.
import type { ReviewGroup, ReviewStatus, RubricKey, StageKey } from "../../types/speaking-review";

type Tone = "info" | "success" | "warning" | "destructive" | "secondary";

export const REVIEW_STATUS: Record<ReviewStatus, { label: string; tone: Tone }> = {
  SUBMITTED: { label: "Đã nộp", tone: "secondary" },
  AI_PROCESSING: { label: "AI đang chấm", tone: "info" },
  AI_FAILED: { label: "AI chấm chưa thành công", tone: "destructive" },
  AI_EVALUATED: { label: "AI đã chấm", tone: "success" },
  TEACHER_ASSIGNMENT_FAILED: { label: "Chưa phân công được Giáo viên", tone: "destructive" },
  WAITING_FOR_TEACHER: { label: "Chờ Giáo viên chấm", tone: "warning" },
  TEACHER_REVIEWING: { label: "Giáo viên đang chấm", tone: "info" },
  TEACHER_REVIEW_COMPLETED: { label: "Giáo viên đã chấm xong", tone: "success" },
  ADMIN_ASSIGNMENT_FAILED: { label: "Chưa phân công được Admin", tone: "destructive" },
  WAITING_FOR_ADMIN: { label: "Chờ Admin duyệt", tone: "warning" },
  ADMIN_REVIEWING: { label: "Admin đang duyệt", tone: "info" },
  REVISION_REQUESTED: { label: "Admin yêu cầu chấm lại", tone: "warning" },
  ADMIN_APPROVED: { label: "Admin đã duyệt", tone: "success" },
  ADMIN_REJECTED: { label: "Admin từ chối", tone: "destructive" },
};

export function statusOf(status: string): { label: string; tone: Tone } {
  return REVIEW_STATUS[status as ReviewStatus] ?? { label: "Chưa xác định", tone: "secondary" };
}

/** The four steps a Student follows. `failed` marks the step that needs attention. */
export const STUDENT_STEPS = ["Nộp bài", "AI chấm", "Giáo viên chấm", "Admin duyệt"] as const;
const STEP_INDEX: Partial<Record<ReviewStatus, number>> = {
  SUBMITTED: 1,
  AI_PROCESSING: 1,
  AI_FAILED: 1,
  AI_EVALUATED: 2,
  TEACHER_ASSIGNMENT_FAILED: 2,
  WAITING_FOR_TEACHER: 2,
  TEACHER_REVIEWING: 2,
  REVISION_REQUESTED: 2,
  TEACHER_REVIEW_COMPLETED: 3,
  ADMIN_ASSIGNMENT_FAILED: 3,
  WAITING_FOR_ADMIN: 3,
  ADMIN_REVIEWING: 3,
  ADMIN_APPROVED: 4,
  ADMIN_REJECTED: 4,
};
/** Number of finished steps (0-4). */
export const finishedSteps = (status: ReviewStatus): number => STEP_INDEX[status] ?? 0;

export const isFinal = (status: string): boolean => status === "ADMIN_APPROVED" || status === "ADMIN_REJECTED";
/** A page that shows this status should keep asking the backend for news. */
export const isWaiting = (status: string): boolean => !isFinal(status) && status !== "AI_FAILED";

export const RUBRIC: { key: RubricKey; label: string; max: number }[] = [
  { key: "content", label: "Nội dung", max: 40 },
  { key: "grammar", label: "Ngữ pháp", max: 25 },
  { key: "vocabulary", label: "Từ vựng", max: 20 },
  { key: "fluency", label: "Mạch lạc", max: 15 },
];

/** From a submission to a trained model: seven separate facts, in order. Admin approval is the end of the review, not an entry into a dataset. */
export const STAGES: { key: StageKey; label: string }[] = [
  { key: "submitted", label: "Đã nộp bài Speaking" },
  { key: "aiScored", label: "AI đã chấm" },
  { key: "teacherReviewed", label: "Giáo viên đã chấm" },
  { key: "adminApproved", label: "Admin đã duyệt" },
  { key: "datasetEligible", label: "Đủ điều kiện dataset" },
  { key: "ingested", label: "Đã đưa vào dataset" },
  { key: "usedInTraining", label: "Đã dùng để huấn luyện" },
];

export const GROUPS: { key: ReviewGroup; label: string }[] = [
  { key: "ai_processing", label: "AI đang chấm" },
  { key: "ai_failed", label: "AI lỗi" },
  { key: "waiting_teacher", label: "Chờ Giáo viên" },
  { key: "teacher_reviewing", label: "Giáo viên đang chấm" },
  { key: "teacher_completed", label: "Giáo viên đã hoàn thành" },
  { key: "waiting_admin", label: "Chờ Admin" },
  { key: "admin_reviewing", label: "Admin đang duyệt" },
  { key: "approved", label: "Admin đã duyệt" },
  { key: "rejected", label: "Admin từ chối" },
  { key: "assignment_failed", label: "Lỗi phân công" },
  { key: "dataset_eligible", label: "Đủ điều kiện dataset" },
  { key: "dataset_blocked", label: "Chưa đủ điều kiện dataset" },
];

/** Form check before sending; the backend repeats every rule. Returns the first problem in plain words, or null. */
export function reviewProblem(scores: Record<RubricKey, string>, labels: string[], explanation: string, feedback: string): string | null {
  for (const r of RUBRIC) {
    const raw = scores[r.key].trim().replace(",", ".");
    const v = Number(raw);
    if (raw === "" || !Number.isFinite(v) || v < 0 || v > r.max) return `Điểm ${r.label} phải là số từ 0 đến ${r.max}.`;
  }
  if (labels.length === 0) return "Hãy chọn ít nhất một nhãn.";
  if (explanation.trim().length < 10) return "Giải thích cần ít nhất 10 ký tự.";
  if (feedback.trim().length < 10) return "Nhận xét cho học viên cần ít nhất 10 ký tự.";
  return null;
}

const EXCLUSIVE = [["ai_score_agree", "ai_score_too_high", "ai_score_too_low"], ["transcript_accurate", "transcript_errors"], ["audio_clear", "audio_noisy"]];
/** Toggles a label; choosing one of a contradicting group replaces the other. */
export function toggleLabel(current: string[], key: string): string[] {
  if (current.includes(key)) return current.filter((k) => k !== key);
  const group = EXCLUSIVE.find((g) => g.includes(key)) ?? [];
  return [...current.filter((k) => !group.includes(k)), key];
}

export const signed = (n: number): string => (n > 0 ? `+${n}` : `${n}`);

export function gpuText(g: { temperatureC: number | null; state: string; warnC: number; stopC: number }): string {
  if (g.state === "unmonitored" || g.temperatureC === null) return "không đọc được · toàn bộ AI tạm dừng (hãy bật trình theo dõi nhiệt độ)";
  if (g.state === "stopped") return `${g.temperatureC}°C · AI tạm dừng (giới hạn ${g.stopC}°C)`;
  if (g.state === "warning") return `${g.temperatureC}°C · chờ hạ nhiệt trước bài kế tiếp (cảnh báo ${g.warnC}°C)`;
  return `${g.temperatureC}°C`;
}
