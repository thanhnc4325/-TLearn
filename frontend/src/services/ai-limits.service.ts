/**
 * Round 17: Admin management of the per-user daily AI request limit (backend/app/api/v1/admin.py
 * GET/PUT /admin/ai-limits, backend/app/services/ai_limit_service.py). One limit per user per day, shared by every
 * AI feature listed in `countedFeatures`; the change history is append-only.
 */
import { apiClient } from "./api-client";

export interface AiLimitHistoryItem {
  id: string;
  seq: number;
  dailyLimit: number | null;
  reason: string;
  createdAt: string;
  changedBy: { email: string | null; fullName: string | null }; // email null = archived Admin
}

export interface AiLimitConfig {
  effectiveLimit: number;
  /** What the quota check reads right now (shared cache); null if it could not be read. */
  enforcedLimit: number | null;
  source: "admin" | "environment";
  environmentDefault: number;
  minLimit: number;
  maxLimit: number;
  scope: string;
  countedFeatures: { key: string; label: string }[];
  timezone: string;
  nextResetAt: string;
  usageToday:
    | { available: true; day: string; usersWithUsage: number; requestsCounted: number; usersAtLimit: number }
    | { available: false; day: string };
  history: AiLimitHistoryItem[];
}

export const aiLimitsService = {
  get(): Promise<AiLimitConfig> {
    return apiClient<AiLimitConfig>("/admin/ai-limits");
  },
  /** `dailyLimit: null` returns to the environment default. */
  set(dailyLimit: number | null, reason: string): Promise<AiLimitConfig> {
    return apiClient<AiLimitConfig>("/admin/ai-limits", {
      method: "PUT",
      body: JSON.stringify({ dailyLimit, reason }),
    });
  },
};
