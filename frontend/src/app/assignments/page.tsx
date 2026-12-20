"use client";

import React, { useEffect, useState } from "react";
import Link from "next/link";
import { assignmentsService } from "@/services/assignments.service";
import { Assignment } from "@/types/assignment";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import {
  PenTool,
  Mic,
  HelpCircle,
  Clock,
  ArrowRight,
  Sparkles,
} from "lucide-react";
import { Footer } from "@/components/layout/Footer";

export default function AssignmentsListPage() {
  const [assignments, setAssignments] = useState<Assignment[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    assignmentsService
      .getAssignments()
      .then((data) => {
        if (!cancelled) setAssignments(data);
      })
      .catch((err) => {
        if (!cancelled) setError(err instanceof Error ? err.message : "Không thể tải danh sách bài tập.");
      })
      .finally(() => {
        if (!cancelled) setIsLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  return (
    <div className="flex flex-col min-h-screen">
      <div className="flex-1 bg-slate-50 py-10">
        <div className="mx-auto max-w-7xl px-4 sm:px-6 lg:px-8 space-y-8">
          <div className="border-b border-slate-200 pb-5">
            <div className="inline-flex items-center gap-1.5 rounded-full bg-indigo-50 px-3 py-0.5 text-xs font-semibold text-indigo-700 mb-2">
              <Sparkles className="h-3.5 w-3.5" />
              <span>Chấm điểm tự động bởi AI (Writing, Speaking & Quiz)</span>
            </div>
            <h1 className="text-3xl sm:text-4xl font-bold tracking-tight text-slate-900">
              Danh Sách Bài Tập & Kiểm Tra
            </h1>
            <p className="text-xs sm:text-sm text-slate-500 mt-1">
              Thực hành các kỹ năng Tiếng Anh theo bài giảng và nhận đánh giá, nhận xét chi tiết ngay sau khi nộp
            </p>
          </div>

          {isLoading && (
            <div className="py-16 text-center text-sm text-slate-500">Đang tải danh sách bài tập...</div>
          )}

          {!isLoading && error && (
            <div className="py-16 text-center text-sm text-red-600">{error}</div>
          )}

          {!isLoading && !error && assignments.length === 0 && (
            <div className="rounded-xl border border-dashed border-slate-300 bg-white p-10 text-center">
              <p className="text-sm text-slate-500">
                Chưa có bài tập nào được giao. Giảng viên sẽ thêm bài tập theo từng bài học.
              </p>
            </div>
          )}

          {!isLoading && !error && assignments.length > 0 && (
          <div className="grid grid-cols-1 md:grid-cols-3 gap-6">
            {assignments.map((assignment) => {
              const isWriting = assignment.type === "writing";
              const isSpeaking = assignment.type === "speaking";

              const Icon = isWriting ? PenTool : isSpeaking ? Mic : HelpCircle;

              return (
                <div
                  key={assignment.id}
                  className="flex flex-col justify-between rounded-xl border border-slate-200 bg-white p-6 shadow-xs hover:shadow-md transition-all duration-200"
                >
                  <div className="space-y-3">
                    <div className="flex items-center justify-between">
                      <div className="flex items-center gap-2">
                        <div
                          className={`flex h-8 w-8 items-center justify-center rounded-lg ${
                            isWriting
                              ? "bg-indigo-100 text-indigo-700"
                              : isSpeaking
                              ? "bg-rose-100 text-rose-700"
                              : "bg-emerald-100 text-emerald-700"
                          }`}
                        >
                          <Icon className="h-4 w-4" />
                        </div>
                        <Badge
                          variant={isWriting ? "default" : isSpeaking ? "destructive" : "success"}
                          className="capitalize text-xs"
                        >
                          {isWriting ? "Bài Viết (Writing)" : isSpeaking ? "Bài Nói (Speaking)" : "Trắc Nghiệm (Quiz)"}
                        </Badge>
                      </div>
                      <span className="text-xs font-bold text-slate-700">
                        {assignment.maxScore} điểm
                      </span>
                    </div>

                    <h3 className="font-bold text-slate-900 text-base leading-snug">
                      {assignment.title}
                    </h3>

                    <p className="text-xs text-slate-500 line-clamp-3 leading-relaxed">
                      {assignment.instructions}
                    </p>

                    <div className="pt-1 flex items-center gap-2 text-xs text-slate-400">
                      <Clock className="h-3.5 w-3.5" />
                      <span>{assignment.dueNotice}</span>
                    </div>
                  </div>

                  <div className="pt-6 mt-auto border-t border-slate-100 flex items-center justify-between">
                    <Link href={`/assignments/${assignment.id}`} className="w-full">
                      <Button size="sm" className="w-full text-xs bg-indigo-600 hover:bg-indigo-700 text-white gap-1.5 shadow-xs">
                        <span>Làm bài tập</span>
                        <ArrowRight className="h-3.5 w-3.5" />
                      </Button>
                    </Link>
                  </div>
                </div>
              );
            })}
          </div>
          )}
        </div>
      </div>
      <Footer />
    </div>
  );
}

