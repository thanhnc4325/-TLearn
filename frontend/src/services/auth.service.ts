/**
 * Auth Service.
 *
 * Connected to the real FastAPI backend:
 * - POST /auth/login
 * - POST /auth/register
 * - GET  /auth/me
 */

import { apiClient } from "./api-client";
import { User, UserRole } from "@/types/user";

export interface ConsentAcceptance {
  serviceProcessing: boolean;
  aiTraining: boolean;
}

export interface ConsentDocument {
  type: "service_processing" | "ai_training";
  version: string;
  sha256: string;
  title: string;
  body: string;
  legalStatus: string;
}

export interface ConsentState {
  consents: { type: string; effective: boolean; status: string; grantedVersion: string | null; currentVersion: string; versionChanged: boolean; recordedAt: string | null }[];
  missing: string[];
  complete: boolean;
  documents: ConsentDocument[];
  history: { type: string; status: string; version: string; sha256: string; source: string; reason: string | null; at: string }[];
}

export interface LoginPayload {
  email: string;
  password: string;
  consents?: ConsentAcceptance;
}

export interface RegisterPayload {
  email: string;
  password: string;
  fullName: string;
  /** Student or Teacher only -- Admin self-registration is rejected by the
   * backend regardless (ACCOUNT_ACTIVATION_IMPLEMENTATION_REPORT.md). */
  role: UserRole;
  consents?: ConsentAcceptance;
}

export interface AuthResponse {
  user: User;
  token: string;
}

export const authService = {
  async login(payload: LoginPayload): Promise<AuthResponse> {
    return apiClient<AuthResponse>("/auth/login", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  async register(payload: RegisterPayload): Promise<AuthResponse> {
    return apiClient<AuthResponse>("/auth/register", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  async getConsentDocuments(): Promise<{ documents: ConsentDocument[]; enforced: boolean }> {
    return apiClient("/auth/consent-documents");
  },

  async getConsents(): Promise<ConsentState> {
    return apiClient<ConsentState>("/auth/consents");
  },

  async withdrawConsent(consentType: string, reason?: string): Promise<void> {
    await apiClient("/auth/consents/withdraw", { method: "POST", body: JSON.stringify({ consentType, reason }) });
  },

  async getCurrentUser(): Promise<User> {
    // Suppressed: this is the routine "am I still logged in?" check that
    // useAuthStore.hydrate() runs on every single page load (Navbar calls
    // it unconditionally, on every route, including public ones) -- a 401
    // here is expected/routine for an anonymous visitor or a stale token,
    // not a "you were using the app and your session just expired" event.
    // hydrate() already handles this 401 gracefully itself (clears the
    // token, sets logged-out state); see api-client.ts's own doc for why
    // this must not ALSO trigger the global session-expired redirect.
    return apiClient<User>("/auth/me", {}, { suppressSessionExpiredEvent: true });
  },

  async updateProfile(payload: { fullName?: string; avatarUrl?: string }): Promise<User> {
    return apiClient<User>("/auth/me", {
      method: "PATCH",
      body: JSON.stringify(payload),
    });
  },

  async changePassword(payload: { currentPassword: string; newPassword: string }): Promise<void> {
    await apiClient<{ success: boolean }>("/auth/change-password", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  async forgotPassword(email: string): Promise<{ success: boolean }> {
    return apiClient<{ success: boolean }>("/auth/forgot-password", {
      method: "POST",
      body: JSON.stringify({ email }),
    });
  },

  async resetPassword(token: string, newPassword: string): Promise<void> {
    await apiClient<{ success: boolean }>("/auth/reset-password", {
      method: "POST",
      body: JSON.stringify({ token, newPassword }),
    });
  },

  async logout(): Promise<void> {
    // Revoke the refresh token on the server and clear its httpOnly cookie (R16-D01). The local token is
    // removed whatever the network outcome: a failed call must never keep the user signed in on this device.
    if (typeof window !== "undefined") {
      localStorage.removeItem("tlearn_token");
    }
    try {
      // keepalive: the UI navigates away right after logout; the revocation request must still complete
      await apiClient<{ success: boolean }>("/auth/logout", { method: "POST", keepalive: true });
    } catch {
      /* already signed out locally; the server-side token expires on its own (refresh_token_expire_days) */
    }
  },
};

