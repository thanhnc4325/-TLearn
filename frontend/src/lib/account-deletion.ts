/**
 * Admin account deletion (owner decisions D1-D6): pure UI helpers. NONE of these is a security boundary — the backend and, finally, the database
 * function `admin_delete_user_account` re-check everything (Admin actor, protected accounts, allowlist, exact e-mail, locking, audit).
 */

export type AccountDeletionStatus = "eligible" | "blocked" | "protected";

/** Exact match, like the database: only surrounding spaces are ignored; letter case must match the stored e-mail. */
export function emailConfirmationMatches(input: string, email: string): boolean {
  return email.length > 0 && input.trim() === email;
}

/** Hide "Xóa" when the feature is off, for the Primary Admin, for protected accounts and for the signed-in Admin's own row
 *  (display only; the server and the database refuse these too). Other Admin accounts may be offered: the database still applies every rule,
 *  including "never the last active Admin". */
export function canOfferDeletion(
  target: { id: string; role: string; deletionProtected?: boolean; primaryAdmin?: boolean },
  currentUserId: string | undefined | null,
  featureEnabled: boolean,
): boolean {
  return (
    featureEnabled &&
    target.primaryAdmin !== true &&
    target.deletionProtected !== true &&
    !!currentUserId &&
    target.id !== currentUserId
  );
}

/** Hide "Khóa" / "Hạn chế lại" / role change for the Primary Admin (display only; the server refuses them). */
export function canChangeAccountState(target: { primaryAdmin?: boolean }): boolean {
  return target.primaryAdmin !== true;
}

/** Data the database may delete together with an eligible account (decision D3). */
export const ALLOWED_CATEGORY_LABELS: Record<string, string> = {
  enrollments: "Ghi danh khóa học",
  progress: "Tiến độ học",
  chat_sessions: "Phiên trò chuyện AI",
  chat_messages: "Tin nhắn trò chuyện AI",
  student_notes: "Ghi chú",
  support_requests: "Yêu cầu hỗ trợ",
  password_reset_tokens: "Mã đặt lại mật khẩu",
  courses: "Khóa học trống (không có bài học, học viên)",
};

/** Reasons that block a deletion. */
export const BLOCKED_CATEGORY_LABELS: Record<string, string> = {
  CONSENT_RECORDS: "Lịch sử đồng ý (consent)",
  AUDIT_RECORDS: "Nhật ký kiểm toán",
  CAPTURE_RECORDS: "Bản ghi thu âm được niêm phong",
  SPEAKING_RECORDS: "Luyện nói, bản ghi âm, kết quả chấm điểm",
  SUBMISSION_RECORDS: "Bài nộp, kết quả chấm bài",
  SYNTHETIC_GOLD_RECORDS: "Dữ liệu gán nhãn chuẩn",
  AI_TRAINING_RECORDS: "Dữ liệu huấn luyện, lịch sử mô hình AI",
  NON_EMPTY_COURSE: "Khóa học còn bài học hoặc học viên",
  OTHER_LEARNING_DATA: "Dữ liệu học tập khác",
  UNKNOWN_DEPENDENCY: "Liên kết dữ liệu chưa được rà soát",
};

export function allowedCountRows(allowed: Record<string, number>): { key: string; label: string; count: number }[] {
  return Object.keys(ALLOWED_CATEGORY_LABELS)
    .filter((key) => (allowed[key] ?? 0) > 0)
    .map((key) => ({ key, label: ALLOWED_CATEGORY_LABELS[key], count: allowed[key] }));
}

export function blockedCountRows(blocked: Record<string, number>): { key: string; label: string; count: number }[] {
  return Object.entries(blocked)
    .filter(([, count]) => count > 0)
    .map(([key, count]) => ({ key, label: BLOCKED_CATEGORY_LABELS[key] ?? "Dữ liệu liên kết khác", count }));
}

/** The delete call may only report success when the backend confirmed a committed deletion. */
export function isConfirmedDeletion(result: unknown): boolean {
  return typeof result === "object" && result !== null && (result as { status?: unknown }).status === "deleted";
}
