"use client";

import React from "react";
import {
  MousePointer,
  Pen,
  Highlighter,
  Eraser,
  Type,
  RotateCcw,
  Trash2,
  Maximize2,
  Minimize2,
  StickyNote,
} from "lucide-react";
import { useLessonStore, AnnotationTool } from "@/stores/useLessonStore";
import { Button } from "@/components/ui/button";

interface AnnotationToolbarProps {
  onToggleFullscreen?: () => void;
  isFullscreen?: boolean;
}

export function AnnotationToolbar({
  onToggleFullscreen,
  isFullscreen,
}: AnnotationToolbarProps) {
  const {
    activeTool,
    setActiveTool,
    brushColor,
    setBrushColor,
    currentPage,
    undoAnnotation,
    clearAnnotations,
    showTeacherNotes,
    toggleTeacherNotes,
    annotationSync,
    annotationError,
    dismissAnnotationError,
  } = useLessonStore();

  const syncLabel =
    annotationSync === "ready"
      ? { text: "Chú thích được lưu tự động", cls: "text-emerald-600" }
      : annotationSync === "loading"
        ? { text: "Đang tải chú thích...", cls: "text-slate-400" }
        : annotationSync === "error"
          ? { text: "Chú thích không được lưu", cls: "text-red-600" }
          : { text: "Chỉ hiển thị tạm, không lưu", cls: "text-amber-600" };

  const tools: { id: AnnotationTool; label: string; icon: React.ElementType }[] = [
    { id: "cursor", label: "Con trỏ", icon: MousePointer },
    { id: "pen", label: "Bút vẽ", icon: Pen },
    { id: "highlighter", label: "Dạ quang", icon: Highlighter },
    { id: "eraser", label: "Tẩy", icon: Eraser },
    { id: "text", label: "Chèn chữ", icon: Type },
  ];

  const colors = [
    { hex: "#ef4444", label: "Đỏ" },
    { hex: "#3b82f6", label: "Xanh dương" },
    { hex: "#eab308", label: "Vàng" },
    { hex: "#10b981", label: "Xanh lá" },
    { hex: "#1e293b", label: "Đen" },
  ];

  return (
    <>
    <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200 bg-white px-3 py-1.5 text-xs text-slate-700 select-none">
      {/* Tool items */}
      <div className="flex items-center gap-1">
        {tools.map((t) => {
          const Icon = t.icon;
          const isActive = activeTool === t.id;
          return (
            <button
              key={t.id}
              data-testid={`annotation-tool-${t.id}`}
              onClick={() => setActiveTool(t.id)}
              title={t.label}
              className={`flex items-center gap-1 rounded-md px-2.5 py-1.5 font-medium transition-all ${
                isActive
                  ? "bg-indigo-600 text-white shadow-xs"
                  : "text-slate-600 hover:bg-slate-100 hover:text-slate-900"
              }`}
            >
              <Icon className="h-3.5 w-3.5" />
              <span className="hidden sm:inline">{t.label}</span>
            </button>
          );
        })}

        {/* Color palette for drawing */}
        {(activeTool === "pen" || activeTool === "highlighter" || activeTool === "text") && (
          <div className="ml-2 flex items-center gap-1 border-l border-slate-200 pl-2">
            {colors.map((c) => (
              <button
                key={c.hex}
                onClick={() => setBrushColor(c.hex)}
                style={{ backgroundColor: c.hex }}
                title={c.label}
                className={`h-4 w-4 rounded-full transition-transform ${
                  brushColor === c.hex
                    ? "scale-125 ring-2 ring-indigo-500 ring-offset-1"
                    : "opacity-80 hover:opacity-100"
                }`}
              />
            ))}
          </div>
        )}
      </div>

      {/* Action buttons: Undo, Clear, Notes Toggle, Fullscreen */}
      <div className="flex items-center gap-1 border-l border-slate-200 pl-2">
        <span
          data-testid="annotation-sync"
          data-sync={annotationSync}
          className={`hidden lg:inline mr-1 ${syncLabel.cls}`}
          title={
            annotationSync === "local"
              ? "Chỉ học viên mới lưu được chú thích cá nhân; nét vẽ ở đây sẽ mất khi tải lại trang."
              : undefined
          }
        >
          {syncLabel.text}
        </span>
        <button
          data-testid="annotation-undo"
          onClick={() => undoAnnotation(currentPage)}
          title="Hoàn tác nét vẽ"
          className="rounded-md p-1.5 text-slate-500 hover:bg-slate-100 hover:text-slate-800"
        >
          <RotateCcw className="h-3.5 w-3.5" />
        </button>
        <button
          data-testid="annotation-clear"
          onClick={() => clearAnnotations(currentPage)}
          title="Xóa hết ghi chú trên trang này"
          className="rounded-md p-1.5 text-slate-500 hover:bg-slate-100 hover:text-red-600"
        >
          <Trash2 className="h-3.5 w-3.5" />
        </button>

        <button
          onClick={toggleTeacherNotes}
          title="Bật/tắt ghi chú giảng viên"
          className={`flex items-center gap-1 rounded-md px-2 py-1 transition-colors ${
            showTeacherNotes
              ? "bg-amber-100 text-amber-900 font-medium"
              : "text-slate-600 hover:bg-slate-100"
          }`}
        >
          <StickyNote className="h-3.5 w-3.5 text-amber-600" />
          <span className="hidden md:inline">Ghi chú giảng viên</span>
        </button>

        {onToggleFullscreen && (
          <button
            onClick={onToggleFullscreen}
            title={isFullscreen ? "Thoát toàn màn hình" : "Toàn màn hình"}
            className="rounded-md p-1.5 text-slate-500 hover:bg-slate-100 hover:text-slate-800"
          >
            {isFullscreen ? (
              <Minimize2 className="h-3.5 w-3.5" />
            ) : (
              <Maximize2 className="h-3.5 w-3.5" />
            )}
          </button>
        )}
      </div>
    </div>
    {annotationError && (
      <div
        role="alert"
        data-testid="annotation-error"
        className="flex items-center justify-between gap-2 border-b border-red-100 bg-red-50 px-3 py-1.5 text-xs text-red-700"
      >
        <span>{annotationError}</span>
        <button type="button" onClick={dismissAnnotationError} className="font-semibold hover:underline">
          Đóng
        </button>
      </div>
    )}
    </>
  );
}

