"use client";

import React, { useState } from "react";
import { SourceChunk } from "@/types/chat";
import { useLessonStore } from "@/stores/useLessonStore";
import { BookMarked, ChevronDown, ChevronUp, ExternalLink } from "lucide-react";

interface SourceAccordionProps {
  sources: SourceChunk[];
}

export function SourceAccordion({ sources }: SourceAccordionProps) {
  const [isOpen, setIsOpen] = useState(false);
  const jumpToPage = useLessonStore((state) => state.jumpToPage);

  if (!sources || sources.length === 0) return null;

  return (
    <div className="mt-3 rounded-lg border border-slate-200 bg-slate-50 text-xs">
      <button
        type="button"
        onClick={() => setIsOpen(!isOpen)}
        className="flex w-full items-center justify-between px-3 py-2 text-left font-medium text-slate-700 hover:bg-slate-100/80 cursor-pointer rounded-lg transition-colors"
      >
        <div className="flex items-center gap-1.5 text-indigo-700">
          <BookMarked className="h-3.5 w-3.5" />
          <span className="font-semibold">Nguồn trích dẫn ({sources.length})</span>
        </div>
        <div className="text-slate-400">
          {isOpen ? <ChevronUp className="h-3.5 w-3.5" /> : <ChevronDown className="h-3.5 w-3.5" />}
        </div>
      </button>

      {isOpen && (
        <div className="border-t border-slate-200 p-2.5 space-y-2 bg-white rounded-b-lg">
          {sources.map((src) => (
            <div
              key={src.id}
              className="rounded-md border border-slate-100 bg-slate-50/70 p-2 text-xs text-slate-600"
            >
              <div className="flex items-center justify-between font-semibold text-slate-800 mb-1">
                <span className="truncate">{src.slideTitle}</span>
                <button
                  type="button"
                  onClick={() => jumpToPage(src.pageNumber)}
                  className="flex items-center gap-0.5 text-indigo-600 hover:underline cursor-pointer ml-2 shrink-0 font-medium"
                >
                  <span>Xem trang {src.pageNumber}</span>
                  <ExternalLink className="h-3 w-3" />
                </button>
              </div>
              <p className="italic text-slate-600 border-l-2 border-indigo-400 pl-2 leading-relaxed">
                &quot;{src.chunkText}&quot;
              </p>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

