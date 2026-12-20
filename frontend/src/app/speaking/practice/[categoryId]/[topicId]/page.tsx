"use client";

import { useCallback } from "react";
import { useAsyncLoad } from "@/hooks/useAsyncLoad";
import { useState } from "react";
import { useParams, useSearchParams } from "next/navigation";
import Link from "next/link";
import { ChevronLeft, Volume2 } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Footer } from "@/components/layout/Footer";
import { speakingContentService } from "@/services/speaking-content.service";
import { TopicPracticeRecorder } from "@/features/speaking/TopicPracticeRecorder";
import type {
  SpeakingQuestion,
  SpeakingReferenceSentence,
  SpeakingTopicDetail,
  SpeakingVocabularyItem,
} from "@/types/speaking";

type Tab = "vocabulary" | "sentences" | "questions" | "practice";

type PracticeTarget =
  | { kind: "sentence"; sentence: SpeakingReferenceSentence }
  | { kind: "question"; question: SpeakingQuestion }
  | null;

const VALID_TABS: Tab[] = ["vocabulary", "sentences", "questions", "practice"];

export default function SpeakingTopicDetailPage() {
  const params = useParams<{ categoryId: string; topicId: string }>();
  const { categoryId, topicId } = params;
  // Lets a "path" link from /speaking/practice/[categoryId] (e.g.
  // "?tab=sentences") open directly on that tab -- additive only, the tab
  // is still plain client state afterward (not kept in sync with the URL
  // on further clicks), so every pre-existing way of reaching this page
  // (no query string at all) keeps defaulting to "vocabulary" exactly as
  // before.
  const searchParams = useSearchParams();
  const requestedTab = searchParams.get("tab");
  const initialTab: Tab =
    requestedTab && (VALID_TABS as string[]).includes(requestedTab)
      ? (requestedTab as Tab)
      : "vocabulary";

  const [tab, setTab] = useState<Tab>(initialTab);
  const [practiceTarget, setPracticeTarget] = useState<PracticeTarget>(null);

  const fetchTopic = useCallback(
    () =>
      Promise.all([
        speakingContentService.getTopic(topicId),
        speakingContentService.getVocabulary(topicId, 1, 100),
        speakingContentService.getSentences(topicId, 1, 100),
        speakingContentService.getQuestions(topicId, 1, 100),
      ]),
    [topicId]
  );
  const { data: topicData, error, loading: isLoading } = useAsyncLoad(
    fetchTopic,
    "Không thể tải nội dung chủ đề."
  );
  const topicDetail: SpeakingTopicDetail | null = topicData ? topicData[0] : null;
  const vocabulary: SpeakingVocabularyItem[] = topicData ? topicData[1].items : [];
  const sentences: SpeakingReferenceSentence[] = topicData ? topicData[2].items : [];
  const questions: SpeakingQuestion[] = topicData ? topicData[3].items : [];

  const tabs: { id: Tab; label: string; count?: number }[] = [
    { id: "vocabulary", label: "Từ vựng", count: topicDetail?.vocabularyCount },
    { id: "sentences", label: "Câu mẫu", count: topicDetail?.sentenceCount },
    { id: "questions", label: "Câu hỏi", count: topicDetail?.questionCount },
    { id: "practice", label: "Luyện nói" },
  ];

  return (
    <div className="flex flex-col min-h-screen">
      <div className="flex-1 bg-slate-50 py-10">
        <div className="mx-auto max-w-4xl px-4 sm:px-6 lg:px-8">
          <Link
            href={`/speaking/practice/${categoryId}`}
            className="flex w-fit items-center gap-1 text-xs font-medium text-slate-500 hover:text-slate-700 mb-4"
          >
            <ChevronLeft className="h-3.5 w-3.5" />
            Danh sách chủ đề
          </Link>

          {isLoading && (
            <div className="py-16 text-center text-sm text-slate-500">Đang tải...</div>
          )}
          {!isLoading && error && (
            <div className="py-16 text-center text-sm text-red-600">{error}</div>
          )}

          {!isLoading && !error && topicDetail && (
            <>
              <span className="inline-flex items-center gap-1.5 text-xs font-bold uppercase tracking-wider text-indigo-600">
                <span className="h-1.5 w-1.5 rounded-full bg-indigo-500" />
                Chi tiết chủ đề
              </span>
              <div className="flex items-center gap-2 mt-1.5 mb-1">
                <Badge variant="outline" className="text-xs">
                  {topicDetail.externalCode}
                </Badge>
              </div>
              <h1 className="text-2xl sm:text-3xl font-extrabold tracking-tight text-slate-900">
                {topicDetail.title}
              </h1>

              <div className="mt-6 flex items-center gap-1.5 overflow-x-auto border-b border-slate-200 pb-0">
                {tabs.map((t) => (
                  <button
                    key={t.id}
                    onClick={() => setTab(t.id)}
                    className={`relative px-4 py-2.5 text-sm font-semibold whitespace-nowrap transition-colors cursor-pointer ${
                      tab === t.id
                        ? "text-indigo-600 border-b-2 border-indigo-600"
                        : "text-slate-500 hover:text-slate-700 border-b-2 border-transparent"
                    }`}
                  >
                    {t.label}
                    {typeof t.count === "number" && (
                      <span className="ml-1.5 text-xs text-slate-400">({t.count})</span>
                    )}
                  </button>
                ))}
              </div>

              <div className="mt-6">
                {tab === "vocabulary" && <VocabularyTab items={vocabulary} />}
                {tab === "sentences" && (
                  <SentencesTab
                    items={sentences}
                    onPractice={(sentence) => {
                      setPracticeTarget({ kind: "sentence", sentence });
                      setTab("practice");
                    }}
                  />
                )}
                {tab === "questions" && (
                  <QuestionsTab
                    items={questions}
                    onPractice={(question) => {
                      setPracticeTarget({ kind: "question", question });
                      setTab("practice");
                    }}
                  />
                )}
                {tab === "practice" && (
                  <PracticeTab
                    topicTitle={topicDetail.title}
                    sentences={sentences}
                    questions={questions}
                    target={practiceTarget}
                    onSelectSentence={(sentence) =>
                      setPracticeTarget({ kind: "sentence", sentence })
                    }
                    onSelectQuestion={(question) =>
                      setPracticeTarget({ kind: "question", question })
                    }
                    onClear={() => setPracticeTarget(null)}
                  />
                )}
              </div>
            </>
          )}
        </div>
      </div>
      <Footer />
    </div>
  );
}

