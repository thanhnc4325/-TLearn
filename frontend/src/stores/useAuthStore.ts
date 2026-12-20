import { create } from "zustand";
import { User, UserRole } from "@/types/user";
import { authService, ConsentAcceptance } from "@/services/auth.service";
import { ApiError } from "@/services/api-client";

const TOKEN_KEY = "tlearn_token";
let hydrateInFlight: Promise<void> | null = null;

function getStoredToken(): string | null {
  if (typeof window === "undefined") return null;
  return localStorage.getItem(TOKEN_KEY);
}

interface AuthStore {
  user: User | null;
  token: string | null;
  isAuthenticated: boolean;
  isHydrating: boolean;
  /** true when the last session check failed for a NON-auth reason (network); the token is kept and the check can be retried. */
  hydrateError?: boolean;
  login: (email: string, password: string, consents?: ConsentAcceptance) => Promise<void>;
  register: (email: string, password: string, fullName: string, role: UserRole, consents?: ConsentAcceptance) => Promise<void>;
  logout: () => void;
  hydrate: () => Promise<void>;
  updateProfile: (fullName: string, avatarUrl?: string) => Promise<void>;
  changePassword: (currentPassword: string, newPassword: string) => Promise<void>;
}

export const useAuthStore = create<AuthStore>((set) => ({
  user: null,
  token: getStoredToken(),
  isAuthenticated: !!getStoredToken(),
  isHydrating: false,
  hydrateError: false,

  login: async (email: string, password: string, consents?: ConsentAcceptance) => {
    const result = await authService.login({ email, password, consents });
    if (typeof window !== "undefined") localStorage.setItem(TOKEN_KEY, result.token);
    set({ user: result.user, token: result.token, isAuthenticated: true });
  },

  register: async (email: string, password: string, fullName: string, role: UserRole, consents?: ConsentAcceptance) => {
    const result = await authService.register({ email, password, fullName, role, consents });
    if (typeof window !== "undefined") localStorage.setItem(TOKEN_KEY, result.token);
    set({ user: result.user, token: result.token, isAuthenticated: true });
  },

  logout: () => {
    authService.logout();
    set({ user: null, token: null, isAuthenticated: false });
  },

  // Restores session on page load from the persisted token (apiClient reads
  // the same "tlearn_token" key), by asking the backend who this token
  // belongs to. Clears the token if it's invalid/expired.
  hydrate: () => {
    // ONE in-flight check shared by every caller (Navbar + the page + the route guard used to each fire their own /auth/me).
    if (hydrateInFlight) return hydrateInFlight;
    hydrateInFlight = (async () => {
      const token = getStoredToken();
      if (!token) {
        set({ user: null, token: null, isAuthenticated: false });
        return;
      }
      set({ isHydrating: true });
      try {
        const user = await authService.getCurrentUser();
        set({ user, token, isAuthenticated: true, isHydrating: false });
      } catch (err) {
        // ROOT CAUSE of the post-login race: any failure here (including the browser aborting this request because the user navigated
        // away right after login) used to erase the shared localStorage token, logging the user out of the page they had just opened.
        // Only a server verdict that the token is invalid/expired (HTTP 401) may clear it; a network error or abort keeps the session.
        if (err instanceof ApiError && err.status === 401) {
          if (typeof window !== "undefined") localStorage.removeItem(TOKEN_KEY);
          set({ user: null, token: null, isAuthenticated: false, isHydrating: false });
        } else {
          set({ isHydrating: false, hydrateError: true });
        }
      } finally {
        hydrateInFlight = null;
      }
    })();
    return hydrateInFlight;
  },

  updateProfile: async (fullName: string, avatarUrl?: string) => {
    const user = await authService.updateProfile({ fullName, avatarUrl });
    set({ user });
  },

  changePassword: async (currentPassword: string, newPassword: string) => {
    await authService.changePassword({ currentPassword, newPassword });
  },
}));

