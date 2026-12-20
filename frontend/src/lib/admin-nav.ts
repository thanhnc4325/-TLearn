// Pure Admin navigation config (no React, no browser APIs) so the active-item rules can be unit-tested with the Node test runner.
// Organisation only: it changes which links are shown where, never who may open a route (see auth-guard.ts and the backend).

export interface NavItem {
  href: string;
  label: string;
  match: (path: string) => boolean;
}

const under = (path: string, p: string) => path === p || path.startsWith(p + "/");

/** The Model AI section is everything under /admin/ai (the existing AI routes; no paths were renamed). */
export const MODEL_AI_ROOT = "/admin/ai";
export const isModelAiPath = (path: string) => under(path, MODEL_AI_ROOT);

/** Primary Admin navigation, in display order. */
export const ADMIN_PRIMARY_NAV: NavItem[] = [
  { href: "/admin", label: "Tổng quan", match: (p) => p === "/admin" },
  { href: "/admin/users", label: "Người dùng", match: (p) => under(p, "/admin/users") },
  // Admin reuses the shared course-management pages (auth-guard allows admin on /teacher/courses and /teacher/courses/*).
  { href: "/teacher/courses", label: "Quản lý khóa học", match: (p) => under(p, "/teacher/courses") },
  { href: MODEL_AI_ROOT, label: "Model AI", match: isModelAiPath },
];

/** Secondary navigation shown only inside the Model AI section. Landing page = the existing AI Center (/admin/ai). */
export const MODEL_AI_NAV: NavItem[] = [
  { href: "/admin/ai", label: "AI Center", match: (p) => p === "/admin/ai" || under(p, "/admin/ai/documents") || under(p, "/admin/ai/rag-eval") },
  { href: "/admin/ai/center", label: "AI Lifecycle", match: (p) => under(p, "/admin/ai/center") },
  { href: "/admin/ai/training", label: "AI Training", match: (p) => under(p, "/admin/ai/training") },
  { href: "/admin/ai/training-data", label: "Dữ liệu huấn luyện", match: (p) => under(p, "/admin/ai/training-data") },
  { href: "/admin/ai/limits", label: "Giới hạn AI", match: (p) => under(p, "/admin/ai/limits") },
];
