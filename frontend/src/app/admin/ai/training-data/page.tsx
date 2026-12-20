"use client";

import Link from "next/link";
import { BookOpenCheck, Database, FileArchive, GraduationCap, Layers, UserRound } from "lucide-react";
import { AdminTrainingFrame } from "@/components/training-data/AdminTrainingFrame";
import { Gate, useLoad } from "@/components/training-data/common";
import { KPIStatCard } from "@/components/dashboard/KPIStatCard";
import { trainingDataAdmin } from "@/services/training-data.service";
import type { Overview } from "@/types/training-data";

const SECTIONS = [
  { href: "/admin/ai/training-data/student", icon: UserRound, title: "Dữ liệu học viên", text: "Bài Speaking đã qua AI và Giáo viên — Admin so sánh, duyệt hoặc từ chối; kèm mẫu huấn luyện đã có đồng ý." },
  { href: "/admin/ai/training-data/teacher", icon: GraduationCap, title: "Dữ liệu giáo viên", text: "Giao nhiệm vụ ghi âm cho giáo viên, theo dõi tiến độ và duyệt bản ghi tham chiếu." },
  { href: "/admin/ai/training-data/external", icon: FileArchive, title: "Import bộ dữ liệu ngoài", text: "Tải gói dữ liệu, kiểm tra, xem trước, xác nhận giấy phép rồi duyệt hoặc từ chối." },
  { href: "/admin/ai/training-data/approved", icon: BookOpenCheck, title: "Dữ liệu đã duyệt", text: "Kho mẫu đã duyệt từ cả ba nguồn, lọc theo nguồn và task." },
  { href: "/admin/ai/training-data/datasets", icon: Layers, title: "Phiên bản dataset", text: "Tạo dataset, thêm mẫu, khóa phiên bản bất biến, chặn rò rỉ benchmark." },
];

function sum(o: Record<string, number> | undefined): number {
  return o ? Object.values(o).reduce((a, b) => a + b, 0) : 0;
}

export default function TrainingDataOverviewPage() {
  const state = useLoad(trainingDataAdmin.overview);
  return (
    <AdminTrainingFrame
      title="Dữ liệu huấn luyện"
      subtitle="Ba nguồn độc lập — Học viên, Giáo viên, Bộ dữ liệu ngoài — mỗi nguồn có quy trình duyệt riêng trước khi vào kho dữ liệu đã duyệt."
    >
      <Gate state={state}>
        {(o: Overview) => {
          const by = o.samples_by_source_and_status;
          return (
            <>
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
                <KPIStatCard label="Mẫu học viên" value={sum(by.student)} icon={UserRound} hint={`${by.student?.pending_admin ?? 0} chờ Admin`} />
                <KPIStatCard label="Mẫu giáo viên" value={sum(by.teacher)} icon={GraduationCap} hint={`${by.teacher?.pending_admin ?? 0} chờ Admin`} />
                <KPIStatCard label="Mẫu từ bộ dữ liệu ngoài" value={sum(by.external)} icon={FileArchive} hint={`${o.external_imports_by_status.validated ?? 0} import chờ duyệt`} />
                <KPIStatCard label="Phiên bản đã khóa" value={o.locked_versions} icon={Database} hint={`${o.datasets} dataset · ${o.exclusions} mục loại trừ`} />
              </div>
              {o.pipeline && (
                <div className="space-y-2" data-testid="pipeline-counts">
                  <h3 className="text-sm font-bold text-slate-900">Luồng dữ liệu học viên — từng giai đoạn</h3>
                  <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
                    <KPIStatCard label="Bài nói đã chấm xong" value={o.pipeline.student_recordings_completed} icon={UserRound} hint="mọi học viên, chưa nghĩa là đủ điều kiện" />
                    <KPIStatCard label="Chờ giáo viên" value={o.pipeline.student_samples_awaiting_teacher} icon={GraduationCap} hint={`${o.pipeline.student_samples_needs_correction} cần sửa`} />
                    <KPIStatCard label="Chờ Admin" value={o.pipeline.student_samples_awaiting_admin} icon={BookOpenCheck} hint={`${o.pipeline.student_samples_rejected} từ chối · ${o.pipeline.student_samples_withdrawn} đã rút`} />
                    <KPIStatCard label="Đã duyệt & đồng ý còn hiệu lực" value={o.pipeline.student_samples_approved_and_consent_effective} icon={Database} hint={`${o.pipeline.student_samples_approved} đã duyệt · ${o.pipeline.gold_label_proposals} đề xuất nhãn chuẩn`} />
                  </div>
                  <p className="text-xs text-slate-400">&quot;Đủ điều kiện&quot; thực sự còn được kiểm tra lại khi đưa vào dataset (đồng ý, người trưởng thành, thời điểm ghi âm). Hiện thời điểm ghi âm của học viên chưa được xác minh nên chưa mẫu nào được đưa vào dataset.</p>
                </div>
              )}
              <div className="grid gap-3 md:grid-cols-2">
                {SECTIONS.map((s) => (
                  <Link key={s.href} href={s.href} className="flex gap-3 rounded-xl border border-slate-200 bg-white p-4 shadow-xs transition-colors hover:border-indigo-300">
                    <s.icon className="mt-0.5 h-5 w-5 shrink-0 text-indigo-600" />
                    <div>
                      <p className="text-sm font-semibold text-slate-900">{s.title}</p>
                      <p className="mt-0.5 text-xs text-slate-500">{s.text}</p>
                    </div>
                  </Link>
                ))}
              </div>
              <p className="text-xs text-slate-400">
                Mọi con số lấy trực tiếp từ cơ sở dữ liệu. Duyệt dữ liệu không tự tạo dataset và không bắt đầu huấn luyện — các bước đó luôn do Admin thực hiện riêng.
              </p>
            </>
          );
        }}
      </Gate>
    </AdminTrainingFrame>
  );
}
