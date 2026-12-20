"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { ArrowRight, BookOpen, History, Mic2 } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Footer } from "@/components/layout/Footer";
import { CATEGORY_DESCRIPTIONS } from "@/features/speaking/categoryDescriptions";
import { speakingContentService } from "@/services/speaking-content.service";
import type { SpeakingCategory } from "@/types/speaking";

export default function SpeakingPracticeCategoriesPage() {
  const [categories, setCategories] = useState<SpeakingCategory[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    // (isLoading is already true and error already null at mount: this effect runs once, so the initial state IS the loading state)
    let cancelled = false;
    speakingContentService
      .getCategories()
      .then((result) => {
        if (!cancelled) setCategories(result);
      })
      .catch((err) => {
        if (!cancelled)
          setError(err instanceof Error ? err.message : "Không thể tải danh mục luyện nói.");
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
        <div className="mx-auto max-w-5xl px-4 sm:px-6 lg:px-8">
          <div className="mb-8 flex flex-col sm:flex-row sm:items-start sm:justify-between gap-5">
            <div className="space-y-2">
              <span className="inline-flex items-center gap-1.5 text-xs font-bold uppercase tracking-wider text-indigo-600">
                <span className="h-1.5 w-1.5 rounded-full bg-indigo-500" />
                Luyện nói theo chủ đề
              </span>
              <h1 className="text-3xl sm:text-4xl font-extrabold tracking-tight text-slate-900 leading-tight">
                Speaking Practice
              </h1>
              <p className="text-sm text-slate-500 max-w-lg leading-relaxed">
                Chọn danh mục để bắt đầu học từ vựng, câu mẫu và luyện nói theo chủ đề.
              </p>
            </div>
            <div className="flex items-center gap-2 shrink-0">
              <Link
                href="/speaking"
                className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs font-semibold text-slate-700 hover:bg-slate-50"
              >
                <Mic2 className="h-3.5 w-3.5" />
                Luyện nói tự do
              </Link>
              <Link
                href="/speaking/history"
                className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs font-semibold text-slate-700 hover:bg-slate-50"
              >
                <History className="h-3.5 w-3.5" />
                Lịch sử luyện tập
              </Link>
            </div>
          </div>

          {isLoading && (
            <div className="py-16 text-center text-sm text-slate-500">
              Đang tải danh mục luyện nói...
            </div>
          )}

          {!isLoading && error && (
            <div className="py-16 text-center text-sm text-red-600">{error}</div>
          )}

          {!isLoading && !error && categories.length === 0 && (
            <div className="py-16 text-center text-sm text-slate-500">
              Chưa có danh mục luyện nói nào.
            </div>
          )}

          {!isLoading && !error && categories.length > 0 && (
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-6">
              {categories.map((category) => (
                <Link
                  key={category.id}
                  href={`/speaking/practice/${category.id}`}
                  className="group flex flex-col rounded-2xl border border-slate-200 bg-white p-6 shadow-xs hover:shadow-md hover:border-indigo-300 transition-all duration-200"
                >
                  <div className="flex items-center justify-between">
                    <div className="flex h-11 w-11 items-center justify-center rounded-xl bg-indigo-800 text-white">
                      <BookOpen className="h-5 w-5" />
                    </div>
                    <Badge variant="secondary">{category.topicCount} chủ đề</Badge>
                  </div>
                  <h3 className="mt-4 font-bold text-slate-900 text-xl">{category.name}</h3>
                  <p className="mt-1.5 text-sm text-slate-500 leading-relaxed">
                    {category.description ?? CATEGORY_DESCRIPTIONS[category.code] ?? ""}
                  </p>
                  <span className="mt-4 inline-flex items-center gap-1 text-xs font-semibold text-indigo-600 group-hover:gap-2 transition-all">
                    Bắt đầu <ArrowRight className="h-3.5 w-3.5" />
                  </span>
                </Link>
              ))}
            </div>
          )}
        </div>
      </div>
      <Footer />
    </div>
  );
}
