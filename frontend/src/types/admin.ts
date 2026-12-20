import { AccountStatus, UserRole } from "@/types/user";

export interface AdminUser {
  id: string;
  email: string;
  fullName: string;
  role: UserRole;
  avatarUrl?: string;
  isActive: boolean;
  accountStatus: AccountStatus;
  createdAt: string;
  /** One of the 13 accounts protected from deletion (display hint; the server refuses them independently). */
  deletionProtected?: boolean;
  primaryAdmin?: boolean;
}

export interface PageInfo {
  page: number;
  pageSize: number;
  totalItems: number;
  totalPages: number;
}

export interface AdminUserList {
  items: AdminUser[];
  pageInfo: PageInfo;
}

export interface AdminStats {
  totalUsers: number;
  totalStudents: number;
  totalTeachers: number;
  totalAdmins: number;
  activeUsers: number;
  inactiveUsers: number;
  pendingActivationUsers: number;
  totalCourses: number;
  totalLessons: number;
  totalEnrollments: number;
  totalAssignments: number;
  totalSubmissions: number;
  totalGradedSubmissions: number;
  totalSpeakingSubmissions: number;
  totalChatSessions: number;
  openSupportRequests: number;
}

export interface AdminUserGrowthPoint {
  date: string;
  newUsers: number;
  cumulativeUsers: number;
}

export interface AdminActivityPoint {
  date: string;
  lessonCompletions: number;
  submissions: number;
  chatQuestions: number;
  speakingSessions: number;
}

export interface AdminLabelCount {
  key: string;
  count: number;
}

/** Read-only aggregates from GET /admin/stats/timeseries (UTC calendar days). */
export interface AdminTimeSeries {
  days: number;
  userGrowth: AdminUserGrowthPoint[];
  activity: AdminActivityPoint[];
  accountStatuses: AdminLabelCount[];
  roles: AdminLabelCount[];
  courseLevels: AdminLabelCount[];
}

export type SupportRequestStatus = "open" | "resolved";

export interface AdminSupportRequest {
  id: string;
  userId: string;
  userFullName: string;
  userEmail: string | null; // null = archived login identity (history kept, e-mail sealed)
  lessonId?: string;
  lessonTitle?: string;
  slidePageId?: string;
  message: string;
  status: SupportRequestStatus;
  createdAt: string;
}

export interface AdminSupportRequestList {
  items: AdminSupportRequest[];
  pageInfo: PageInfo;
}

// Admin account deletion (owner decisions D1-D6). Counts and explanations only; never private content.
export interface AccountDeletionFeatureStatus {
  enabled: boolean;
}

export interface AccountDeletionCheck {
  userId: string;
  email: string;
  fullName: string;
  role: UserRole;
  status: "eligible" | "blocked" | "protected";
  reasonCode: string;
  message: string;
  recommendation: string | null;
  dependencyCounts: { allowed: Record<string, number>; blocked: Record<string, number> };
  allowedDeletionCategories: string[];
  blockedCategories: string[];
}

export interface AccountDeletionResult {
  status: "deleted";
  userId: string;
  operationId: string;
  deletedCounts: Record<string, number>;
  replayed: boolean;
  message: string;
}
