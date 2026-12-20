"use client";

import Link from "next/link";
import { DataTable, type Column } from "@/components/dashboard/DataTable";
import { Gate, StatusBadge, TeacherTrainingShell, fmtDate, useLoad } from "@/components/training-data/common";
import { StaffConsentCard } from "@/features/training-data/StaffConsentCard";
import { trainingDataTeacher } from "@/services/training-data.service";
import type { MyTask } from "@/types/training-data";

export default function MyTasksPage() {
  const state = useLoad(trainingDataTeacher.myTasks);
  const columns: Column<MyTask>[] = [
    { key: "title", header: "Nhiệm vụ", render: (r) => <span className="text-xs font-medium text-slate-800">{r.title}</span> },
    { key: "progress", header: "Đã ghi", render: (r) => <span className="text-xs tabular-nums">{r.recorded}/{r.required}</span> },
    { key: "deadline", header: "Hạn nộp", render: (r) => <span className="text-xs">{fmtDate(r.deadline)}</span>, hideBelow: "sm" },
    { key: "status", header: "Trạng thái", render: (r) => <StatusBadge status={r.status} /> },
    { key: "open", header: "", align: "right", render: (r) => <Link href={`/teacher/training-data/tasks/${r.task_id}`} className="text-xs font-medium text-indigo-700 hover:underline">Mở</Link> },
  ];
  return (
    <TeacherTrainingShell title="Nhiệm vụ ghi âm của tôi" subtitle="Chỉ hiển thị các nhiệm vụ Admin đã giao cho bạn." back={{ href: "/teacher/training-data", label: "Dữ liệu huấn luyện" }}>
      <StaffConsentCard />
      <Gate state={state}>
        {(tasks) => (
          <div className="rounded-xl border border-slate-200 bg-white">
            <DataTable columns={columns} rows={tasks} rowKey={(r) => r.task_id} emptyTitle="Chưa có nhiệm vụ nào" emptyDescription="Khi Admin giao nhiệm vụ cho bạn, nó sẽ xuất hiện ở đây." />
          </div>
        )}
      </Gate>
    </TeacherTrainingShell>
  );
}
