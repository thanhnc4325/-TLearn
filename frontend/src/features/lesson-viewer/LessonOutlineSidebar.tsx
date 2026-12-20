"use client";

import React from "react";
import { Lesson } from "@/types/lesson";
import { useLessonStore } from "@/stores/useLessonStore";
import {
  CheckCircle2,
  PlayCircle,
  ChevronRight,
  BookOpen,
  X,
  FileText,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";

interface LessonOutlineSidebarProps {
  lesson: Lesson;
  onCloseMobile?: () => void;
}

export function LessonOutlineSidebar({
  lesson,
  onCloseMobile,
}: LessonOutlineSidebarProps) {
  const { currentPage, jumpToPage } = useLessonStore();

  return (
    <aside className="flex h-full w-full flex-col border-r border-slate-200 bg-white select-none">
      {/* Sidebar Header */}
      <div className="flex items-center justify-between border-b border-slate-200 px-4 py-3.5 bg-slate-50/50">
        <div className="flex items-center gap-2">
          <BookOpen className="h-4 w-4 text-indigo-600" />
          <h3 className="text-xs font-bold uppercase tracking-wider text-slate-800">
            Nội dung bài học
          </h3>
        </div>
        {onCloseMobile && (
          <button
            onClick={onCloseMobile}
            aria-label="Đóng danh sách slide"
            className="rounded p-1 text-slate-400 hover:bg-slate-200 xl:hidden"
          >
            <X className="h-4 w-4" />
          </button>
        )}
      </div>

      {/* Overview Progress bar */}
      <div className="border-b border-slate-100 px-4 py-2.5 bg-indigo-50/30">
        <div className="flex items-center justify-between text-xs font-medium text-slate-600 mb-1">
          <span>Tiến độ slide</span>
          <span className="font-bold text-indigo-600">
            {currentPage} / {lesson.totalSlides}
          </span>
        </div>
        <div className="h-1.5 w-full overflow-hidden rounded-full bg-slate-200">
          <div
            className="h-full bg-indigo-600 transition-all duration-300"
            style={{ width: `${Math.round((currentPage / lesson.totalSlides) * 100)}%` }}
          />
        </div>
      </div>

      {/* Sections and Slides list */}
      <div className="flex-1 overflow-y-auto p-3 space-y-4">
        {lesson.sections.map((section, secIdx) => {
          const sectionSlides = lesson.slides.filter(
            (s) => s.pageNumber >= section.startPage && s.pageNumber <= section.endPage
          );

          const isCurrentSection =
            currentPage >= section.startPage && currentPage <= section.endPage;

          return (
            <div key={section.id} className="space-y-1.5">
              {/* Section Title */}
              <div className="flex items-center justify-between px-2 py-1 text-xs font-bold text-slate-700">
                <span className="truncate">{section.title}</span>
                <span className="text-xs text-slate-400 font-normal">
                  {section.startPage}-{section.endPage}
                </span>
              </div>

              {/* Slide items list */}
              <div className="space-y-1">
                {sectionSlides.map((slide) => {
                  const isActive = currentPage === slide.pageNumber;
                  const isPassed = currentPage > slide.pageNumber;

                  return (
                    <button
                      key={slide.id}
                      onClick={() => {
                        jumpToPage(slide.pageNumber);
                        if (onCloseMobile) onCloseMobile();
                      }}
                      className={`group flex w-full items-start gap-2.5 rounded-lg px-2.5 py-2 text-left text-xs transition-all cursor-pointer ${
                        isActive
                          ? "bg-indigo-50 text-indigo-900 font-semibold ring-1 ring-indigo-500/30"
                          : "text-slate-600 hover:bg-slate-50 hover:text-slate-900"
                      }`}
                    >
                      <div className="mt-0.5 shrink-0">
                        {isActive ? (
                          <div className="flex h-4 w-4 items-center justify-center rounded-full bg-indigo-600 text-white">
                            <PlayCircle className="h-3 w-3" />
                          </div>
                        ) : isPassed ? (
                          <CheckCircle2 className="h-4 w-4 text-emerald-500" />
                        ) : (
                          <div className="flex h-4 w-4 items-center justify-center rounded-full border border-slate-300 text-xs text-slate-400 font-medium">
                            {slide.pageNumber}
                          </div>
                        )}
                      </div>

                      <div className="flex-1 min-w-0">
                        <div className="flex items-center justify-between gap-1">
                          <p className="truncate text-xs">{slide.title}</p>
                          {isActive && (
                            <span className="shrink-0 rounded bg-indigo-600 px-1.5 py-0.2 text-xs text-white font-bold tracking-tight">
                              Đang học
                            </span>
                          )}
                        </div>
                        <p className="truncate text-xs text-slate-400 mt-0.5">
                          Slide {slide.pageNumber}
                        </p>
                      </div>
                    </button>
                  );
                })}
              </div>
            </div>
          );
        })}
      </div>
    </aside>
  );
}

