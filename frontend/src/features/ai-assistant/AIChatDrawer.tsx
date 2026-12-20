"use client";

import React, { useState, useRef, useEffect } from "react";
import { MAX_PROMPT_CHARS, useChatStore } from "@/stores/useChatStore";
import { useLessonStore } from "@/stores/useLessonStore";
import { AIChatMessageItem } from "./AIChatMessageItem";
import { Button } from "@/components/ui/button";
import { Sparkles, Plus, Send, Square, X, MessageSquare, Clock, ListChecks } from "lucide-react";

interface AIChatDrawerProps {
  lessonId: string;
  onCloseMobile?: () => void;
}

export function AIChatDrawer({ lessonId, onCloseMobile }: AIChatDrawerProps) {
  const {
    sessions,
    activeSessionId,
    getActiveMessages,
    sendMessage,
    createNewSession,
    selectSession,
    initForLesson,
    isSending,
    isLoadingHistory,
    error,
    stopStreaming,
  } = useChatStore();

  const currentPage = useLessonStore((s) => s.currentPage);

  const [inputVal, setInputVal] = useState("");
  const [showHistory, setShowHistory] = useState(false);
  const messagesEndRef = useRef<HTMLDivElement | null>(null);
  const inputRef = useRef<HTMLTextAreaElement | null>(null);

  const activeMessages = getActiveMessages();
  const trimmedLength = inputVal.trim().length;
  const isOverLimit = trimmedLength > MAX_PROMPT_CHARS;

  // Real chat history for THIS lesson only (GET /lessons/{lesson_id}/chat/history)
  useEffect(() => {
    if (lessonId) initForLesson(lessonId);
  }, [lessonId, initForLesson]);

  // Scroll to bottom when a message arrives
  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [activeMessages, isSending]);

  const handleSend = async (e?: React.FormEvent) => {
    if (e) e.preventDefault();
    if (!inputVal.trim() || isSending || isOverLimit) return;
    const prompt = inputVal;
    setInputVal("");
    await sendMessage(prompt, currentPage);
    // A request the backend rejected outright (validation, 403, over quota) saved
    // nothing, so the typed text goes back into the box. A retryable failure
    // (503, network) keeps the question as a failed bubble with a Retry button
    // instead, so the text is NOT restored (it would invite a duplicate).
    if (useChatStore.getState().error) {
      setInputVal(prompt);
    }
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      handleSend();
    }
  };

  const handleSuggestionClick = (question: string) => {
    sendMessage(question, currentPage);
  };

  // LOCAL-AI-12E: explicit UI action for full-lesson summarization — sets
  // `mode: "full_lesson_summary"` directly, never inferred from prompt
  // text. `isSending` guard (shared with the regular send button) prevents
  // a duplicate request from a double click.
  const handleFullLessonSummary = async () => {
    if (isSending) return;
    await sendMessage("Tóm tắt toàn bộ bài học", currentPage, "full_lesson_summary");
  };

  return (
    <div className="flex h-full w-full flex-col border-l border-slate-200 bg-slate-50/50 select-none">
      {/* Drawer Top Header */}
      <div className="flex items-center justify-between border-b border-slate-200 bg-white px-3.5 py-3 shadow-2xs">
        <div className="flex items-center gap-2">
          <div className="flex h-7 w-7 items-center justify-center rounded-lg bg-gradient-to-tr from-indigo-600 to-indigo-500 text-white shadow-xs">
            <Sparkles className="h-4 w-4" />
          </div>
          <div>
            <h3 className="text-xs font-bold text-slate-900 leading-tight">
              Trợ giảng AI
            </h3>
            <p className="text-xs text-slate-400">
              Giải đáp theo Slide {currentPage}
            </p>
          </div>
        </div>

        {/* Top Actions: + New Chat, History Toggle, Mobile Close */}
        <div className="flex items-center gap-1">
          <button
            type="button"
            onClick={() => {
              createNewSession();
              setShowHistory(false);
            }}
            title="Tạo đoạn chat mới"
            className="flex items-center gap-1 rounded-md border border-slate-200 bg-white px-2 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50 cursor-pointer shadow-2xs"
          >
            <Plus className="h-3 w-3 text-indigo-600" />
            <span>Chat mới</span>
          </button>

          <button
            type="button"
            onClick={() => setShowHistory(!showHistory)}
            title="Lịch sử hỏi đáp"
            className={`rounded-md p-1.5 transition-colors cursor-pointer ${
              showHistory
                ? "bg-indigo-100 text-indigo-700"
                : "text-slate-500 hover:bg-slate-100"
            }`}
          >
            <Clock className="h-4 w-4" />
          </button>

          {onCloseMobile && (
            <button
              type="button"
              onClick={onCloseMobile}
              aria-label="Đóng Trợ giảng AI"
              className="rounded-md p-1.5 text-slate-400 hover:bg-slate-100 2xl:hidden"
            >
              <X className="h-4 w-4" />
            </button>
          )}
        </div>
      </div>

      {/* History Session Popover / Drawer */}
      {showHistory && (
        <div className="border-b border-slate-200 bg-white p-3 shadow-xs space-y-2 max-h-56 overflow-y-auto">
          <div className="flex items-center justify-between text-xs font-bold text-slate-400 uppercase tracking-wider">
            <span>Các cuộc trò chuyện trước</span>
            <button
              onClick={() => setShowHistory(false)}
              className="text-slate-400 hover:text-slate-600"
            >
              Đóng
            </button>
          </div>
          <div className="space-y-1">
            {sessions.map((s) => (
              <button
                key={s.id}
                onClick={() => {
                  selectSession(s.id);
                  setShowHistory(false);
                }}
                className={`flex w-full items-center justify-between rounded-lg px-2.5 py-1.5 text-left text-xs transition-colors cursor-pointer ${
                  s.id === activeSessionId
                    ? "bg-indigo-50 font-bold text-indigo-900"
                    : "text-slate-600 hover:bg-slate-50"
                }`}
              >
                <div className="flex items-center gap-2 truncate">
                  <MessageSquare className="h-3.5 w-3.5 text-slate-400 shrink-0" />
                  <span className="truncate">{s.title}</span>
                </div>
                <span className="text-xs text-slate-400 shrink-0">
                  {s.messages.length} tin
                </span>
              </button>
            ))}
          </div>
        </div>
      )}

      {/* Message List */}
      <div className="flex-1 overflow-y-auto p-3.5 space-y-4">
        {isLoadingHistory && (
          <p className="text-center text-xs text-slate-400">Đang tải lịch sử hỏi đáp...</p>
        )}

        {!isLoadingHistory && activeMessages.length === 0 && (
          <div className="flex h-full flex-col items-center justify-center gap-1.5 text-center px-4">
            <Sparkles className="h-5 w-5 text-indigo-300" />
            <p className="text-xs text-slate-500">
              Đặt câu hỏi về nội dung bài học này, Trợ giảng AI sẽ trả lời dựa trên slide bạn đang xem.
            </p>
          </div>
        )}

        {activeMessages.map((msg, index) => (
          <AIChatMessageItem
            key={msg.id}
            message={msg}
            onSelectSuggestion={handleSuggestionClick}
            canRetry={index === activeMessages.length - 1}
          />
        ))}
        <div ref={messagesEndRef} />
      </div>

      {/* Error banner (e.g. AI provider 503) — never a fake answer */}
      {error && (
        <div className="border-t border-red-100 bg-red-50 px-3.5 py-2 text-xs text-red-600">
          {error}
        </div>
      )}

      {/* Chat Input Area */}
      <div className="border-t border-slate-200 bg-white p-3">
        <button
          type="button"
          onClick={handleFullLessonSummary}
          disabled={isSending}
          title="Yêu cầu AI tổng hợp toàn bộ nội dung bài học, không chỉ phần liên quan đến câu hỏi"
          className="mb-2 flex w-full items-center justify-center gap-1.5 rounded-lg border border-indigo-200 bg-indigo-50 px-3 py-1.5 text-xs font-semibold text-indigo-700 transition-colors hover:bg-indigo-100 disabled:cursor-not-allowed disabled:opacity-50"
        >
          <ListChecks className="h-3.5 w-3.5" />
          <span>Tóm tắt toàn bài</span>
        </button>
        <form onSubmit={handleSend} className="relative flex flex-col gap-2">
          <div className="relative rounded-xl border border-slate-200 bg-slate-50/70 focus-within:border-indigo-500 focus-within:bg-white focus-within:ring-1 focus-within:ring-indigo-500 transition-all">
            <textarea
              ref={inputRef}
              value={inputVal}
              onChange={(e) => setInputVal(e.target.value)}
              onKeyDown={handleKeyDown}
              rows={2}
              placeholder="Hỏi bất cứ điều gì về bài học này..."
              className="w-full resize-none bg-transparent p-2.5 text-xs text-slate-800 placeholder:text-slate-400 focus:outline-none"
            />
            <div className="flex items-center justify-between px-2 pb-1.5">
              <span
                className={`text-xs ${isOverLimit ? "font-semibold text-red-600" : "text-slate-400"}`}
                aria-live="polite"
              >
                {isOverLimit
                  ? `Quá dài: ${trimmedLength}/${MAX_PROMPT_CHARS} ký tự`
                  : isSending
                    ? "Trợ giảng AI đang trả lời..."
                    : trimmedLength > MAX_PROMPT_CHARS * 0.8
                      ? `${trimmedLength}/${MAX_PROMPT_CHARS} ký tự`
                      : "Nhấn Enter để gửi"}
              </span>
              {isSending ? (
                <Button
                  type="button"
                  size="sm"
                  onClick={stopStreaming}
                  data-testid="chat-stop"
                  title="Dừng câu trả lời đang tạo (phần trả lời dở sẽ không được lưu)"
                  className="h-7 px-3 bg-slate-700 hover:bg-slate-800 text-white rounded-lg gap-1 text-xs shadow-2xs"
                >
                  <span>Dừng</span>
                  <Square className="h-3 w-3" />
                </Button>
              ) : (
                <Button
                  type="submit"
                  size="sm"
                  data-testid="chat-send"
                  disabled={!inputVal.trim() || isOverLimit}
                  className="h-7 px-3 bg-indigo-600 hover:bg-indigo-700 text-white rounded-lg gap-1 text-xs shadow-2xs"
                >
                  <span>Gửi</span>
                  <Send className="h-3 w-3" />
                </Button>
              )}
            </div>
          </div>
        </form>

        {/* AI Disclaimer — Fixed at bottom as strictly requested */}
        <p className="mt-2 text-center text-xs text-slate-400 leading-tight">
          ⚠️ Trợ giảng AI có thể sai — hãy đối chiếu với bài giảng.
        </p>
      </div>
    </div>
  );
}

