import { apiClient } from "@/services/api-client";
import { AccountStatus, UserRole } from "@/types/user";
import {
  AccountDeletionCheck,
  AccountDeletionFeatureStatus,
  AccountDeletionResult,
  AdminStats,
  AdminTimeSeries,
  AdminSupportRequest,
  AdminSupportRequestList,
  AdminUser,
  AdminUserList,
} from "@/types/admin";

export const adminService = {
  async getStats(): Promise<AdminStats> {
    return apiClient<AdminStats>("/admin/stats");
  },

  async getTimeSeries(days: number = 30): Promise<AdminTimeSeries> {
    return apiClient<AdminTimeSeries>(`/admin/stats/timeseries?days=${days}`);
  },

  async listUsers(params: {
    search?: string;
    role?: UserRole;
    isActive?: boolean;
    accountStatus?: AccountStatus;
    page?: number;
    pageSize?: number;
  }): Promise<AdminUserList> {
    const query = new URLSearchParams();
    if (params.search) query.set("search", params.search);
    if (params.role) query.set("role", params.role);
    if (params.isActive !== undefined) query.set("is_active", String(params.isActive));
    if (params.accountStatus) query.set("account_status", params.accountStatus);
    query.set("page", String(params.page ?? 1));
    query.set("page_size", String(params.pageSize ?? 20));
    return apiClient<AdminUserList>(`/admin/users?${query.toString()}`);
  },

  async createUser(payload: {
    email: string;
    password: string;
    fullName: string;
    role: UserRole;
  }): Promise<AdminUser> {
    return apiClient<AdminUser>("/admin/users", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  async updateUser(
    userId: string,
    payload: { fullName?: string; role?: UserRole; isActive?: boolean; accountStatus?: AccountStatus }
  ): Promise<AdminUser> {
    return apiClient<AdminUser>(`/admin/users/${userId}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    });
  },

  // Admin account deletion: the server (and the database function behind it) re-validates everything on every call.
  async getAccountDeletionStatus(): Promise<AccountDeletionFeatureStatus> {
    return apiClient<AccountDeletionFeatureStatus>("/admin/account-deletion/status");
  },

  async checkUserDeletion(userId: string): Promise<AccountDeletionCheck> {
    return apiClient<AccountDeletionCheck>(`/admin/users/${userId}/deletion-check`, { method: "POST" });
  },

  async deleteUser(userId: string, payload: { confirmEmail: string; operationId: string }): Promise<AccountDeletionResult> {
    return apiClient<AccountDeletionResult>(`/admin/users/${userId}`, {
      method: "DELETE",
      body: JSON.stringify(payload),
    });
  },

  async listSupportRequests(params: {
    status?: "open" | "resolved";
    page?: number;
    pageSize?: number;
  }): Promise<AdminSupportRequestList> {
    const query = new URLSearchParams();
    if (params.status) query.set("status", params.status);
    query.set("page", String(params.page ?? 1));
    query.set("page_size", String(params.pageSize ?? 20));
    return apiClient<AdminSupportRequestList>(`/admin/support-requests?${query.toString()}`);
  },

  async resolveSupportRequest(requestId: string): Promise<AdminSupportRequest> {
    return apiClient<AdminSupportRequest>(`/admin/support-requests/${requestId}/resolve`, {
      method: "PATCH",
    });
  },
};
