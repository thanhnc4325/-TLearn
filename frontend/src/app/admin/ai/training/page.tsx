"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import {
  BarChart3,
  Database,
  FlaskConical,
  GraduationCap,
  Library,
  PackageCheck,
  Workflow,
} from "lucide-react";
import type { LucideIcon } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { AdminPageNotice, AdminShell } from "@/components/dashboard/AdminShell";
import { useAuthStore } from "@/stores/useAuthStore";
import { adminAiService } from "@/services/admin-ai.service";
import type { AiOverview } from "@/types/admin-ai";

/**
 * AI Training Workspace.
 *
 * Only the RAG Knowledge Base section is backed by real data/pages. Every other
 * section is labelled Planned or Unavailable and has NO action control, no
 * placeholder metric, no loss curve and no progress bar: nothing here can be
 * mistaken for a working training pipeline. RAG indexing (documents -> chunks ->
 * embeddings) is retrieval infrastructure and is never presented as fine-tuning.
 */

type SectionStatus = "available" | "planned" | "unavailable";

const STATUS_BADGE: Record<SectionStatus, { variant: "success" | "info" | "warning"; label: string }> = {
  available: { variant: "success", label: "Khả dụng" },
  planned: { variant: "info", label: "Planned · Đã lên kế hoạch" },
  unavailable: { variant: "warning", label: "Unavailable · Chưa khả dụng" },
};

function SectionCard({
  icon: Icon,
  title,
  status,
  summary,
  needs,
  children,
}: {
  icon: LucideIcon;
  title: string;
  status: SectionStatus;
  summary: string;
  /** What must exist before this section can become real (planned / unavailable only). */
  needs?: string[];
  children?: React.ReactNode;
}) {
  const badge = STATUS_BADGE[status];
  return (
    <section className="flex h-full flex-col rounded-xl border border-slate-200 bg-white shadow-2xs">
      <header className="flex items-start justify-between gap-3 border-b border-slate-100 px-5 py-3.5">
        <h2 className="flex min-w-0 items-center gap-2 text-sm font-bold text-slate-900">
          <Icon className="h-4 w-4 shrink-0 text-indigo-600" />
          <span className="truncate">{title}</span>
        </h2>
        <Badge variant={badge.variant} className="shrink-0 whitespace-nowrap text-xs">
          {badge.label}
        </Badge>
      </header>
      <div className="flex-1 space-y-3 px-5 py-4 text-xs text-slate-600">
        <p className="leading-relaxed">{summary}</p>
        {needs && needs.length > 0 && (
          <div>
            <p className="mb-1 font-semibold text-slate-700">Cần có trước khi triển khai:</p>
            <ul className="list-disc space-y-1 pl-4 marker:text-slate-300">
              {needs.map((n) => (
                <li key={n}>{n}</li>
              ))}
            </ul>
          </div>
        )}
        {children}
      </div>
    </section>
  );
}