function VocabularyTab({ items }: { items: SpeakingVocabularyItem[] }) {
  if (items.length === 0) {
    return (
      <div className="py-12 text-center text-sm text-slate-500">
        Chủ đề này chưa có từ vựng.
      </div>
    );
  }
  return (
    <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
      {items.map((item) => (
        <div
          key={item.id}
          className="rounded-xl border border-slate-200 bg-white p-4 space-y-1.5"
        >
          <div className="flex items-baseline justify-between gap-2">
            <span className="font-bold text-slate-900">{item.englishWord}</span>
            {item.cefrLevel && (
              <Badge variant="secondary" className="text-xs">
                {item.cefrLevel}
              </Badge>
            )}
          </div>
          {item.ipa && <p className="text-xs text-indigo-600 font-mono">{item.ipa}</p>}
          {item.vietnameseMeaning && (
            <p className="text-xs text-slate-600">{item.vietnameseMeaning}</p>
          )}
          {item.exampleSentence && (
            <div className="pt-1.5 border-t border-slate-100 mt-1.5">
              <p className="text-xs text-slate-700 italic">&ldquo;{item.exampleSentence}&rdquo;</p>
              {item.exampleTranslation && (
                <p className="text-xs text-slate-400 mt-0.5">{item.exampleTranslation}</p>
              )}
            </div>
          )}
        </div>
      ))}
    </div>
  );
}

function SentencesTab({
  items,
  onPractice,
}: {
  items: SpeakingReferenceSentence[];
  onPractice: (sentence: SpeakingReferenceSentence) => void;
}) {
  if (items.length === 0) {
    return (
      <div className="py-12 text-center text-sm text-slate-500">
        Chủ đề này chưa có câu mẫu.
      </div>
    );
  }
  return (
    <div className="space-y-3">
      {items.map((item) => (
        <div
          key={item.id}
          className="flex items-start justify-between gap-3 rounded-xl border border-slate-200 bg-white p-4"
        >
          <div className="space-y-1">
            <p className="text-sm font-medium text-slate-900">{item.sentenceText}</p>
            {item.ipa && <p className="text-xs text-indigo-600 font-mono">{item.ipa}</p>}
            {item.vietnameseTranslation && (
              <p className="text-xs text-slate-500">{item.vietnameseTranslation}</p>
            )}
          </div>
          <button
            onClick={() => onPractice(item)}
            className="shrink-0 inline-flex items-center gap-1 rounded-lg bg-indigo-50 px-3 py-1.5 text-xs font-semibold text-indigo-700 hover:bg-indigo-100 cursor-pointer"
          >
            <Volume2 className="h-3.5 w-3.5" />
            Luyện nói
          </button>
        </div>
      ))}
    </div>
  );
}

