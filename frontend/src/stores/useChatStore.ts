import { create } from "zustand";
import { ChatMessage, ChatSession } from "@/types/chat";
import { chatService, ChatStreamError } from "@/services/chat.service";
import { ApiError } from "@/services/api-client";

/** The one in-flight streamed answer (Stop button aborts it). Module-level: never serialised into state. */
let activeAbort: AbortController | null = null;

const SUPPLEMENTARY_MARKER = "**Kiến thức bổ sung, không có trong slide:**";

/** Keep in sync with backend chat_service.MAX_PROMPT_CHARS. */
export const MAX_PROMPT_CHARS = 1000;

/**
 * Client-side UUID v4. `crypto.randomUUID` only exists in secure contexts, and the
 * app is also reached over plain http on the LAN, so fall back to getRandomValues.
 */
function newId(): string {
  const c = globalThis.crypto;
  if (typeof c?.randomUUID === "function") return c.randomUUID();
  const b = new Uint8Array(16);
  c.getRandomValues(b);
  b[6] = (b[6] & 0x0f) | 0x40;
  b[8] = (b[8] & 0x3f) | 0x80;
  const h = Array.from(b, (x) => x.toString(16).padStart(2, "0")).join("");
  return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`;
}

interface Failure {
  message: string;
  /**
   * Safe to resend the same ids: the server did not (fully) handle the request, or
   * its saved result is returned idempotently. 4xx errors are the caller's problem
   * and retrying the same request cannot fix them.
   */
  retryable: boolean;
}

function describeFailure(err: unknown): Failure {
  if (err instanceof ChatStreamError) {
    // Failed during generation: the question is saved and resending the same ids is safe.
    return { message: err.message, retryable: true };
  }
  if (err instanceof ApiError && err.status === 409) {
    // The same question is still being answered by an earlier request (e.g. another tab): retry later.
    return { message: "Câu hỏi này đang được trả lời. Vui lòng đợi rồi thử lại.", retryable: true };
  }
  if (err instanceof ApiError) {
    if (err.status === 429) {
      return {
        message: "Bạn đã đạt giới hạn số câu hỏi AI hôm nay. Vui lòng thử lại vào ngày mai.",
        retryable: false,
      };
    }
    if (err.status >= 500) {
      return {
        message: "Trợ giảng AI hiện không phản hồi được, có thể do quá tải tạm thời.",
        retryable: true,
      };
    }
    return { message: err.message, retryable: false };
  }
  // fetch() itself rejected (offline, connection reset): nothing is known about what
  // the server did, and resending the same ids is idempotent.
  return {
    message: "Không kết nối được tới máy chủ. Hãy kiểm tra mạng rồi thử lại.",
    retryable: true,
  };
}

/** What a retry needs beyond the saved question text (local-only; not in history). */
const retryContext = new Map<string, { mode?: "default" | "full_lesson_summary"; page?: number }>();

interface ChatStore {
  sessions: ChatSession[];
  activeSessionId: string | null;
  activeLessonId: string | null;
  isSending: boolean;
  isLoadingHistory: boolean;
  error: string | null;

  // Loads real chat history for this lesson (GET /lessons/{lesson_id}/chat/history)
  // and resets local state when switching to a different lesson.
  initForLesson: (lessonId: string) => Promise<void>;
  sendMessage: (
    userPrompt: string,
    currentSlidePage?: number,
    mode?: "default" | "full_lesson_summary"
  ) => Promise<void>;
  /** Resends a failed question with the SAME session and message ids. */
  retryMessage: (messageId: string) => Promise<void>;
  /** Stops the answer being streamed. Nothing partial is saved; the question can be retried. */
  stopStreaming: () => void;
  rateMessage: (messageId: string, rating: "like" | "dislike") => void;
  createNewSession: () => void;
  selectSession: (sessionId: string) => void;
  getActiveMessages: () => ChatMessage[];
}

export const useChatStore = create<ChatStore>((set, get) => ({
  sessions: [],
  activeSessionId: null,
  activeLessonId: null,
  isSending: false,
  isLoadingHistory: false,
  error: null,

  getActiveMessages: () => {
    const { sessions, activeSessionId } = get();
    const session = sessions.find((s) => s.id === activeSessionId);
    return session ? session.messages : [];
  },

  initForLesson: async (lessonId: string) => {
    if (get().activeLessonId === lessonId) return; // already loaded for this lesson
    activeAbort?.abort(); // an answer still streaming for the previous lesson is stopped, never shown here
    set({
      sessions: [],
      activeSessionId: null,
      activeLessonId: lessonId,
      error: null,
      isLoadingHistory: true,
    });
    try {
      const history = await chatService.getChatHistory(lessonId);
      set({
        sessions: history,
        activeSessionId: history.length > 0 ? history[0].id : null,
        isLoadingHistory: false,
      });
    } catch {
      // No history yet, or the history call failed -- not fatal: a new
      // session is created automatically by the backend on first send.
      set({ isLoadingHistory: false });
    }
  },

  selectSession: (sessionId: string) => set({ activeSessionId: sessionId }),

  stopStreaming: () => {
    activeAbort?.abort();
  },

  createNewSession: () => {
    // No local session object is fabricated -- the next sendMessage generates a real
    // UUID for the new session and the backend creates the row under that id.
    set({ activeSessionId: null });
  },

  rateMessage: (messageId: string, rating: "like" | "dislike") => {
    let nextRating: "like" | "dislike" | null = rating;
    set((state) => ({
      sessions: state.sessions.map((session) => ({
        ...session,
        messages: session.messages.map((msg) => {
          if (msg.id !== messageId) return msg;
          nextRating = msg.rating === rating ? null : rating;
          return { ...msg, rating: nextRating };
        }),
      })),
    }));
    if (nextRating) {
      // Best-effort -- feedback is not critical path; keep the optimistic
      // UI state even if this call fails.
      chatService.sendFeedback(messageId, nextRating).catch(() => {});
    }
  },

  sendMessage: async (
    userPrompt: string,
    currentSlidePage?: number,
    mode?: "default" | "full_lesson_summary"
  ) => {
    const { activeLessonId, activeSessionId, isSending } = get();
    const prompt = userPrompt.trim();
    if (!prompt || isSending || !activeLessonId) return;
    if (prompt.length > MAX_PROMPT_CHARS) {
      set({ error: `Câu hỏi quá dài (${prompt.length}/${MAX_PROMPT_CHARS} ký tự). Vui lòng rút gọn.` });
      return;
    }

    // Both ids are real UUIDs from the start: no temporary id is ever sent to the
    // backend, and a retry can resend exactly the same pair.
    const sessionId = activeSessionId ?? newId();
    const messageId = newId();
    const isNewSession = !get().sessions.some((s) => s.id === sessionId);
    const now = new Date().toISOString();

    const userMsg: ChatMessage = {
      id: messageId,
      sessionId,
      role: "user",
      content: prompt,
      status: "pending",
      createdAt: now,
    };
    retryContext.set(messageId, { mode, page: currentSlidePage });

    set((state) => ({
      sessions: isNewSession
        ? [
            {
              id: sessionId,
              lessonId: activeLessonId,
              userId: "",
              title: prompt.slice(0, 30),
              createdAt: now,
              updatedAt: now,
              messages: [userMsg],
            },
            ...state.sessions,
          ]
        : state.sessions.map((s) =>
            s.id === sessionId ? { ...s, messages: [...s.messages, userMsg] } : s
          ),
      activeSessionId: sessionId,
      error: null,
    }));

    await runRequest({ lessonId: activeLessonId, sessionId, messageId, prompt, isNewSession });
  },

  retryMessage: async (messageId: string) => {
    const { activeLessonId, activeSessionId, isSending, sessions } = get();
    if (isSending || !activeLessonId || !activeSessionId) return;
    const session = sessions.find((s) => s.id === activeSessionId);
    const failed = session?.messages.find((m) => m.id === messageId);
    // Only a question that is currently failed can be retried (never a pending one,
    // so a double click cannot start two requests).
    if (!session || !failed || failed.role !== "user" || failed.status !== "failed") return;

    set((state) => ({
      error: null,
      sessions: state.sessions.map((s) =>
        s.id === session.id
          ? {
              ...s,
              messages: s.messages.map((m) =>
                m.id === messageId ? { ...m, status: "pending" as const, errorText: undefined } : m
              ),
            }
          : s
      ),
    }));
    await runRequest({
      lessonId: activeLessonId,
      sessionId: session.id,
      messageId,
      prompt: failed.content,
      isNewSession: false,
    });
  },
}));

async function runRequest(args: {
  lessonId: string;
  sessionId: string;
  messageId: string;
  prompt: string;
  isNewSession: boolean;
}): Promise<void> {
  const { lessonId, sessionId, messageId, prompt, isNewSession } = args;
  const ctx = retryContext.get(messageId);
  const placeholderId = `local-assistant-${messageId}`;
  const placeholder: ChatMessage = {
    id: placeholderId,
    sessionId,
    role: "assistant",
    content: "",
    isStreaming: true,
    createdAt: new Date().toISOString(),
  };

  useChatStore.setState((state) => ({
    isSending: true,
    sessions: state.sessions.map((s) =>
      s.id === sessionId ? { ...s, messages: [...s.messages, placeholder] } : s
    ),
  }));

  // Real streaming: the draft grows only with text the model has actually produced (SSE "delta" events).
  const draft = { answer: "", supplementary: "" };
  const renderDraft = () =>
    draft.supplementary
      ? `${draft.answer}\n\n${SUPPLEMENTARY_MARKER}\n${draft.supplementary}`
      : draft.answer;
  const controller = new AbortController();
  activeAbort = controller;

  try {
    const assistantMessage = await chatService.streamMessage(
      lessonId,
      { prompt, currentSlidePage: ctx?.page, sessionId, messageId, mode: ctx?.mode },
      {
        onDelta: (field, text) => {
          draft[field] += text;
          const content = renderDraft();
          useChatStore.setState((state) => ({
            sessions: state.sessions.map((s) =>
              s.id !== sessionId
                ? s
                : { ...s, messages: s.messages.map((m) => (m.id === placeholderId ? { ...m, content } : m)) }
            ),
          }));
        },
      },
      controller.signal
    );
    if (activeAbort === controller) activeAbort = null;
    retryContext.delete(messageId);
    const { metrics: _metrics, ...savedMessage } = assistantMessage as ChatMessage & { metrics?: unknown };
    void _metrics;
    useChatStore.setState((state) => ({
      isSending: false,
      activeSessionId: savedMessage.sessionId,
      sessions: state.sessions.map((s) =>
        s.id !== sessionId
          ? s
          : {
              ...s,
              id: savedMessage.sessionId,
              messages: s.messages.map((m) =>
                m.id === placeholderId
                  ? { ...savedMessage, isStreaming: false }
                  : m.id === messageId
                    ? { ...m, status: "completed" as const, errorText: undefined }
                    : m
              ),
            }
      ),
    }));
  } catch (err) {
    if (activeAbort === controller) activeAbort = null;
    const stopped = controller.signal.aborted;
    const failure: Failure = stopped
      ? {
          message: "Bạn đã dừng câu trả lời. Không có phần trả lời dở nào được lưu.",
          retryable: true,
        }
      : describeFailure(err);
    if (failure.retryable) {
      // The question stays (it is saved server-side once the request got that far)
      // and is shown as failed with a Retry button that reuses the same ids.
      useChatStore.setState((state) => ({
        isSending: false,
        error: null,
        sessions: state.sessions.map((s) =>
          s.id !== sessionId
            ? s
            : {
                ...s,
                messages: s.messages
                  .filter((m) => m.id !== placeholderId)
                  .map((m) =>
                    m.id === messageId
                      ? { ...m, status: "failed" as const, errorText: failure.message }
                      : m
                  ),
              }
        ),
      }));
    } else {
      // Rejected as invalid / forbidden / over quota: nothing was saved and retrying the
      // same request cannot help. Remove the local bubbles; the store `error` tells the
      // caller to put the text back into the input box.
      retryContext.delete(messageId);
      useChatStore.setState((state) => ({
        isSending: false,
        error: failure.message,
        activeSessionId: isNewSession ? null : state.activeSessionId,
        sessions: state.sessions
          .map((s) =>
            s.id !== sessionId
              ? s
              : { ...s, messages: s.messages.filter((m) => m.id !== placeholderId && m.id !== messageId) }
          )
          .filter((s) => !(isNewSession && s.id === sessionId)),
      }));
    }
  }
}
