// Plain-language names of the backend's dataset rules. The backend decides; these only explain.
// Codes of labeling_eligibility.py: why a submission is not a training sample.
export const REASON_LABEL: Record<string, string> = {
  STUDENT_AI_TRAINING_CONSENT_MISSING: "Học viên chưa quyết định tham gia",
  STUDENT_AI_TRAINING_CONSENT_DECLINED: "Học viên chọn không tham gia",
  STUDENT_CONSENT_WITHDRAWN: "Học viên đã rút (chương trình hoặc bản ghi này)",
  CONSENT_VERSION_NOT_ACCEPTED: "Đồng ý theo phiên bản chính sách cũ",
  LOGIN_SERVICE_CONSENT_NOT_EFFECTIVE: "Đồng ý xử lý dịch vụ (lúc đăng nhập) không còn hiệu lực",
  LOGIN_AI_TRAINING_CONSENT_NOT_EFFECTIVE: "Đồng ý huấn luyện AI (lúc đăng nhập) không còn hiệu lực",
  SUBMISSION_NOT_FOUND: "Không có bài nộp này",
  NOT_A_STUDENT_SUBMISSION: "Không phải bài của học viên",
  SUBMISSION_NOT_COMPLETED: "Bài nộp chưa hoàn tất chấm điểm",
  AUDIO_UNAVAILABLE: "Không còn file âm thanh",
  LEGACY_SCORING_NOT_ELIGIBLE: "Ghi âm trước khi chính sách được phê duyệt (dữ liệu cũ)",
  CAPTURE_TIME_UNTRUSTED: "Không có thời điểm ghi âm tin cậy (D2)",
  DUPLICATE_SUBMISSION: "Đã là mẫu huấn luyện (không tạo trùng)",
  RETENTION_POLICY_BLOCKED: "Quá thời hạn lưu giữ",
  POLICY_NOT_APPROVED: "Chưa có chính sách Học viên được phê duyệt",
  ADULT_NOT_VERIFIED: "Chưa xác minh người trưởng thành (D-14)",
  SCHEMA_NOT_READY: "Cơ sở dữ liệu thiếu migration",
  AUTO_SUBMISSION_DISABLED: "Gửi tự động đang TẮT (D-25)",
  STANDING_PARTICIPATION_NOT_PERMITTED: "Chính sách không cho phép gửi tự động (G-10)",
};

// Checks of ingestion_service.py: what a training sample still lacks.
export const CHECK_LABEL: Record<string, string> = {
  source_is_student: "Mẫu của học viên (không trộn bản ghi giáo viên)",
  sample_approved: "Mẫu đã được duyệt",
  two_teacher_gold_review: "Hai giáo viên độc lập đã thống nhất (hoặc đã phân xử)",
  ai_training_consent: "Học viên còn đồng ý huấn luyện AI",
  teacher_labeling_consent: "Giáo viên review khi sự đồng ý tham gia còn hiệu lực",
  teacher_review_complete: "Giáo viên đã review xong",
  admin_approval_valid: "Admin đã duyệt (có lý do)",
  consent_effective: "Consent còn hiệu lực (đúng phiên bản + hash chính sách)",
  participation_effective: "Học viên vẫn đang tham gia",
  student_adult: "Học viên vẫn được xác nhận là người trưởng thành",
  recorded_after_policy: "Bản ghi được tạo sau khi chính sách được duyệt",
  retention_valid: "Còn trong thời hạn lưu giữ và còn âm thanh",
  no_duplicate: "Chưa nằm trong phiên bản này",
  version_open: "Phiên bản dataset còn ở dạng nháp và đúng task",
  not_excluded: "Không nằm trong danh sách loại trừ benchmark",
};

export function blockedReason(r: { code: string; source: string }): string {
  if (r.code === "NO_TRAINING_SAMPLE") return "Chưa có mẫu huấn luyện cho bản ghi này (chỉ được tạo khi học viên đồng ý huấn luyện AI).";
  const text = r.source === "ingestion" ? CHECK_LABEL[r.code] : REASON_LABEL[r.code];
  return text ? (r.source === "ingestion" ? `Chưa đạt: ${text}` : text) : r.code;
}