function QuestionsTab({
  items,
  onPractice,
}: {
  items: SpeakingQuestion[];
  onPractice: (question: SpeakingQuestion) => void;
}) {
  if (items.length === 0) {
    return (
      <div className="py-12 text-center text-sm text-slate-500">
        Chủ đề này chưa có câu hỏi.
      </div>
    );
  }
  return (
    <div className="space-y-3">
      {items.map((item) => (
        <div
          key={item.id}
          className="flex items-start justify-between gap-3 rounded-xl border border-slate-200 bg-white p-4"
        >
          <div className="space-y-1">
            <p className="text-sm font-medium text-slate-900">{item.questionText}</p>
            {item.sourceType && (
              <p className="text-xs text-slate-400">{item.sourceType}</p>
            )}
          </div>
          <button
            onClick={() => onPractice(item)}
            className="shrink-0 inline-flex items-center gap-1 rounded-lg bg-indigo-50 px-3 py-1.5 text-xs font-semibold text-indigo-700 hover:bg-indigo-100 cursor-pointer"
          >
            <Volume2 className="h-3.5 w-3.5" />
            Trả lời
          </button>
        </div>
      ))}
    </div>
  );
}

function PracticeTab({
  topicTitle,
  sentences,
  questions,
  target,
  onSelectSentence,
  onSelectQuestion,
  onClear,
}: {
  topicTitle: string;
  sentences: SpeakingReferenceSentence[];
  questions: SpeakingQuestion[];
  target: PracticeTarget;
  onSelectSentence: (sentence: SpeakingReferenceSentence) => void;
  onSelectQuestion: (question: SpeakingQuestion) => void;
  onClear: () => void;
}) {
  if (!target) {
    return (
      <div className="space-y-6">
        <p className="text-sm text-slate-600">
          Chọn một câu mẫu hoặc câu hỏi để luyện nói, hoặc chọn trực tiếp từ tab tương ứng.
        </p>
        {sentences.length > 0 && (
          <div>
            <h4 className="text-xs font-bold text-slate-700 mb-2">Câu mẫu</h4>
            <div className="flex flex-wrap gap-2">
              {sentences.slice(0, 10).map((s) => (
                <button
                  key={s.id}
                  onClick={() => onSelectSentence(s)}
                  className="rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs text-slate-700 hover:border-indigo-300 hover:text-indigo-700 cursor-pointer"
                >
                  {s.sentenceText.length > 40 ? `${s.sentenceText.slice(0, 40)}…` : s.sentenceText}
                </button>
              ))}
            </div>
          </div>
        )}
        {questions.length > 0 && (
          <div>
            <h4 className="text-xs font-bold text-slate-700 mb-2">Câu hỏi</h4>
            <div className="flex flex-wrap gap-2">
              {questions.slice(0, 10).map((q) => (
                <button
                  key={q.id}
                  onClick={() => onSelectQuestion(q)}
                  className="rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs text-slate-700 hover:border-indigo-300 hover:text-indigo-700 cursor-pointer"
                >
                  {q.questionText.length > 40 ? `${q.questionText.slice(0, 40)}…` : q.questionText}
                </button>
              ))}
            </div>
          </div>
        )}
        {sentences.length === 0 && questions.length === 0 && (
          <p className="text-sm text-slate-500">
            Chủ đề này chưa có câu mẫu hoặc câu hỏi để luyện nói.
          </p>
        )}
      </div>
    );
  }

  const referenceText =
    target.kind === "sentence" ? target.sentence.sentenceText : target.question.questionText;

  return (
    <div className="space-y-4">
      <button
        onClick={onClear}
        className="text-xs font-medium text-slate-500 hover:text-slate-700 cursor-pointer"
      >
        ‹ Chọn câu khác
      </button>
      <TopicPracticeRecorder
        key={target.kind === "sentence" ? target.sentence.id : target.question.id}
        topic={topicTitle}
        referenceText={referenceText}
        sentenceId={target.kind === "sentence" ? target.sentence.id : undefined}
        questionId={target.kind === "question" ? target.question.id : undefined}
      />
    </div>
  );
}
