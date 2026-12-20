"use client";

import React, { useState } from "react";
import {
  ChevronLeft,
  ChevronRight,
  ZoomIn,
  ZoomOut,
  Maximize,
  RotateCcw,
  Layers,
  Scroll,
} from "lucide-react";
import { useLessonStore } from "@/stores/useLessonStore";

export function SlideNavigationBar() {
  const {
    currentPage,
    totalPages,
    zoom,
    setZoom,
    viewMode,
    setViewMode,
    nextPage,
    prevPage,
    jumpToPage,
  } = useLessonStore();

  // Draft text while the user is typing; null = show the current page.
  const [draft, setDraft] = useState<string | null>(null);
  const [draftPage, setDraftPage] = useState(currentPage);
  // A page change (arrows, keyboard) discards a stale draft -- adjusting state
  // during render is the React-recommended alternative to an effect.
  if (draftPage !== currentPage) {
    setDraftPage(currentPage);
    setDraft(null);
  }
  const inputVal = draft ?? String(currentPage);

  const handlePageSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    const parsed = parseInt(inputVal, 10);
    if (!isNaN(parsed) && parsed >= 1 && parsed <= totalPages) {
      jumpToPage(parsed);
    }
    setDraft(null);
  };

  return (
    <div className="flex flex-wrap items-center justify-between gap-3 border-t border-slate-200 bg-white px-4 py-2 text-xs text-slate-700 select-none shadow-xs">
      {/* Left: Page Navigation Controls */}
      <div className="flex items-center gap-2">
        <button
          onClick={prevPage}
          disabled={currentPage <= 1}
          className="flex h-9 w-9 lg:h-7 lg:w-7 items-center justify-center rounded-md border border-slate-200 bg-white text-slate-600 hover:bg-slate-50 disabled:opacity-40 cursor-pointer disabled:cursor-not-allowed"
          title="Trang trước"
          aria-label="Trang trước"
        >
          <ChevronLeft className="h-4 w-4" />
        </button>

        <form onSubmit={handlePageSubmit} className="flex items-center gap-1.5 font-medium">
          <input
            type="text"
            value={inputVal}
            onChange={(e) => setDraft(e.target.value)}
            onBlur={handlePageSubmit}
            aria-label="Số trang slide"
            inputMode="numeric"
            className="h-9 w-11 lg:h-7 rounded border border-slate-200 text-center font-bold text-slate-800 focus:border-indigo-500 focus:outline-none"
          />
          <span className="text-slate-400">/</span>
          <span className="text-slate-600 font-semibold">{totalPages}</span>
        </form>

        <button
          onClick={nextPage}
          disabled={currentPage >= totalPages}
          className="flex h-9 w-9 lg:h-7 lg:w-7 items-center justify-center rounded-md border border-slate-200 bg-white text-slate-600 hover:bg-slate-50 disabled:opacity-40 cursor-pointer disabled:cursor-not-allowed"
          title="Trang tiếp"
          aria-label="Trang tiếp"
        >
          <ChevronRight className="h-4 w-4" />
        </button>
      </div>

      {/* Center: Zoom Controls */}
      <div className="flex items-center gap-1 border-x border-slate-200 px-3">
        <button
          onClick={() => setZoom((z) => Math.max(50, z - 10))}
          disabled={zoom <= 50}
          title="Thu nhỏ"
          aria-label="Thu nhỏ"
          className="rounded p-2 lg:p-1 text-slate-500 hover:bg-slate-100 disabled:opacity-40 cursor-pointer"
        >
          <ZoomOut className="h-3.5 w-3.5" />
        </button>

        <span className="w-12 text-center font-semibold text-slate-700">
          {zoom}%
        </span>

        <button
          onClick={() => setZoom((z) => Math.min(200, z + 10))}
          disabled={zoom >= 200}
          title="Phóng to"
          aria-label="Phóng to"
          className="rounded p-2 lg:p-1 text-slate-500 hover:bg-slate-100 disabled:opacity-40 cursor-pointer"
        >
          <ZoomIn className="h-3.5 w-3.5" />
        </button>

        <button
          onClick={() => setZoom(100)}
          title="Đặt lại 100%"
          className="ml-1 text-xs text-slate-400 hover:text-indigo-600 underline"
        >
          Reset
        </button>
      </div>

      {/* Right: View Mode switcher */}
      <div className="flex items-center rounded-lg bg-slate-100 p-0.5">
        <button
          onClick={() => setViewMode("single")}
          className={`flex items-center gap-1 rounded px-2 py-1 font-medium transition-all ${
            viewMode === "single"
              ? "bg-white text-indigo-700 shadow-2xs"
              : "text-slate-500 hover:text-slate-800"
          }`}
          title="Xem từng trang slide"
        >
          <Layers className="h-3 w-3" />
          <span className="hidden sm:inline">Từng trang</span>
        </button>
        <button
          onClick={() => setViewMode("continuous")}
          className={`flex items-center gap-1 rounded px-2 py-1 font-medium transition-all ${
            viewMode === "continuous"
              ? "bg-white text-indigo-700 shadow-2xs"
              : "text-slate-500 hover:text-slate-800"
          }`}
          title="Cuộn đọc liên tục"
        >
          <Scroll className="h-3 w-3" />
          <span className="hidden sm:inline">Cuộn đọc</span>
        </button>
      </div>
    </div>
  );
}

