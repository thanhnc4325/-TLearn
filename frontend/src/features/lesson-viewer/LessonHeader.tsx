"use client";

import React, { useState } from "react";
import Link from "next/link";
import {
  ArrowLeft,
  Sparkles,
  HelpCircle,
  PanelLeftClose,
  PanelLeft,
  PanelRightClose,
  PanelRight,
  CheckCircle2,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { useLessonStore } from "@/stores/useLessonStore";
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription, DialogFooter } from "@/components/ui/dialog";
import { supportService } from "@/services/support.service";

interface LessonHeaderProps {
  courseId: string;
  lessonId: string;
  courseTitle: string;
  lessonTitle: string;
}

export function LessonHeader({ courseId, lessonId, courseTitle, lessonTitle }: LessonHeaderProps) {
  const { isOutlineOpen, toggleOutline, isAIPanelOpen, toggleAIPanel } = useLessonStore();

  const [isSupportModalOpen, setIsSupportModalOpen] = useState(false);
  const [supportText, setSupportText] = useState("");
  const [supportSuccess, setSupportSuccess] = useState(false);
  const [isSendingSupport, setIsSendingSupport] = useState(false);
  const [supportError, setSupportError] = useState<string | null>(null);
  const [createdRequestId, setCreatedRequestId] = useState<string | null>(null);

  const handleSendSupport = async () => {
    setIsSendingSupport(true);
    setSupportError(null);
    try {
      const result = await supportService.createSupportRequest({ lessonId, message: supportText });
      setCreatedRequestId(result.id);
      setSupportSuccess(true);
      setTimeout(() => {
        setIsSupportModalOpen(false);
        setSupportSuccess(false);
        setSupportText("");
        setCreatedRequestId(null);
      }, 1800);
    } catch (err) {
      setSupportError(err instanceof Error ? err.message : "Không thể gửi yêu cầu. Vui lòng thử lại.");
    } finally {
      setIsSendingSupport(false);
    }
  };

  return (
    <header className="flex h-14 w-full items-center justify-between border-b border-slate-200 bg-white px-3 sm:px-4 select-none z-30 shadow-2xs">
      {/* Left: Outline Toggle + Back Link + Lesson Title */}
      <div className="flex items-center gap-2 sm:gap-3 truncate">
        {/* Toggle Left Outline */}
        <button
          onClick={() => toggleOutline()}
          title={isOutlineOpen ? "Ẩn danh sách slide" : "Hiện danh sách slide"}
          className="rounded-lg p-1.5 text-slate-600 hover:bg-slate-100 cursor-pointer"
        >
          {isOutlineOpen ? (
            <PanelLeftClose className="h-4 w-4" />
          ) : (
            <PanelLeft className="h-4 w-4 text-indigo-600" />
          )}
        </button>

        <Link
          href={`/courses/${courseId}`}
          className="flex items-center gap-1 text-slate-500 hover:text-slate-900 text-xs font-medium"
        >
          <ArrowLeft className="h-3.5 w-3.5" />
          <span className="hidden md:inline">Khóa học</span>
        </Link>

        <div className="h-4 w-[1px] bg-slate-200 hidden md:block" />

        <div className="truncate">
          <div className="flex items-center gap-2">
            <span className="text-xs uppercase font-bold text-indigo-600 bg-indigo-50 px-1.5 py-0.5 rounded truncate max-w-[180px]">
              {courseTitle}
            </span>
            <h1 className="text-xs sm:text-sm font-bold text-slate-900 truncate">
              {lessonTitle}
            </h1>
          </div>
        </div>
      </div>

      {/* Center/Right: Actions */}
      <div className="flex items-center gap-2 shrink-0">
        {/* Quick button to open AI Assistant */}
        <Button
          onClick={() => toggleAIPanel(true)}
          size="sm"
          className="gap-1.5 bg-gradient-to-r from-indigo-600 to-indigo-500 hover:from-indigo-700 hover:to-indigo-600 text-white text-xs h-8 shadow-xs"
        >
          <Sparkles className="h-3.5 w-3.5" />
          <span className="hidden sm:inline">Đặt câu hỏi với AI</span>
        </Button>

        {/* Support Request ("Gửi yêu cầu" button from VLearn spec) */}
        <Button
          variant="outline"
          size="sm"
          onClick={() => setIsSupportModalOpen(true)}
          className="h-8 gap-1 text-xs text-slate-700 hover:bg-slate-50"
        >
          <HelpCircle className="h-3.5 w-3.5 text-slate-500" />
          <span className="hidden sm:inline">Gửi yêu cầu</span>
        </Button>

        {/* Toggle Right AI Panel */}
        <button
          onClick={() => toggleAIPanel()}
          title={isAIPanelOpen ? "Thu gọn Trợ giảng AI" : "Mở rộng Trợ giảng AI"}
          className="rounded-lg p-1.5 text-slate-600 hover:bg-slate-100 cursor-pointer"
        >
          {isAIPanelOpen ? (
            <PanelRightClose className="h-4 w-4" />
          ) : (
            <PanelRight className="h-4 w-4 text-indigo-600" />
          )}
        </button>
      </div>

      {/* Support Request Modal */}
      <Dialog open={isSupportModalOpen} onOpenChange={setIsSupportModalOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Gửi yêu cầu hỗ trợ / Báo lỗi bài giảng</DialogTitle>
            <DialogDescription>
              Bạn gặp khó khăn kỹ thuật hoặc thắc mắc về nội dung bài giảng? Hãy gửi yêu cầu để bộ phận học vụ hoặc giảng viên phản hồi.
            </DialogDescription>
          </DialogHeader>

          {supportSuccess ? (
            <div className="flex flex-col items-center justify-center py-6 text-center text-emerald-600">
              <CheckCircle2 className="h-10 w-10 mb-2" />
              <p className="font-semibold text-sm">Yêu cầu của bạn đã được gửi thành công!</p>
              {createdRequestId && (
                <p className="text-xs text-slate-500 mt-1 font-mono">Mã phiếu: {createdRequestId}</p>
              )}
            </div>
          ) : (
            <div className="space-y-3 py-2">
              <textarea
                value={supportText}
                onChange={(e) => setSupportText(e.target.value)}
                placeholder="Nhập nội dung cần trợ giúp hoặc lỗi bạn đang gặp phải..."
                className="w-full rounded-md border border-slate-200 p-3 text-xs focus:border-indigo-500 focus:outline-none min-h-[100px]"
              />
              {supportError && <p className="text-xs text-red-600">{supportError}</p>}
            </div>
          )}

          {!supportSuccess && (
            <DialogFooter>
              <Button variant="outline" size="sm" onClick={() => setIsSupportModalOpen(false)}>
                Hủy
              </Button>
              <Button size="sm" onClick={handleSendSupport} disabled={!supportText.trim() || isSendingSupport}>
                {isSendingSupport ? "Đang gửi..." : "Gửi yêu cầu"}
              </Button>
            </DialogFooter>
          )}
        </DialogContent>
      </Dialog>
    </header>
  );
}

