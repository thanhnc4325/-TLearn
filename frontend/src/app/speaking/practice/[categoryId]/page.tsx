"use client";

import { useCallback, useMemo, useState } from "react";
import { useAsyncLoad } from "@/hooks/useAsyncLoad";
import { useParams } from "next/navigation";
import Link from "next/link";
import {
  ArrowRight,
  BookA,
  ChevronLeft,
  HelpCircle,
  Mic2,
  MessageSquare,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Footer } from "@/components/layout/Footer";
import { CATEGORY_DESCRIPTIONS } from "@/features/speaking/categoryDescriptions";
import { speakingContentService } from "@/services/speaking-content.service";
import type { SpeakingCategory, SpeakingTopicSummary } from "@/types/speaking";

// One entry per tab the topic-detail page ([categoryId]/[topicId]) already
// supports (see that page's own `Tab` union) -- this list only decides
// which of those tabs gets a "path" node here, and only when the selected
// topic actually has content for it (never a fabricated 0-count node).
const PATH_STEPS: {
  tab: "vocabulary" | "sentences" | "questions" | "practice";
  icon: typeof BookA;
  label: string;
  title: string;
  countKey: "vocabularyCount" | "sentenceCount" | "questionCount" | null;
  unit: string;
}[] = [
  {
    tab: "vocabulary",
    icon: BookA,
    label: "NỘI DUNG",
    title: "Từ vựng",
    countKey: "vocabularyCount",
    unit: "từ",
  },
  {
    tab: "sentences",
    icon: MessageSquare,
    label: "NỘI DUNG",
    title: "Câu mẫu",
    countKey: "sentenceCount",
    unit: "câu",
  },
  {
    tab: "questions",
    icon: HelpCircle,
    label: "NỘI DUNG",
    title: "Câu hỏi",
    countKey: "questionCount",
    unit: "câu hỏi",
  },
  {
    tab: "practice",
    icon: Mic2,
    label: "LUYỆN TẬP",
    title: "Luyện nói",
    countKey: null,
    unit: "",
  },
];

