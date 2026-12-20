"use client";

import Link from "next/link";
import { ClipboardList, Headphones } from "lucide-react";
import { TeacherTrainingShell, Gate, useLoad } from "@/components/training-data/common";
import { trainingDataTeacher } from "@/services/training-data.service";
import { LabelingConsentGate } from "@/features/training-data/LabelingConsentGate";

// Module-level so the identity is stable (useLoad refetches whenever the function identity changes).
const loadQueue = () => trainingDataTeacher.queue(0);

/** Pending / in-progress counts: loaded ONLY inside the consent gate (the backend also returns an empty queue without consent). */
function StudentReviewCounts() {
  const queue = useLoad(loadQueue);
  const claims = useLoad(trainingDataTeacher.claims);
  return (
    <div className="mt-2 flex flex-wrap gap-3 text-xs font-medium text-indigo-700" data-testid="student-review-counts">
      <Gate state={queue}>{(q) => <span data-testid="count-pending">{q.length} bản ghi đang chờ</span>}</Gate>
      <Gate state={claims}>{(c) => <span data-testid="count-in-progress">{c.length} bản ghi đang xử lý</span>}</Gate>
    </div>
  );
}

export default function TeacherTrainingHubPage() {
  const tasks = useLoad(trainingDataTeacher.myTasks);
  return (
    <TeacherTrainingShell
      title="Dữ liệu huấn luyện"
      subtitle="Hai việc riêng biệt: ghi âm theo nhiệm vụ Admin giao, và review bản ghi học viên đã đồng ý."
    >
      <p className="mb-3 text-xs text-slate-500">Mới: <Link href="/teacher/synthetic-gold" className="font-semibold text-indigo-700 underline">gán nhãn bản ghi tổng hợp (TTS)</Link> cho nghiên cứu.</p>
      <div className="grid gap-3 md:grid-cols-2">
        <Link href="/teacher/training-data/tasks" className="flex gap-3 rounded-xl border border-slate-200 bg-white p-4 shadow-xs transition-colors hover:border-indigo-300">
          <ClipboardList className="mt-0.5 h-5 w-5 shrink-0 text-indigo-600" />
          <div>
            <p className="text-sm font-semibold text-slate-900">Nhiệm vụ ghi âm của tôi</p>
            <p className="mt-0.5 text-xs text-slate-500">Đọc nội dung được giao, ghi âm hoặc gửi file, theo dõi trạng thái.</p>
            <Gate state={tasks}>{(t) => <p className="mt-2 text-xs font-medium text-indigo-700">{t.length} nhiệm vụ được giao</p>}</Gate>
          </div>
        </Link>
        <Link href="/teacher/training-data/student" className="flex gap-3 rounded-xl border border-slate-200 bg-white p-4 shadow-xs transition-colors hover:border-indigo-300">
          <Headphones className="mt-0.5 h-5 w-5 shrink-0 text-indigo-600" />
          <div>
            <p className="text-sm font-semibold text-slate-900">Review bản ghi học viên</p>
            <p className="mt-0.5 text-xs text-slate-500">Chấm bài Speaking vừa được chuyển tới, và gán nhãn độc lập các bản ghi đã có đồng ý huấn luyện AI.</p>
          </div>
        </Link>
      </div>
      <div className="mt-4">
        <LabelingConsentGate>{() => <StudentReviewCounts />}</LabelingConsentGate>
      </div>
    </TeacherTrainingShell>
  );
}
