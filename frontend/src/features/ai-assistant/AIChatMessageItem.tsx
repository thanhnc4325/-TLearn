"use client";

import React, { useMemo, useState } from "react";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import { ChatMessage } from "@/types/chat";
import { useChatStore } from "@/stores/useChatStore";
import { citedPageFromHref, linkifyCitations } from "@/lib/citations";
import { CitationBadge } from "./CitationBadge";
import { SourceAccordion } from "./SourceAccordion";
import {
  Sparkles,
  User,
  ThumbsUp,
  ThumbsDown,
  Copy,
  Check,
  RotateCw,
} from "lucide-react";

const SUPPLEMENTARY_MARKER = "**Kiến thức bổ sung, không có trong slide:**";

/**
 * `validPages` = the answer's own verified citations. A `#page-N` link becomes a jump
 * button only when N is in it; anything else is shown as plain text, never as navigation.
 */
const buildMarkdownComponents = (validPages: readonly number[]): Components => ({
    p: ({ children }) => <p className="mb-2 last:mb-0">{children}</p>,
    ul: ({ children }) => <ul className="my-1.5 ml-4 list-disc space-y-1">{children}</ul>,
    ol: ({ children }) => <ol className="my-1.5 ml-4 list-decimal space-y-1">{children}</ol>,
    li: ({ children }) => <li className="leading-normal">{children}</li>,
    strong: ({ children }) => <strong className="font-bold text-slate-900">{children}</strong>,
    h3: ({ children }) => <h3 className="font-bold text-slate-900 text-xs mt-2 mb-1">{children}</h3>,
    blockquote: ({ children }) => (
      <blockquote className="border-l-2 border-indigo-400 pl-2 italic text-slate-600 my-1 bg-indigo-50/30 py-0.5 rounded-r">
        {children}
      </blockquote>
    ),
    a: ({ href, children }) => {
      if (href?.startsWith("#page-")) {
        const page = citedPageFromHref(href, validPages);
        return page === null ? <>{children}</> : <CitationBadge pageNumber={page} />;
      }
      return (
        <a href={href} target="_blank" rel="noopener noreferrer" className="text-indigo-600 underline">
          {children}
        </a>
      );
    },
});

interface AIChatMessageItemProps {
  message: ChatMessage;
  onSelectSuggestion?: (question: string) => void;
  /** Only the latest question can be retried (its answer must follow it in order). */
  canRetry?: boolean;
}