export default function SpeakingTopicListPage() {
  const params = useParams<{ categoryId: string }>();
  const categoryId = params.categoryId;

  const [selection, setSelection] = useState<{ categoryId: string; topicId: string } | null>(null);

  const fetchCategory = useCallback(
    () =>
      Promise.all([
        speakingContentService.getCategories(),
        speakingContentService.getTopics(categoryId),
      ]),
    [categoryId]
  );
  const { data: categoryData, error, loading: isLoading } = useAsyncLoad(
    fetchCategory,
    "Không thể tải danh sách chủ đề."
  );
  const categories: SpeakingCategory[] = useMemo(() => categoryData?.[0] ?? [], [categoryData]);
  const topics: SpeakingTopicSummary[] = useMemo(() => categoryData?.[1] ?? [], [categoryData]);
  // The user's pick only counts for the category it was made in; otherwise the
  // first topic is selected by default (same result as the old effect reset).
  const selectedTopicId =
    selection && selection.categoryId === categoryId ? selection.topicId : (topics[0]?.id ?? null);
  const setSelectedTopicId = (topicId: string) => setSelection({ categoryId, topicId });

  const currentCategory = categories.find((c) => c.id === categoryId) ?? null;
  const otherCategories = useMemo(
    () => categories.filter((c) => c.id !== categoryId),
    [categories, categoryId]
  );
  const selectedTopic = topics.find((t) => t.id === selectedTopicId) ?? null;

  return (
    <div className="flex flex-col min-h-screen">
      <div className="flex-1 bg-slate-50 py-10">
        <div className="mx-auto max-w-6xl px-4 sm:px-6 lg:px-8">
          <Link
            href="/speaking/practice"
            className="inline-flex items-center gap-1 text-xs font-semibold text-slate-500 hover:text-slate-700 mb-5"
          >
            <ChevronLeft className="h-3.5 w-3.5" />
            Speaking Practice
          </Link>

          {/* Page header -- small label, big title, description, and a
              category switcher (only shown when there's more than one
              category, per the task's own conditional). */}
          <div className="mb-7 flex flex-col sm:flex-row sm:items-end sm:justify-between gap-5">
            <div className="space-y-1.5">
              <span className="inline-flex items-center gap-1.5 text-xs font-bold uppercase tracking-wider text-indigo-600">
                <span className="h-1.5 w-1.5 rounded-full bg-indigo-500" />
                Lộ trình luyện nói
              </span>
              <h1 className="text-3xl sm:text-4xl font-extrabold tracking-tight text-slate-900 leading-tight">
                {currentCategory?.name ?? "Đang tải…"}
              </h1>
              {currentCategory && (
                <p className="text-sm text-slate-500 max-w-lg leading-relaxed">
                  {currentCategory.description ??
                    CATEGORY_DESCRIPTIONS[currentCategory.code] ??
                    ""}
                </p>
              )}
            </div>

            {otherCategories.length > 0 && (
              <div className="inline-flex items-center gap-1 rounded-xl border border-slate-200 bg-white p-1 shrink-0">
                {currentCategory && (
                  <span className="rounded-lg bg-indigo-800 px-3.5 py-2 text-xs font-bold text-white">
                    {currentCategory.name}
                  </span>
                )}
                {otherCategories.map((c) => (
                  <Link
                    key={c.id}
                    href={`/speaking/practice/${c.id}`}
                    className="rounded-lg px-3.5 py-2 text-xs font-semibold text-slate-600 hover:bg-slate-50"
                  >
                    {c.name}
                  </Link>
                ))}
              </div>
            )}
          </div>

          {isLoading && (
            <div className="py-16 text-center text-sm text-slate-500">Đang tải chủ đề...</div>
          )}
          {!isLoading && error && (
            <div className="py-16 text-center text-sm text-red-600">{error}</div>
          )}
          {!isLoading && !error && topics.length === 0 && (
            <div className="py-16 text-center text-sm text-slate-500">
              Danh mục này chưa có chủ đề nào.
            </div>
          )}

          {!isLoading && !error && topics.length > 0 && (
            <div className="grid grid-cols-1 lg:grid-cols-[360px_1fr] gap-6 items-start">
              {/* Left column -- topic list, dark-green header card. */}
              <div className="rounded-2xl border border-slate-200 bg-white shadow-xs overflow-hidden">
                <div className="bg-gradient-to-br from-indigo-900 via-indigo-800 to-indigo-900 px-5 py-5 text-white">
                  <span className="text-xs font-bold uppercase tracking-wider text-indigo-300">
                    Danh sách chủ đề
                  </span>
                  <h2 className="mt-1 text-lg font-bold leading-snug">Chọn chủ đề</h2>
                  <p className="mt-1 text-xs text-indigo-200">
                    {topics.length} chủ đề trong danh mục này
                  </p>
                </div>
                <div className="max-h-[520px] overflow-y-auto divide-y divide-slate-100">
                  {topics.map((topic) => {
                    const isSelected = topic.id === selectedTopicId;
                    return (
                      <button
                        key={topic.id}
                        onClick={() => setSelectedTopicId(topic.id)}
                        className={`flex w-full items-center gap-3 px-5 py-3.5 text-left transition-colors cursor-pointer ${
                          isSelected
                            ? "bg-indigo-50 border-l-4 border-indigo-500"
                            : "border-l-4 border-transparent hover:bg-slate-50"
                        }`}
                      >
                        <span
                          className={`flex h-9 w-9 shrink-0 items-center justify-center rounded-lg text-xs font-bold ${
                            isSelected
                              ? "bg-indigo-600 text-white"
                              : "bg-slate-100 text-slate-500"
                          }`}
                        >
                          {topic.externalCode}
                        </span>
                        <span className="min-w-0 flex-1">
                          <span
                            className={`block text-sm font-semibold truncate ${
                              isSelected ? "text-indigo-800" : "text-slate-800"
                            }`}
                          >
                            {topic.title}
                          </span>
                          <span className="block text-xs text-slate-400 mt-0.5">
                            {topic.vocabularyCount} từ · {topic.sentenceCount} câu mẫu ·{" "}
                            {topic.questionCount} câu hỏi
                          </span>
                        </span>
                      </button>
                    );
                  })}
                </div>
              </div>

              {/* Right column -- selected topic's content, as a path. */}
              <div className="rounded-2xl border border-slate-200 bg-white shadow-xs p-6 sm:p-7">
                {!selectedTopic ? (
                  <p className="text-sm text-slate-500">
                    Chọn một chủ đề ở danh sách bên trái để xem nội dung luyện tập.
                  </p>
                ) : (
                  <>
                    <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4 pb-5 border-b border-slate-100">
                      <div className="space-y-1">
                        <Badge variant="outline" className="text-xs">
                          {selectedTopic.externalCode}
                        </Badge>
                        <h2 className="text-xl sm:text-2xl font-bold tracking-tight text-slate-900">
                          {selectedTopic.title}
                        </h2>
                        <p className="text-xs text-slate-500">
                          {selectedTopic.vocabularyCount} từ vựng ·{" "}
                          {selectedTopic.sentenceCount} câu mẫu · {selectedTopic.questionCount}{" "}
                          câu hỏi
                        </p>
                      </div>
                      <Link
                        href={`/speaking/practice/${categoryId}/${selectedTopic.id}`}
                        className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-4 py-2.5 text-xs font-bold text-white hover:bg-indigo-700 shrink-0"
                      >
                        Mở toàn bộ chủ đề <ArrowRight className="h-3.5 w-3.5" />
                      </Link>
                    </div>

                    {/* Learning path -- vertical sequence of numbered
                        circles connected by a dashed line, each pointing
                        to a card for one tab of the topic-detail page.
                        Never shows a 0-count node as if it had content. */}
                    <ol className="mt-6 space-y-0">
                      {PATH_STEPS.filter(
                        (step) =>
                          step.countKey === null ||
                          (selectedTopic[step.countKey] ?? 0) > 0
                      ).map((step, idx, arr) => {
                        const Icon = step.icon;
                        const count = step.countKey ? selectedTopic[step.countKey] : null;
                        const isLast = idx === arr.length - 1;
                        return (
                          <li key={step.tab} className="flex gap-4">
                            <div className="flex flex-col items-center">
                              <span className="flex h-11 w-11 shrink-0 items-center justify-center rounded-full border-2 border-indigo-300 bg-indigo-50 text-sm font-bold text-indigo-700">
                                {String(idx + 1).padStart(2, "0")}
                              </span>
                              {!isLast && (
                                <span className="w-0.5 flex-1 min-h-6 border-l-2 border-dashed border-indigo-200 my-1" />
                              )}
                            </div>
                            <Link
                              href={`/speaking/practice/${categoryId}/${selectedTopic.id}?tab=${step.tab}`}
                              className="group flex-1 mb-4 rounded-xl border border-slate-200 bg-slate-50/60 p-4 hover:border-indigo-300 hover:bg-white transition-colors"
                            >
                              <div className="flex items-start justify-between gap-3">
                                <div className="min-w-0">
                                  <span className="inline-flex items-center gap-1 text-xs font-bold uppercase tracking-wider text-indigo-500">
                                    <Icon className="h-3 w-3" />
                                    {step.label}
                                  </span>
                                  <h3 className="mt-1 text-base font-bold text-slate-900">
                                    {step.title}
                                    {typeof count === "number" && (
                                      <span className="ml-1.5 text-xs font-semibold text-slate-400">
                                        ({count} {step.unit})
                                      </span>
                                    )}
                                  </h3>
                                </div>
                              </div>
                              <span className="mt-2 inline-flex items-center gap-1 text-xs font-semibold text-indigo-600 group-hover:gap-1.5 transition-all">
                                Xem thông tin bài học <ArrowRight className="h-3 w-3" />
                              </span>
                            </Link>
                          </li>
                        );
                      })}
                    </ol>
                  </>
                )}
              </div>
            </div>
          )}
        </div>
      </div>
      <Footer />
    </div>
  );
}
