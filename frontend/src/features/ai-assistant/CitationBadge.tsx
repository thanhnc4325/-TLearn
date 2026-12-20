"use client";

import React from "react";
import { FileText, ArrowUpRight } from "lucide-react";
import { useLessonStore } from "@/stores/useLessonStore";

interface CitationBadgeProps {
  pageNumber: number;
}

export function CitationBadge({ pageNumber }: CitationBadgeProps) {
  const jumpToPage = useLessonStore((state) => state.jumpToPage);
  const currentPage = useLessonStore((state) => state.currentPage);
  const isCurrent = currentPage === pageNumber;

  const handleClick = (e: React.MouseEvent) => {
    e.preventDefault();
    e.stopPropagation();
    jumpToPage(pageNumber);
  };

  return (
    <button
      onClick={handleClick}
      type="button"
      title={`Nhảy tới Slide ${pageNumber}`}
      className={`inline-flex items-center gap-1 mx-1 px-2 py-0.5 rounded-md text-xs font-semibold transition-all cursor-pointer select-none align-baseline ${
        isCurrent
          ? "bg-indigo-600 text-white shadow-xs scale-105"
          : "bg-indigo-100/90 text-indigo-700 hover:bg-indigo-200 border border-indigo-200/80"
      }`}
    >
      <FileText className="h-3 w-3" />
      <span>trang {pageNumber}</span>
      <ArrowUpRight className="h-3 w-3 opacity-70" />
    </button>
  );
}