export default function AiTrainingWorkspacePage() {
  const { user, hydrate } = useAuthStore();
  const isAdmin = user?.role === "admin";
  const [isRoleReady, setIsRoleReady] = useState(false);
  // Result of the one real data call (RAG stats); null while loading.
  const [rag, setRag] = useState<{ data: AiOverview | null; error: string | null } | null>(null);

  useEffect(() => {
    let cancelled = false;
    hydrate().finally(() => {
      if (!cancelled) setIsRoleReady(true);
    });
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (!isRoleReady || !isAdmin) return;
    let cancelled = false;
    adminAiService
      .getOverview()
      .then((data) => !cancelled && setRag({ data, error: null }))
      .catch(
        (err) =>
          !cancelled &&
          setRag({ data: null, error: err instanceof Error ? err.message : "Không thể tải thống kê RAG." })
      );
    return () => {
      cancelled = true;
    };
  }, [isRoleReady, isAdmin]);

  if (!isRoleReady) return <AdminPageNotice>Đang tải...</AdminPageNotice>;
  if (!isAdmin) return <AdminPageNotice>Bạn không có quyền truy cập AI Center.</AdminPageNotice>;

  const overview = rag?.data ?? null;
  const chatModel = overview?.ollama.chatModelConfigured ?? "mô hình chat";
  const embeddingModel = overview?.embeddingIdentity.model ?? "mô hình embedding";
  const stat = (value: number | undefined) => (value === undefined ? "—" : value);

  return (
    <AdminShell
      title="AI Training Workspace"
      subtitle="RAG Knowledge Base và lối vào AI Center (dataset, training jobs, evaluation, registry, serving)"
    >
      <div className="rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-xs text-amber-900">
        <p className="font-semibold">Fine-tuning được quản lý ở AI Center (vòng đời mô hình).</p>
        <p className="mt-1 leading-relaxed">
          Cập nhật cơ sở tri thức RAG (tách đoạn và tạo embedding) <strong>không phải</strong> huấn luyện mô hình: nó
          không thay đổi trọng số của <span className="font-mono">{chatModel}</span>. Dataset, training jobs, evaluation, registry và
          serving nằm trong{" "}
          <Link href="/admin/ai/center" className="font-semibold underline">AI Center</Link>; mọi số liệu ở đó lấy từ cơ sở dữ liệu thật.
        </p>
      </div>

      <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
        <SectionCard
          icon={Library}
          title="RAG Knowledge Base"
          status="available"
          summary="Tài liệu bài giảng được nạp, tách đoạn và tạo embedding để AI truy xuất khi trả lời. Đây là truy xuất tri thức, không phải fine-tuning."
        >
          {rag === null ? (
            <p className="text-slate-400">Đang tải thống kê...</p>
          ) : rag.error ? (
            <p role="alert" className="text-red-700">
              {rag.error}
            </p>
          ) : (
            <dl className="grid grid-cols-3 gap-2 rounded-lg bg-slate-50 p-3 text-center">
              <div>
                <dt className="text-slate-500">Tài liệu</dt>
                <dd className="text-lg font-bold tabular-nums text-slate-900">{stat(overview?.documentsTotal)}</dd>
              </div>
              <div>
                <dt className="text-slate-500">Chunks</dt>
                <dd className="text-lg font-bold tabular-nums text-slate-900">{stat(overview?.totalChunks)}</dd>
              </div>
              <div>
                <dt className="text-slate-500">Embeddings</dt>
                <dd className="text-lg font-bold tabular-nums text-slate-900">{stat(overview?.totalEmbeddings)}</dd>
              </div>
            </dl>
          )}
          {overview && (
            <p>
              Embedding: <span className="font-mono">{overview.embeddingIdentity.model}</span> ·{" "}
              {overview.embeddingIdentity.dimension} chiều
            </p>
          )}
          <div className="flex flex-wrap gap-2 pt-1">
            <Link
              href="/admin/ai/documents"
              className="rounded-lg border border-slate-200 px-3 py-1.5 font-medium text-indigo-700 hover:bg-slate-50"
            >
              Tài liệu & Tiến trình
            </Link>
            <Link
              href="/admin/ai/rag-eval"
              className="rounded-lg border border-slate-200 px-3 py-1.5 font-medium text-indigo-700 hover:bg-slate-50"
            >
              Đánh giá truy xuất RAG
            </Link>
          </div>
        </SectionCard>

        <SectionCard icon={Database} title="Dataset Management" status="available" summary="Danh sách dataset, phiên bản bất biến, thống kê, provenance và điều kiện sử dụng.">
          <Link href="/admin/ai/center/datasets" className="inline-block rounded-lg border border-slate-200 px-3 py-1.5 font-medium text-indigo-700 hover:bg-slate-50">Mở trong AI Center</Link>
        </SectionCard>

        

        <SectionCard icon={Workflow} title="Training Pipeline" status="available" summary="Xếp hàng, theo dõi, yêu cầu dừng/resume. Việc chạy GPU do runner của operator thực hiện với guard riêng.">
          <Link href="/admin/ai/center/training" className="inline-block rounded-lg border border-slate-200 px-3 py-1.5 font-medium text-indigo-700 hover:bg-slate-50">Mở trong AI Center</Link>
        </SectionCard>

        <SectionCard icon={BarChart3} title="Evaluation" status="available" summary="Yêu cầu đánh giá, run bất biến, so sánh baseline và candidate.">
          <Link href="/admin/ai/center/evaluations" className="inline-block rounded-lg border border-slate-200 px-3 py-1.5 font-medium text-indigo-700 hover:bg-slate-50">Mở trong AI Center</Link>
        </SectionCard>

        <SectionCard icon={PackageCheck} title="Model Registry" status="available" summary="Phiên bản model, trạng thái vòng đời tách bạch và quy trình duyệt có audit.">
          <Link href="/admin/ai/center/models" className="inline-block rounded-lg border border-slate-200 px-3 py-1.5 font-medium text-indigo-700 hover:bg-slate-50">Mở trong AI Center</Link>
        </SectionCard>
      </div>

      <div className="flex items-center gap-2 text-xs text-slate-400">
        <FlaskConical className="h-3.5 w-3.5" />
        <GraduationCap className="h-3.5 w-3.5" />
        <span>
          Mô hình chat và embedding đang dùng không thay đổi: <span className="font-mono">{chatModel}</span>,{" "}
          <span className="font-mono">{embeddingModel}</span>.
        </span>
      </div>
    </AdminShell>
  );
}
