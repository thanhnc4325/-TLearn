/**
 * AI Chat Assistant Service.
 *
 * Connected to the real FastAPI backend (backend/app/api/v1/chat.py, backend/app/schemas/chat.py):
 * - POST /lessons/{lesson_id}/chat/stream     — Round 17: REAL token streaming (Server-Sent Events). The answer
 *   text arrives while qwen3:8b is still generating it ("delta" events, a DRAFT); the "final" event carries the
 *   saved, sanitised ChatMessageOut, which replaces the draft. Nothing is simulated client-side.
 * - POST /lessons/{lesson_id}/chat            — the previous single JSON response (kept; used by tools/tests).
 * - GET  /lessons/{lesson_id}/chat/history
 * - POST /chat/messages/{message_id}/feedback
 *
 * Mock fixtures (`@/mocks/chat.mock`) are kept in the repo for tests but are not used by this production flow.
 */

import { apiClient, ApiError, openAuthorizedStream } from "./api-client";
import { ChatMessage, ChatSession } from "@/types/chat";
import { SseFrameReader } from "@/lib/sse";

export interface SendChatMessagePayload {
  prompt: string;
  currentSlidePage?: number;
  sessionId?: string;
  // Client-generated UUIDs: a retry resends the SAME messageId, so the backend
  // reuses the saved question (or returns the saved answer) instead of duplicating.
  messageId?: string;
  // LOCAL-AI-12E: omitted or "default" -> unchanged semantic top-5 retrieval.
  // "full_lesson_summary" -> only ever set by an explicit UI action (the
  // "Tóm tắt toàn bài" quick action), never inferred from `prompt` text.
  mode?: "default" | "full_lesson_summary";
}

export interface StreamHandlers {
  onMeta?: (meta: { questionId: string; sessionId: string; replayed: boolean }) => void;
  /** Decoded text appended to the draft `answer` or `supplementary` field. */
  onDelta?: (field: "answer" | "supplementary", text: string) => void;
}

/** The server reported a failure AFTER the stream started (the question is saved; a retry is safe). */
export class ChatStreamError extends Error {
  code: string;
  constructor(message: string, code: string) {
    super(message);
    this.name = "ChatStreamError";
    this.code = code;
  }
}

export const chatService = {
  async sendMessage(lessonId: string, payload: SendChatMessagePayload): Promise<ChatMessage> {
    return apiClient<ChatMessage>(`/lessons/${lessonId}/chat`, {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  /**
   * Streams one answer. Resolves with the FINAL saved message. Rejects with ApiError (refused before the stream
   * started: 403/404/409/422/429/503), ChatStreamError (failed during generation), or an AbortError when `signal`
   * was aborted (Stop button). A stream that ends without a final event is reported as a ChatStreamError.
   */
  async streamMessage(
    lessonId: string,
    payload: SendChatMessagePayload & { messageId: string },
    handlers: StreamHandlers,
    signal?: AbortSignal
  ): Promise<ChatMessage> {
    const response = await openAuthorizedStream(`/lessons/${lessonId}/chat/stream`, payload, signal);
    if (!response.body) throw new ApiError("Trình duyệt không hỗ trợ nhận câu trả lời dạng luồng.", 0);
    const reader = response.body.getReader();
    const decoder = new TextDecoder("utf-8");
    const frames = new SseFrameReader();
    try {
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        for (const [event, data] of frames.push(decoder.decode(value, { stream: true }))) {
          if (event === "meta") {
            handlers.onMeta?.(data as { questionId: string; sessionId: string; replayed: boolean });
          } else if (event === "delta") {
            const d = data as { field?: string; text?: string };
            if ((d.field === "answer" || d.field === "supplementary") && typeof d.text === "string") {
              handlers.onDelta?.(d.field, d.text);
            }
          } else if (event === "final") {
            return data as ChatMessage;
          } else if (event === "error") {
            const e = data as { message?: string; code?: string };
            throw new ChatStreamError(e.message || "Trợ giảng AI không trả lời được.", e.code || "stream_error");
          }
        }
      }
    } finally {
      reader.cancel().catch(() => {});
    }
    throw new ChatStreamError("Kết nối bị ngắt trước khi có câu trả lời hoàn chỉnh.", "stream_incomplete");
  },

  async getChatHistory(lessonId: string): Promise<ChatSession[]> {
    return apiClient<ChatSession[]>(`/lessons/${lessonId}/chat/history`);
  },

  async sendFeedback(
    messageId: string,
    rating: "like" | "dislike"
  ): Promise<{ success: boolean }> {
    return apiClient<{ success: boolean }>(`/chat/messages/${messageId}/feedback`, {
      method: "POST",
      body: JSON.stringify({ rating }),
    });
  },
};
