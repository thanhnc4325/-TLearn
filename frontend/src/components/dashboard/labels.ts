/** Vietnamese display labels for backend enum keys. Unknown keys fall back to the raw key. */
const ROLE_LABELS: Record<string, string> = {
  student: "Học viên",
  teacher: "Giảng viên",
  admin: "Quản trị viên",
};

const ACCOUNT_STATUS_LABELS: Record<string, string> = {
  active: "Đã kích hoạt",
  pending_activation: "Chờ kích hoạt",
};

const LEVEL_LABELS: Record<string, string> = {
  beginner: "Cơ bản",
  intermediate: "Trung cấp",
  advanced: "Nâng cao",
};

export const roleLabel = (key: string) => ROLE_LABELS[key] ?? key;
export const accountStatusLabel = (key: string) => ACCOUNT_STATUS_LABELS[key] ?? key;
export const levelLabel = (key: string) => LEVEL_LABELS[key] ?? key;
