"use client";

import React, { useState } from "react";
import { NotebookPen, ChevronDown, ChevronUp } from "lucide-react";
import { StudentNote } from "@/types/lesson";
import { lessonsService } from "@/services/lessons.service";
import { Button } from "@/components/ui/button";

interface StudentNoteCardProps {
  lessonId: string;
  studentNotes: Record<number, StudentNote>;
  pageNumber: number;
  onSaved?: (pageNumber: number, note: StudentNote) => void;
}

/** The caller MUST pass `key={pageNumber}` when rendering this in
 * single-page mode (continuous-scroll mode already renders one instance
 * per page naturally) -- `draft` only ever initializes once per mount from
 * `note?.content`, by design (avoids a state-sync `useEffect`); switching
 * slides without remounting would otherwise keep showing the previous
 * slide's draft text. */
export function StudentNoteCard({ lessonId, studentNotes, pageNumber, onSaved }: StudentNoteCardProps) {
  const note = studentNotes[pageNumber];
  const [isExpanded, setIsExpanded] = useState(false);
  const [draft, setDraft] = useState(note?.content || "");
  const [isSaving, setIsSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [savedAt, setSavedAt] = useState<string | null>(null);

  const handleSave = async () => {
    setIsSaving(true);
    setSaveError(null);
    try {
      const saved = await lessonsService.upsertStudentNote(lessonId, pageNumber, draft);
      onSaved?.(pageNumber, saved);
      setSavedAt(new Date().toLocaleTimeString("vi-VN"));
    } catch (err) {
      setSaveError(err instanceof Error ? err.message : "Không thể lưu ghi chú.");
    } finally {
      setIsSaving(false);
    }
  };

  return (
    <div className="mx-auto w-full max-w-4xl px-4 mt-3">
      <div className="overflow-hidden rounded-xl border border-indigo-200 bg-indigo-50/60 shadow-xs transition-all">
        <button
          onClick={() => setIsExpanded(!isExpanded)}
          className="flex w-full items-center justify-between px-4 py-2.5 text-left text-xs font-semibold text-indigo-900 hover:bg-indigo-100/50 cursor-pointer"
        >
          <div className="flex items-center gap-2">
            <div className="flex h-5 w-5 items-center justify-center rounded-md bg-indigo-200/80 text-indigo-800">
              <NotebookPen className="h-3.5 w-3.5" />
            </div>
            <span>Ghi chú của tôi (Slide {pageNumber})</span>
            {note && (
              <span className="rounded bg-indigo-200/60 px-1.5 py-0.2 text-xs text-indigo-900 font-bold">
                Đã có ghi chú
              </span>
            )}
          </div>
          <div className="text-indigo-700">
            {isExpanded ? <ChevronUp className="h-4 w-4" /> : <ChevronDown className="h-4 w-4" />}
          </div>
        </button>

        {isExpanded && (
          <div className="border-t border-indigo-200/60 px-4 py-3 space-y-2">
            <textarea
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              rows={3}
              placeholder="Ghi chú riêng của bạn cho slide này (chỉ bạn nhìn thấy)..."
              className="w-full rounded-md border border-indigo-200 bg-white p-2 text-xs text-slate-800 focus:border-indigo-500 focus:outline-none"
            />
            {saveError && <p className="text-xs text-red-600">{saveError}</p>}
            <div className="flex items-center gap-2">
              <Button
                size="sm"
                onClick={handleSave}
                disabled={isSaving || draft === (note?.content || "")}
                className="h-7 bg-indigo-600 hover:bg-indigo-700 text-white text-xs"
              >
                {isSaving ? "Đang lưu..." : "Lưu ghi chú"}
              </Button>
              {savedAt && !isSaving && (
                <span className="text-xs text-indigo-600">Đã lưu lúc {savedAt}</span>
              )}
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
