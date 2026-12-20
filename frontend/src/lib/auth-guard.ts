// Pure route-guard rules (no React, no browser APIs) so they can be unit-tested with the Node test runner.
import type { User } from "../types/user";

export const PUBLIC_EXACT = ["/", "/login", "/register", "/forgot-password", "/reset-password", "/privacy"];
const PENDING_ALLOWED_PREFIXES = ["/speaking", "/profile", "/pending-activation"];
// Teacher-area pages an admin may also open. Course management is shared: the backend allows TEACHER or ADMIN on
// course/lesson writes and the ownership check skips admin. Every other /teacher/* page stays teacher-only.
const ADMIN_ALLOWED_TEACHER_PREFIXES = ["/teacher/courses"];
const underPrefix = (path: string, p: string) => path === p || path.startsWith(p + "/");

export function homeFor(user: Pick<User, "role" | "accountStatus">): string {
  if (user.accountStatus === "pending_activation") return "/pending-activation";
  if (user.role === "admin") return "/admin";
  if (user.role === "teacher") return "/courses";
  return "/dashboard";
}

/** Pure decision used by the component and by the unit test: returns null (render) or the path to redirect to. */
export function guardDecision(path: string, user: Pick<User, "role" | "accountStatus"> | null, hasToken: boolean, checking: boolean): { redirect: string | null; wait: boolean } {
  if (PUBLIC_EXACT.includes(path)) return { redirect: null, wait: false };
  if (!hasToken && !user) return { redirect: `/login?next=${encodeURIComponent(path)}`, wait: true };
  if (!user) return { redirect: null, wait: true }; // token present, identity not confirmed yet (or the check failed for a network reason)
  void checking;
  if (user.accountStatus === "pending_activation") {
    const ok = PENDING_ALLOWED_PREFIXES.some((p) => path === p || path.startsWith(p + "/"));
    return ok ? { redirect: null, wait: false } : { redirect: "/pending-activation", wait: true };
  }
  if (path === "/admin" || path.startsWith("/admin/")) return user.role === "admin" ? { redirect: null, wait: false } : { redirect: homeFor(user), wait: true };
  if (path === "/teacher" || path.startsWith("/teacher/")) {
    const allowed = user.role === "teacher" || (user.role === "admin" && ADMIN_ALLOWED_TEACHER_PREFIXES.some((p) => underPrefix(path, p)));
    return allowed ? { redirect: null, wait: false } : { redirect: homeFor(user), wait: true };
  }
  return { redirect: null, wait: false };
}