export function AIChatMessageItem({
  message,
  onSelectSuggestion,
  canRetry = false,
}: AIChatMessageItemProps) {
  const { rateMessage, retryMessage, isSending } = useChatStore();
  const [copied, setCopied] = useState(false);

  const isUser = message.role === "user";

  const handleCopy = () => {
    navigator.clipboard.writeText(message.content);
    setCopied(true);
    setTimeout(() => setCopied(false), 1500);
  };

  // The backend prepends SUPPLEMENTARY_MARKER to general knowledge that is NOT in
  // the slides (and strips citations from it), so the two parts render apart.
  const markerAt = message.content.indexOf(SUPPLEMENTARY_MARKER);
  const slideText = markerAt >= 0 ? message.content.slice(0, markerAt).trim() : message.content;
  const supplementaryText =
    markerAt >= 0 ? message.content.slice(markerAt + SUPPLEMENTARY_MARKER.length).trim() : null;
  // `sources` is every chunk RETRIEVED (always up to 5), not what the answer used --
  // only a citation the backend verified ([trang N] on a retrieved page) counts.
  const citedPages = useMemo(() => message.citedPages ?? [], [message.citedPages]);
  const markdownComponents = useMemo(() => buildMarkdownComponents(citedPages), [citedPages]);

  // Only markers for this answer's verified pages become links ([trang 7] -> [trang 7](#page-7));
  // every other marker is dropped, also from answers saved before the backend fix. The
  // supplementary part never carries citations.
  const processedContent = linkifyCitations(slideText, citedPages);
  const processedSupplementary = supplementaryText ? linkifyCitations(supplementaryText, []) : null;

  return (
    <div className={`flex flex-col gap-1.5 ${isUser ? "items-end" : "items-start"}`}>
      {/* Sender Header */}
      <div className="flex items-center gap-1.5 text-xs text-slate-400 px-1">
        {isUser ? (
          <>
            <span className="font-semibold text-slate-600">Bạn</span>
            <User className="h-3 w-3" />
          </>
        ) : (
          <>
            <div className="flex h-4 w-4 items-center justify-center rounded-full bg-indigo-600 text-white">
              <Sparkles className="h-2.5 w-2.5" />
            </div>
            <span className="font-bold text-indigo-700">Trợ giảng AI</span>
          </>
        )}
      </div>

      {/* Bubble Box */}
      <div
        className={`relative max-w-[95%] rounded-2xl px-4 py-3 text-xs leading-relaxed transition-all shadow-2xs ${
          isUser
            ? "bg-indigo-600 text-white rounded-br-xs"
            : message.isError
              ? "bg-red-50 text-red-700 border border-red-200 rounded-bl-xs"
              : "bg-white text-slate-800 border border-slate-200/90 rounded-bl-xs shadow-xs"
        }`}
      >
        {isUser ? (
          <p className="whitespace-pre-wrap">{message.content}</p>
        ) : message.isError ? (
          <p className="whitespace-pre-wrap">{message.content}</p>
        ) : (
          <div
            className="prose prose-xs max-w-none text-slate-800 space-y-2"
            data-testid={message.isStreaming ? "chat-draft" : "chat-answer"}
          >
            {message.isStreaming && !message.content && (
              <p className="text-xs text-slate-400">Đang chờ Trợ giảng AI bắt đầu trả lời...</p>
            )}
            <ReactMarkdown
              remarkPlugins={[remarkGfm]}
              components={markdownComponents}
            >
              {processedContent}
            </ReactMarkdown>

            {processedSupplementary && (
              <div className="rounded-lg border border-amber-200 bg-amber-50/70 px-3 py-2">
                <p className="mb-1 text-xs font-bold text-amber-800">
                  Kiến thức bổ sung, không có trong slide
                </p>
                <ReactMarkdown remarkPlugins={[remarkGfm]} components={markdownComponents}>
                  {processedSupplementary}
                </ReactMarkdown>
              </div>
            )}

            {/* Streaming cursor: the text above is the model's live DRAFT; citations and the final wording appear
                when the saved answer replaces it. */}
            {message.isStreaming && (
              <>
                <span className="inline-block h-3.5 w-1.5 animate-pulse bg-indigo-600 ml-0.5 align-middle" />
                {message.content && (
                  <p className="mt-1 text-xs italic text-slate-400">
                    Đang viết... (trích dẫn slide sẽ hiện khi câu trả lời hoàn tất)
                  </p>
                )}
              </>
            )}

            {/* Collapsible Source Accordion */}
            {message.sources && message.sources.length > 0 && !message.isStreaming && (
              <SourceAccordion sources={message.sources} />
            )}
          </div>
        )}
      </div>

      {/* The user's own question: sending / failed (with a safe retry) */}
      {isUser && message.status === "pending" && (
        <p role="status" className="px-1 text-xs text-slate-400">
          Đang gửi và chờ Trợ giảng AI trả lời...
        </p>
      )}
      {isUser && message.status === "failed" && (
        <div role="alert" className="flex max-w-[95%] flex-col items-end gap-1 px-1">
          <p className="text-xs text-red-600">
            {canRetry
              ? `${message.errorText ?? "Câu hỏi chưa được trả lời."} Câu hỏi của bạn đã được lưu.`
              : "Câu hỏi này chưa được trả lời."}
          </p>
          {canRetry && (
          <button
            type="button"
            disabled={isSending}
            onClick={() => retryMessage(message.id)}
            className="inline-flex items-center gap-1 rounded-md border border-red-200 bg-white px-2 py-1 text-xs font-semibold text-red-700 shadow-2xs hover:bg-red-50 disabled:cursor-not-allowed disabled:opacity-50"
          >
            <RotateCw className={`h-3 w-3 ${isSending ? "animate-spin" : ""}`} />
            {isSending ? "Đang thử lại..." : "Thử lại"}
          </button>
          )}
        </div>
      )}

      {/* Assistant Feedback & Actions (Like, Dislike, Copy) */}
      {!isUser && !message.isStreaming && !message.isError && (
        <div className="flex items-center gap-1 px-1 text-xs text-slate-400">
          <button
            type="button"
            onClick={() => rateMessage(message.id, "like")}
            title="Câu trả lời hữu ích"
            className={`p-1 rounded hover:bg-slate-100 transition-colors cursor-pointer ${
              message.rating === "like" ? "text-indigo-600 font-bold bg-indigo-50" : "text-slate-400"
            }`}
          >
            <ThumbsUp className="h-3 w-3" />
          </button>

          <button
            type="button"
            onClick={() => rateMessage(message.id, "dislike")}
            title="Câu trả lời chưa chuẩn"
            className={`p-1 rounded hover:bg-slate-100 transition-colors cursor-pointer ${
              message.rating === "dislike" ? "text-red-600 font-bold bg-red-50" : "text-slate-400"
            }`}
          >
            <ThumbsDown className="h-3 w-3" />
          </button>

          <button
            type="button"
            onClick={handleCopy}
            title="Sao chép câu trả lời"
            className="p-1 rounded hover:bg-slate-100 text-slate-400 transition-colors cursor-pointer"
          >
            {copied ? <Check className="h-3 w-3 text-emerald-600" /> : <Copy className="h-3 w-3" />}
          </button>

          <span className="text-xs text-slate-400 ml-2">
            {citedPages.length > 0
              ? `Trích dẫn slide: trang ${citedPages.join(", ")}`
              : "Không có trích dẫn slide cụ thể"}
          </span>
        </div>
      )}

      {/* Suggested Follow-up Questions */}
      {!isUser && message.suggestedQuestions && message.suggestedQuestions.length > 0 && !message.isStreaming && (
        <div className="mt-1 space-y-1 w-full pl-2">
          <p className="text-xs font-semibold text-slate-400 uppercase tracking-wider">
            Gợi ý câu hỏi tiếp theo:
          </p>
          <div className="flex flex-wrap gap-1.5">
            {message.suggestedQuestions.map((q, idx) => (
              <button
                key={idx}
                type="button"
                onClick={() => onSelectSuggestion && onSelectSuggestion(q)}
                className="rounded-full border border-indigo-200 bg-indigo-50/70 px-2.5 py-1 text-xs font-medium text-indigo-800 hover:bg-indigo-100 transition-colors cursor-pointer text-left"
              >
                + {q}
              </button>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

