"use client";

import React, { useState } from "react";
import { StickyNote, ChevronDown, ChevronUp, UserCheck, Pencil } from "lucide-react";
import { useLessonStore } from "@/stores/useLessonStore";
import { TeacherNote } from "@/types/lesson";
import { lessonsService } from "@/services/lessons.service";
import { Button } from "@/components/ui/button";

interface TeacherNoteCardProps {
  lessonId: string;
  teacherNotes: Record<number, TeacherNote>;
  pageNumber: number;
  canEdit?: boolean;
  onSaved?: (pageNumber: number, note: TeacherNote) => void;
}

export function TeacherNoteCard({
  lessonId,
  teacherNotes,
  pageNumber,
  canEdit = false,
  onSaved,
}: TeacherNoteCardProps) {
  const { showTeacherNotes } = useLessonStore();
  const [isExpanded, setIsExpanded] = useState(true);
  const [isEditing, setIsEditing] = useState(false);
  const [draft, setDraft] = useState("");
  const [isSaving, setIsSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);

  if (!showTeacherNotes) return null;

  const note = teacherNotes[pageNumber];

  const startEditing = () => {
    setDraft(note?.content || "");
    setSaveError(null);
    setIsEditing(true);
    setIsExpanded(true);
  };

  const handleSave = async () => {
    setIsSaving(true);
    setSaveError(null);
    try {
      const saved = await lessonsService.upsertTeacherNote(lessonId, pageNumber, draft);
      onSaved?.(pageNumber, saved);
      setIsEditing(false);
    } catch (err) {
      setSaveError(err instanceof Error ? err.message : "Không thể lưu ghi chú.");
    } finally {
      setIsSaving(false);
    }
  };

  return (
    <div className="mx-auto w-full max-w-4xl px-4 mt-3">
      <div className="overflow-hidden rounded-xl border border-amber-200 bg-amber-50/70 shadow-xs transition-all">
        {/* Header */}
        <button
          onClick={() => setIsExpanded(!isExpanded)}
          className="flex w-full items-center justify-between px-4 py-2.5 text-left text-xs font-semibold text-amber-900 hover:bg-amber-100/50 cursor-pointer"
        >
          <div className="flex items-center gap-2">
            <div className="flex h-5 w-5 items-center justify-center rounded-md bg-amber-200/80 text-amber-800">
              <StickyNote className="h-3.5 w-3.5" />
            </div>
            <span>Ghi chú của giảng viên (Slide {pageNumber})</span>
            {note && (
              <span className="rounded bg-amber-200/60 px-1.5 py-0.2 text-xs text-amber-900 font-bold">
                Có lời khuyên
              </span>
            )}
          </div>
          <div className="flex items-center gap-2 text-amber-700">
            {canEdit && !isEditing && (
              <span
                role="button"
                tabIndex={0}
                onClick={(e) => {
                  e.stopPropagation();
                  startEditing();
                }}
                className="flex items-center gap-1 rounded-md border border-amber-300 bg-white px-1.5 py-0.5 text-xs font-medium text-amber-800 hover:bg-amber-100 cursor-pointer"
              >
                <Pencil className="h-3 w-3" /> Sửa
              </span>
            )}
            {isExpanded ? <ChevronUp className="h-4 w-4" /> : <ChevronDown className="h-4 w-4" />}
          </div>
        </button>

        {/* Note Body */}
        {isExpanded && (
          <div className="border-t border-amber-200/60 px-4 py-3 text-xs leading-relaxed text-amber-950">
            {isEditing ? (
              <div className="space-y-2">
                <textarea
                  value={draft}
                  onChange={(e) => setDraft(e.target.value)}
                  rows={3}
                  placeholder="Nhập ghi chú cho slide này..."
                  className="w-full rounded-md border border-amber-300 bg-white p-2 text-xs text-amber-950 focus:border-amber-500 focus:outline-none"
                />
                {saveError && <p className="text-xs text-red-600">{saveError}</p>}
                <div className="flex items-center gap-2">
                  <Button
                    size="sm"
                    onClick={handleSave}
                    disabled={isSaving}
                    className="h-7 bg-amber-700 hover:bg-amber-800 text-white text-xs"
                  >
                    {isSaving ? "Đang lưu..." : "Lưu ghi chú"}
                  </Button>
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={isSaving}
                    onClick={() => setIsEditing(false)}
                    className="h-7 text-xs"
                  >
                    Hủy
                  </Button>
                </div>
              </div>
            ) : note ? (
              <div className="flex items-start gap-2.5">
                <UserCheck className="h-4 w-4 shrink-0 text-amber-700 mt-0.5" />
                <div>
                  <p>{note.content}</p>
                  <p className="mt-1.5 text-xs text-amber-700/80 font-medium">
                    Cập nhật lúc {new Date(note.updatedAt).toLocaleString("vi-VN")}
                  </p>
                </div>
              </div>
            ) : (
              <p className="text-amber-800/70 italic">
                Chưa có ghi chú đặc biệt cho slide này từ giảng viên. Hãy theo dõi nội dung chính trên slide!
              </p>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
