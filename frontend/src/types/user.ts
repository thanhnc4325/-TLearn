export type UserRole = "student" | "teacher" | "admin";

/** ACCOUNT_ACTIVATION_IMPLEMENTATION_REPORT.md -- separate from whether the
 * account can log in at all (that's purely a backend `is_active` concern,
 * never surfaced to the frontend as a field to branch on). A self-registered
 * Student/Teacher starts "pending_activation" and only gets full role
 * features once an Admin sets this to "active". Admin accounts are always
 * "active" in practice. */
export type AccountStatus = "pending_activation" | "active";

export interface User {
  id: string;
  email: string;
  fullName: string;
  role: UserRole;
  avatarUrl?: string;
  accountStatus: AccountStatus;
  createdAt: string;
}

export interface AuthState {
  user: User | null;
  token: string | null;
  isAuthenticated: boolean;
}

