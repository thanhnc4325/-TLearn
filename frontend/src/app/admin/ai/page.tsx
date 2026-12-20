"use client";

import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import {
  AlertTriangle,
  Boxes,
  Cpu,
  Database,
  FileText,
  FlaskConical,
  GraduationCap,
  Layers,
  RefreshCw,
  Server,
  Workflow,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { AdminPageNotice, AdminShell } from "@/components/dashboard/AdminShell";
import { KPIStatCard } from "@/components/dashboard/KPIStatCard";
import { BarChartCard, DonutChartCard, LineChartCard } from "@/components/dashboard/charts";
import { StatusIndicator, type IndicatorStatus } from "@/components/dashboard/StatusIndicator";
import { EmptyState } from "@/components/dashboard/states";
import { useAuthStore } from "@/stores/useAuthStore";
import { adminAiService } from "@/services/admin-ai.service";
import type { AiAnalytics, AiOverview } from "@/types/admin-ai";
import { cn } from "@/lib/utils";

const RANGES = [14, 30, 90] as const;

const FEATURE_LABELS: Record<string, string> = {
  chat_questions: "Chat bài học",
  speaking_submissions: "Luyện nói (chấm bài)",
  speaking_partner_turns: "AI Speaking Partner",
  writing_grading: "Chấm bài viết",
};
const OUTCOME_LABELS: Record<string, string> = {
  completed: "Thành công",
  failed: "Thất bại",
  processing: "Đang xử lý",
  ready: "Sẵn sàng",
};

/** Maps a tri-state model check onto an indicator -- null stays "unknown". */
function modelStatus(pulled: boolean | null): { status: IndicatorStatus; label: string } {
  if (pulled === null) return { status: "unknown", label: "Không xác định" };
  return pulled ? { status: "ok", label: "Đã pull" } : { status: "warning", label: "Chưa pull" };
}

function InfraCard({
  icon: Icon,
  title,
  status,
  label,
  children,
}: {
  icon: typeof Cpu;
  title: string;
  status: IndicatorStatus;
  label: string;
  children?: React.ReactNode;
}) {
  return (
    <div className="flex h-full min-h-[5.75rem] flex-col rounded-xl border border-slate-200 bg-white px-4 py-3 shadow-2xs">
      <div className="flex items-center justify-between gap-2">
        <span className="flex min-w-0 items-center gap-2 text-xs font-medium text-slate-500">
          <Icon className="h-4 w-4 shrink-0 text-indigo-600" />
          <span className="truncate">{title}</span>
        </span>
        <StatusIndicator status={status} label={label} className="shrink-0 whitespace-nowrap" />
      </div>
      <div className="mt-auto space-y-0.5 pt-2 text-xs leading-snug text-slate-500">{children}</div>
    </div>
  );
}

export default function AiCenterOverviewPage() {
  const { user, hydrate } = useAuthStore();
  const isAdmin = user?.role === "admin";
  const [isRoleReady, setIsRoleReady] = useState(false);
  const [days, setDays] = useState<(typeof RANGES)[number]>(30);
  const [refreshKey, setRefreshKey] = useState(0);

  // Results are tagged with the request they answer, so "loading" is derived
  // (tag !== current request) instead of being set synchronously in an effect.
  const requestTag = `${days}:${refreshKey}`;
  const [overviewResult, setOverviewResult] = useState<{
    tag: string;
    data: AiOverview | null;
    error: string | null;
    at: number;
  } | null>(null);
  const [analyticsResult, setAnalyticsResult] = useState<{
    tag: string;
    data: AiAnalytics | null;
    error: string | null;
  } | null>(null);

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
    const message = (err: unknown, fallback: string) => (err instanceof Error ? err.message : fallback);
    adminAiService
      .getOverview()
      .then((data) => !cancelled && setOverviewResult({ tag: requestTag, data, error: null, at: Date.now() }))
      .catch(
        (err) =>
          !cancelled &&
          setOverviewResult({
            tag: requestTag,
            data: null,
            error: message(err, "Không thể tải dữ liệu AI Center."),
            at: Date.now(),
          })
      );
    adminAiService
      .getAnalytics(days)
      .then((data) => !cancelled && setAnalyticsResult({ tag: requestTag, data, error: null }))
      .catch(
        (err) =>
          !cancelled &&
          setAnalyticsResult({ tag: requestTag, data: null, error: message(err, "Không thể tải thống kê AI.") })
      );
    return () => {
      cancelled = true;
    };
  }, [isRoleReady, isAdmin, days, requestTag]);

  const overviewLoading = overviewResult?.tag !== requestTag;
  const overview = overviewLoading ? null : overviewResult.data;
  const overviewError = overviewLoading ? null : overviewResult.error;
  // The backend does not timestamp these snapshots, so this is when the browser received them.
  const loadedAt = overviewResult ? new Date(overviewResult.at).toLocaleTimeString("vi-VN") : null;
  const analyticsLoading = analyticsResult?.tag !== requestTag;
  const analytics = analyticsLoading ? null : analyticsResult.data;
  const analyticsError = analyticsLoading ? null : analyticsResult.error;

  const outcomeSlices = useMemo(
    () => (analytics?.speakingSubmissionOutcomes ?? []).map((o) => ({ name: OUTCOME_LABELS[o.key] ?? o.key, value: o.count })),
    [analytics]
  );
  const documentSlices = useMemo(
    () => (analytics?.documentStatuses ?? []).map((o) => ({ name: OUTCOME_LABELS[o.key] ?? o.key, value: o.count })),
    [analytics]
  );
  const featureBars = useMemo(
    () => (analytics?.usageByFeature ?? []).map((o) => ({ name: FEATURE_LABELS[o.key] ?? o.key, value: o.count })),
    [analytics]
  );
  const hasActivity = (analytics?.activity ?? []).some(
    (p) => p.chatQuestions + p.speakingSubmissions + p.speakingPartnerTurns > 0
  );

  if (!isRoleReady) return <AdminPageNotice>Đang tải...</AdminPageNotice>;

  if (!isAdmin) {
    return (
      <AdminPageNotice>
        <h1 className="text-2xl font-bold text-slate-900">Trang này dành cho quản trị viên</h1>
        <Link href="/courses" className="inline-block pt-2">
          <Button size="sm" className="bg-indigo-600 text-white hover:bg-indigo-700">
            Đến danh sách khóa học
          </Button>
        </Link>
      </AdminPageNotice>
    );
  }

  const ollama = overview?.ollama;
  const redis = overview?.redis;
  const worker = overview?.worker;
  const chat = ollama ? modelStatus(ollama.chatModelPulled) : null;
  const embed = ollama ? modelStatus(ollama.embeddingModelPulled) : null;

  return (
    <AdminShell
      title="AI Center"
      subtitle="Giám sát hạ tầng AI cục bộ, RAG và mức sử dụng — số liệu lấy từ hệ thống thực"
      responsiveHeader
      actions={
        // < sm: one full-width button per row; sm: 2-column grid (buttons fill their cell, so nothing
        // can overflow a phone screen and the long label never gets squeezed).
        // md..xl: timestamp on its own line, then the four buttons on ONE row (they need ~620px).
        // xl+: header row; timestamp + four buttons on one nowrap line, vertically centred.
        <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 md:flex md:flex-wrap md:items-center xl:flex-nowrap xl:justify-end">
          {loadedAt && (
            <span
              className="text-xs text-slate-400 sm:col-span-2 md:w-full xl:w-auto"
              title="Thời điểm trình duyệt nhận dữ liệu"
            >
              Tải lúc {loadedAt}
            </span>
          )}
          <Button
            size="sm"
            variant="outline"
            className="w-full gap-1.5 text-xs md:w-auto"
            onClick={() => setRefreshKey((k) => k + 1)}
            disabled={overviewLoading || analyticsLoading}
          >
            <RefreshCw className={cn("h-3.5 w-3.5", (overviewLoading || analyticsLoading) && "animate-spin")} />
            Làm mới
          </Button>
          <Link href="/admin/ai/documents" className="block md:inline-flex">
            <Button size="sm" variant="outline" className="w-full gap-1.5 text-xs md:w-auto">
              <FileText className="h-3.5 w-3.5" />
              Tài liệu & Tiến trình
            </Button>
          </Link>
          <Link href="/admin/ai/rag-eval" className="block md:inline-flex">
            <Button size="sm" variant="outline" className="w-full gap-1.5 text-xs md:w-auto">
              <FlaskConical className="h-3.5 w-3.5" />
              Đánh giá RAG
            </Button>
          </Link>
          <Link href="/admin/ai/training" className="block md:inline-flex">
            <Button size="sm" variant="outline" className="w-full gap-1.5 text-xs md:w-auto">
              <GraduationCap className="h-3.5 w-3.5" />
              Huấn luyện
            </Button>
          </Link>
        </div>
      }
    >
      {overviewError && (
        <div role="alert" className="rounded-xl border border-red-200 bg-red-50 p-3 text-xs text-red-700">
          {overviewError}
        </div>
      )}

      {/* ---- Infrastructure ---- */}
      <section aria-labelledby="infra-heading" className="space-y-3">
        <h2 id="infra-heading" className="text-sm font-bold text-slate-900">
          Hạ tầng
        </h2>

        {ollama && !ollama.reachable && (
          <div
            role="alert"
            className="flex items-start gap-2 rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-800"
          >
            <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
            <p className="min-w-0 break-words">
              <span className="font-semibold">Không kết nối được tới Ollama:</span>{" "}
              {ollama.error ?? "không có thông tin"}.{" "}
              <span className="text-red-700">Trạng thái model là Không xác định, không phải &ldquo;chưa pull&rdquo;.</span>
            </p>
          </div>
        )}

        {overviewLoading ? (
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-3">
            {Array.from({ length: 6 }).map((_, i) => (
              <div key={i} className="h-[5.75rem] animate-pulse rounded-xl border border-slate-200 bg-white" />
            ))}
          </div>
        ) : overview && ollama && redis && worker && chat && embed ? (
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-3">
            <InfraCard
              icon={Cpu}
              title="Ollama"
              status={ollama.reachable ? "ok" : "error"}
              label={ollama.reachable ? "Đã kết nối" : "Mất kết nối"}
            >
              {ollama.reachable ? <p>{ollama.pulledModels.length} model khả dụng</p> : <p>Chưa đọc được /api/tags</p>}
            </InfraCard>
            <InfraCard icon={Boxes} title="Model chat" status={chat.status} label={chat.label}>
              <p className="font-mono">{ollama.chatModelConfigured}</p>
            </InfraCard>
            <InfraCard icon={Layers} title="Model embedding" status={embed.status} label={embed.label}>
              <p className="font-mono">
                {overview.embeddingIdentity.model} · {overview.embeddingIdentity.dimension} chiều
              </p>
            </InfraCard>
            <InfraCard
              icon={Database}
              title="Redis"
              status={redis.reachable ? "ok" : "error"}
              label={redis.reachable ? "Đã kết nối" : "Mất kết nối"}
            >
              {redis.error && <p className="break-words text-red-700">{redis.error}</p>}
            </InfraCard>
            <InfraCard
              icon={Server}
              title="Semaphore dùng chung"
              status={!redis.reachable ? "unknown" : (redis.waitingRequests ?? 0) > 0 ? "warning" : "ok"}
              label={!redis.reachable ? "Không xác định" : (redis.waitingRequests ?? 0) > 0 ? "Có hàng đợi" : "Rảnh"}
            >
              <p>Đang xử lý: {redis.inFlightRequests ?? "—"}</p>
              <p>Đang chờ: {redis.waitingRequests ?? "—"}</p>
            </InfraCard>
            <InfraCard
              icon={Workflow}
              title="ARQ worker"
              status={worker.alive === null ? "unknown" : worker.alive ? "ok" : "error"}
              label={worker.alive === null ? "Không xác định" : worker.alive ? "Đang chạy" : "Không có heartbeat"}
            >
              {worker.alive ? (
                <>
                  <p>
                    Đang chạy: {worker.jobsOngoing ?? "—"} · Hàng đợi: {worker.queuedJobs ?? "—"}
                  </p>
                  <p>
                    Hoàn thành: {worker.jobsCompleted ?? "—"} · Lỗi: {worker.jobsFailed ?? "—"} · Thử lại:{" "}
                    {worker.jobsRetried ?? "—"}
                  </p>
                </>
              ) : worker.alive === false ? (
                <p>Không thấy health-check key của ARQ trong Redis.</p>
              ) : (
                <p className="break-words">{worker.error}</p>
              )}
            </InfraCard>
          </div>
        ) : null}
      </section>

      {/* ---- RAG ---- */}
      <section aria-labelledby="rag-heading" className="space-y-3">
        <div className="flex items-center justify-between">
          <h2 id="rag-heading" className="text-sm font-bold text-slate-900">
            RAG
          </h2>
          {overview && (
            <p className="text-xs text-slate-500">
              Danh tính embedding:{" "}
              <span className="font-mono">
                {overview.embeddingIdentity.model} · {overview.embeddingIdentity.dimension} · {overview.embeddingIdentity.embeddingVersion}
              </span>
            </p>
          )}
        </div>
        <div className="grid grid-cols-2 gap-3 lg:grid-cols-6">
          <KPIStatCard label="Tài liệu" value={overview?.documentsTotal ?? null} icon={FileText} href="/admin/ai/documents" />
          <KPIStatCard label="Sẵn sàng" value={overview?.documentsReady ?? null} icon={FileText} />
          <KPIStatCard
            label="Thất bại"
            value={overview?.documentsFailed ?? null}
            icon={FileText}
            tone={(overview?.documentsFailed ?? 0) > 0 ? "danger" : "default"}
          />
          <KPIStatCard label="Đang xử lý" value={overview?.documentsProcessing ?? null} icon={FileText} />
          <KPIStatCard label="Chunks" value={overview?.totalChunks ?? null} icon={Layers} />
          <KPIStatCard label="Embeddings" value={overview?.totalEmbeddings ?? null} icon={Database} />
        </div>
      </section>

      {/* ---- Analytics ---- */}
      <section aria-labelledby="analytics-heading" className="space-y-3">
        <div className="flex items-center justify-between">
          <h2 id="analytics-heading" className="text-sm font-bold text-slate-900">
            Mức sử dụng AI
          </h2>
          <div role="group" aria-label="Khoảng thời gian" className="inline-flex rounded-lg border border-slate-200 bg-white p-0.5">
            {RANGES.map((r) => (
              <button
                key={r}
                type="button"
                aria-pressed={days === r}
                onClick={() => setDays(r)}
                className={cn(
                  "rounded-md px-3 py-1 text-xs font-medium transition-colors",
                  days === r ? "bg-indigo-600 text-white" : "text-slate-600 hover:bg-slate-100"
                )}
              >
                {r} ngày
              </button>
            ))}
          </div>
        </div>

        <div className="grid gap-4 lg:grid-cols-2">
          <LineChartCard
            title="Yêu cầu AI theo thời gian"
            description="Câu hỏi chat, bài luyện nói và lượt nói với AI Partner mỗi ngày (UTC)"
            data={analytics?.activity ?? []}
            series={[
              { key: "chatQuestions", label: "Chat bài học" },
              { key: "speakingSubmissions", label: "Luyện nói" },
              { key: "speakingPartnerTurns", label: "AI Partner" },
            ]}
            isLoading={analyticsLoading}
            error={analyticsError}
            isEmpty={!analyticsLoading && !hasActivity}
            emptyTitle="Chưa có yêu cầu AI trong khoảng này"
          />
          <BarChartCard
            title="Sử dụng theo tính năng"
            description={`Tổng trong ${days} ngày gần nhất`}
            data={featureBars}
            horizontal
            isLoading={analyticsLoading}
            error={analyticsError}
            isEmpty={!analyticsLoading && featureBars.every((f) => f.value === 0)}
          />
        </div>

        <div className="grid gap-4 md:grid-cols-3">
          <DonutChartCard
            title="Chấm bài nói: thành công / thất bại"
            description={`Trong ${days} ngày gần nhất`}
            data={outcomeSlices}
            isLoading={analyticsLoading}
            error={analyticsError}
            isEmpty={!analyticsLoading && outcomeSlices.length === 0}
          />
          <DonutChartCard
            title="Xử lý tài liệu RAG"
            description="Toàn bộ tài liệu"
            data={documentSlices}
            isLoading={analyticsLoading}
            error={analyticsError}
            isEmpty={!analyticsLoading && documentSlices.length === 0}
          />
          <section className="flex flex-col rounded-xl border border-slate-200 bg-white shadow-2xs">
            <header className="border-b border-slate-100 px-5 py-3.5">
              <h2 className="text-sm font-bold text-slate-900">Embedding theo model</h2>
              <p className="mt-0.5 text-xs text-slate-500">Số vector đã lưu cho từng danh tính embedding</p>
            </header>
            <div className="h-64 overflow-auto p-4">
              {analyticsLoading ? null : (analytics?.embeddingsByIdentity.length ?? 0) === 0 ? (
                <EmptyState title="Chưa có embedding" />
              ) : (
                <ul className="space-y-3">
                  {analytics?.embeddingsByIdentity.map((g) => (
                    <li key={`${g.provider}-${g.model}-${g.embeddingVersion}`} className="text-xs">
                      <p className="font-mono font-semibold text-slate-800">{g.model}</p>
                      <p className="text-slate-500">
                        {g.provider} · {g.embeddingVersion}
                      </p>
                      <p className="text-lg font-bold tabular-nums text-slate-900">{g.count}</p>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </section>
        </div>

        <div className="rounded-xl border border-dashed border-slate-300 bg-white p-4 text-xs text-slate-500">
          <p className="font-semibold text-slate-700">Chưa có số liệu</p>
          <p className="mt-1">
            Độ trễ phản hồi và tỷ lệ thành công theo từng yêu cầu AI chưa được lưu ở backend (chỉ có trong log ứng dụng),
            nên chưa thể vẽ biểu đồ. Tỷ lệ thành công/thất bại ở trên chỉ áp dụng cho bài chấm luyện nói và xử lý tài liệu.
            Giám sát GPU/RAM cũng chưa được hỗ trợ.
          </p>
        </div>
      </section>
    </AdminShell>
  );
}
