import { apiClient } from "@/services/api-client";

export interface SupportRequestPayload {
  lessonId?: string;
  slidePageId?: string;
  message: string;
}

export interface SupportRequestResult {
  id: string;
  lessonId?: string;
  slidePageId?: string;
  message: string;
  status: "open" | "resolved";
  createdAt: string;
}

export const supportService = {
  async createSupportRequest(payload: SupportRequestPayload): Promise<SupportRequestResult> {
    return apiClient<SupportRequestResult>("/support-requests", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },
};
