"use client";

import React, { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { useAuthStore } from "@/stores/useAuthStore";
import { adminService } from "@/services/admin.service";
import { AdminStats, AdminSupportRequest, AdminTimeSeries, AdminUser } from "@/types/admin";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import {
  BookOpen,
  CheckCircle2,
  Clock,
  GraduationCap,
  Layers,
  LifeBuoy,
  MessageSquare,
  ShieldCheck,
  Sparkles,
  UserCheck,
  UserPlus,
  Users,
} from "lucide-react";
import { AdminPageNotice, AdminShell } from "@/components/dashboard/AdminShell";
import { KPIStatCard } from "@/components/dashboard/KPIStatCard";
import { BarChartCard, DonutChartCard, LineChartCard } from "@/components/dashboard/charts";
import { ActivityTimeline } from "@/components/dashboard/ActivityTimeline";
import { EmptyState } from "@/components/dashboard/states";
import { accountStatusLabel, levelLabel, roleLabel } from "@/components/dashboard/labels";
import { cn } from "@/lib/utils";

const RANGES = [14, 30, 90] as const;

export default function AdminDashboardPage() {
  const { user, hydrate } = useAuthStore();
  const isAdmin = user?.role === "admin";

  const [isRoleReady, setIsRoleReady] = useState(false);
  const [stats, setStats] = useState<AdminStats | null>(null);
  const [statsError, setStatsError] = useState<string | null>(null);
  // Last finished time-series request, tagged with its range: "loading" is derived
  // (result.days !== days) so no effect has to set state synchronously.
  const [seriesResult, setSeriesResult] = useState<{
    days: number;
    data: AdminTimeSeries | null;
    error: string | null;
  } | null>(null);
  const [days, setDays] = useState<(typeof RANGES)[number]>(30);
  const [recentUsers, setRecentUsers] = useState<AdminUser[]>([]);
  const [supportRequests, setSupportRequests] = useState<AdminSupportRequest[]>([]);
  const [coreLoaded, setCoreLoaded] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [resolvingId, setResolvingId] = useState<string | null>(null);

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

  // Core data: failing one request must not blank the others.
  useEffect(() => {
    if (!isRoleReady || !isAdmin) return;
    let cancelled = false;
    Promise.allSettled([
      adminService.getStats(),
      adminService.listSupportRequests({ status: "open", pageSize: 10 }),
      adminService.listUsers({ pageSize: 6 }),
    ]).then(([statsRes, supportRes, usersRes]) => {
      if (cancelled) return;
      if (statsRes.status === "fulfilled") setStats(statsRes.value);
      else setStatsError(statsRes.reason instanceof Error ? statsRes.reason.message : "Không thể tải thống kê.");
      if (supportRes.status === "fulfilled") setSupportRequests(supportRes.value.items);
      if (usersRes.status === "fulfilled") setRecentUsers(usersRes.value.items);
      setCoreLoaded(true);
    });
    return () => {
      cancelled = true;
    };
  }, [isRoleReady, isAdmin]);

  useEffect(() => {
    if (!isRoleReady || !isAdmin) return;
    let cancelled = false;
    adminService
      .getTimeSeries(days)
      .then((data) => !cancelled && setSeriesResult({ days, data, error: null }))
      .catch(
        (err) =>
          !cancelled &&
          setSeriesResult({
            days,
            data: null,
            error: err instanceof Error ? err.message : "Không thể tải dữ liệu biểu đồ.",
          })
      );
    return () => {
      cancelled = true;
    };
  }, [isRoleReady, isAdmin, days]);

  const seriesLoading = seriesResult?.days !== days;
  const series = seriesLoading ? null : seriesResult.data;
  const seriesError = seriesLoading ? null : seriesResult.error;

  const handleResolve = async (id: string) => {
    setResolvingId(id);
    setActionError(null);
    try {
      await adminService.resolveSupportRequest(id);
      setSupportRequests((prev) => prev.filter((r) => r.id !== id));
      setStats((prev) =>
        prev ? { ...prev, openSupportRequests: Math.max(0, prev.openSupportRequests - 1) } : prev
      );
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "Không thể xử lý yêu cầu hỗ trợ.");
    } finally {
      setResolvingId(null);
    }
  };

  const growthData = useMemo(() => series?.userGrowth ?? [], [series]);
  const activityData = useMemo(() => series?.activity ?? [], [series]);
  const hasActivity = activityData.some(
    (p) => p.lessonCompletions + p.submissions + p.chatQuestions + p.speakingSessions > 0
  );
  const toSlices = (rows: { key: string; count: number }[] | undefined, label: (k: string) => string) =>
    (rows ?? []).map((r) => ({ name: label(r.key), value: r.count }));

  const isLoading = !isRoleReady || (isAdmin && !coreLoaded);
  if (isLoading) {
    return <AdminPageNotice>Đang tải...</AdminPageNotice>;
  }

  if (!isAdmin) {
    return (
      <AdminPageNotice>
        <h1 className="text-2xl font-bold text-slate-900">Trang này dành cho quản trị viên</h1>
        <p>Bạn không có quyền truy cập trang quản trị hệ thống.</p>
        <Link href="/courses" className="inline-block pt-2">
          <Button size="sm" className="bg-indigo-600 text-white hover:bg-indigo-700">
            Đến danh sách khóa học
          </Button>
        </Link>
      </AdminPageNotice>
    );
  }

  if (statsError && !stats) {
    return <AdminPageNotice><span className="text-red-600">{statsError}</span></AdminPageNotice>;
  }

  const kpis = stats
    ? [
        { label: "Tổng người dùng", value: stats.totalUsers, hint: `${stats.totalAdmins} quản trị viên`, icon: Users },
        { label: "Học viên", value: stats.totalStudents, icon: GraduationCap },
        { label: "Giảng viên", value: stats.totalTeachers, icon: ShieldCheck },
        { label: "Đang hoạt động", value: stats.activeUsers, hint: `${stats.inactiveUsers} bị vô hiệu hóa`, icon: UserCheck },
        {
          label: "Chờ kích hoạt",
          value: stats.pendingActivationUsers,
          hint: "Tài khoản mới đăng ký",
          icon: Clock,
          tone: stats.pendingActivationUsers > 0 ? ("warning" as const) : ("default" as const),
          href: "/admin/users?accountStatus=pending_activation",
        },
        { label: "Khóa học", value: stats.totalCourses, hint: `${stats.totalEnrollments} lượt đăng ký`, icon: BookOpen, href: "/teacher/courses" },
        { label: "Bài học", value: stats.totalLessons, icon: Layers },
        { label: "Phiên chat AI", value: stats.totalChatSessions, hint: `${stats.totalSpeakingSubmissions} bài luyện nói`, icon: MessageSquare, href: "/admin/ai" },
      ]
    : [];

  return (
    <AdminShell
      title="Tổng quan hệ thống"
      subtitle="Thống kê tài khoản, khóa học và hoạt động học tập từ dữ liệu thực của TLearn"
      actions={
        <>
          <Link href="/admin/ai">
            <Button size="sm" variant="outline" className="gap-1.5 text-xs">
              <Sparkles className="h-3.5 w-3.5" />
              AI Center
            </Button>
          </Link>
          <Link href="/admin/users">
            <Button size="sm" className="bg-indigo-600 text-xs text-white hover:bg-indigo-700">
              Quản lý tài khoản
            </Button>
          </Link>
        </>
      }
    >
      {statsError && (
        <div role="alert" className="rounded-xl border border-red-200 bg-red-50 p-3 text-xs text-red-700">
          {statsError}
        </div>
      )}
      {actionError && (
        <div role="alert" className="rounded-xl border border-red-200 bg-red-50 p-3 text-xs text-red-700">
          {actionError}
        </div>
      )}

      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        {kpis.map((k) => (
          <KPIStatCard key={k.label} {...k} />
        ))}
      </div>

      <div className="flex items-center justify-between">
        <h2 className="text-sm font-bold text-slate-900">Xu hướng</h2>
        <div role="group" aria-label="Khoảng thời gian" className="inline-flex rounded-lg border border-slate-200 bg-white p-0.5">
          {RANGES.map((r) => (
            <button
              key={r}
              type="button"
              onClick={() => setDays(r)}
              aria-pressed={days === r}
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
          title="Tăng trưởng người dùng"
          description={`Tổng số tài khoản tích lũy trong ${days} ngày gần nhất (UTC)`}
          variant="area"
          data={growthData}
          series={[{ key: "cumulativeUsers", label: "Tổng người dùng" }]}
          isLoading={seriesLoading}
          error={seriesError}
          isEmpty={!seriesLoading && growthData.length === 0}
        />
        <LineChartCard
          title="Hoạt động học tập"
          description="Số sự kiện mỗi ngày: hoàn thành bài, nộp bài, câu hỏi AI, phiên luyện nói"
          data={activityData}
          series={[
            { key: "lessonCompletions", label: "Hoàn thành bài" },
            { key: "submissions", label: "Nộp bài" },
            { key: "chatQuestions", label: "Câu hỏi AI" },
            { key: "speakingSessions", label: "Luyện nói" },
          ]}
          isLoading={seriesLoading}
          error={seriesError}
          isEmpty={!seriesLoading && !hasActivity}
          emptyTitle="Chưa có hoạt động trong khoảng này"
          emptyDescription="Thử chọn khoảng thời gian dài hơn."
        />
      </div>

      <div className="grid gap-4 md:grid-cols-3">
        <DonutChartCard
          title="Người dùng theo vai trò"
          data={toSlices(series?.roles, roleLabel)}
          isLoading={seriesLoading}
          error={seriesError}
          isEmpty={!seriesLoading && (series?.roles.length ?? 0) === 0}
        />
        <DonutChartCard
          title="Trạng thái kích hoạt"
          data={toSlices(series?.accountStatuses, accountStatusLabel)}
          isLoading={seriesLoading}
          error={seriesError}
          isEmpty={!seriesLoading && (series?.accountStatuses.length ?? 0) === 0}
        />
        <BarChartCard
          title="Khóa học theo cấp độ"
          description="Số khóa học ở mỗi cấp độ"
          data={toSlices(series?.courseLevels, levelLabel)}
          isLoading={seriesLoading}
          error={seriesError}
          isEmpty={!seriesLoading && (series?.courseLevels.length ?? 0) === 0}
        />
      </div>

      <div className="grid gap-4 lg:grid-cols-2">
        <section className="rounded-xl border border-slate-200 bg-white shadow-2xs">
          <header className="flex items-center justify-between border-b border-slate-100 px-5 py-3.5">
            <div>
              <h2 className="text-sm font-bold text-slate-900">Tài khoản đăng ký gần đây</h2>
              <p className="mt-0.5 text-xs text-slate-500">Lấy từ danh sách người dùng, không phải nhật ký quản trị</p>
            </div>
            <Link href="/admin/users" className="text-xs font-medium text-indigo-700 hover:underline">
              Xem tất cả
            </Link>
          </header>
          <div className="p-5">
            {recentUsers.length === 0 ? (
              <EmptyState title="Chưa có tài khoản nào" />
            ) : (
              <ActivityTimeline
                items={recentUsers.map((u) => ({
                  id: u.id,
                  icon: UserPlus,
                  title: (
                    <>
                      <span className="font-semibold">{u.fullName}</span> <span className="text-slate-500">({u.email})</span>
                    </>
                  ),
                  meta: `${roleLabel(u.role)} · ${accountStatusLabel(u.accountStatus)}`,
                  at: u.createdAt,
                }))}
              />
            )}
          </div>
        </section>

        <section className="rounded-xl border border-slate-200 bg-white shadow-2xs">
          <header className="flex items-center justify-between border-b border-slate-100 px-5 py-3.5">
            <div className="flex items-center gap-2">
              <LifeBuoy className="h-4 w-4 text-amber-600" />
              <h2 className="text-sm font-bold text-slate-900">Yêu cầu hỗ trợ đang chờ</h2>
            </div>
            <Badge variant="warning" className="text-xs">
              {stats?.openSupportRequests ?? 0} đang mở
            </Badge>
          </header>
          {supportRequests.length === 0 ? (
            <div className="p-5">
              <EmptyState title="Không có yêu cầu hỗ trợ nào đang mở" />
            </div>
          ) : (
            <ul className="divide-y divide-slate-100">
              {supportRequests.map((req) => (
                <li key={req.id} className="flex items-start justify-between gap-3 px-5 py-3.5">
                  <div className="min-w-0 space-y-0.5">
                    <p className="truncate text-xs text-slate-500">
                      <span className="font-semibold text-slate-800">{req.userFullName}</span>{req.userEmail ? ` · ${req.userEmail}` : ""}
                      {req.lessonTitle && <> · Bài học: {req.lessonTitle}</>}
                    </p>
                    <p className="text-sm text-slate-700">{req.message}</p>
                    <p className="text-xs text-slate-400">{new Date(req.createdAt).toLocaleString("vi-VN")}</p>
                  </div>
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={resolvingId === req.id}
                    onClick={() => handleResolve(req.id)}
                    className="shrink-0 gap-1.5 text-xs"
                  >
                    <CheckCircle2 className="h-3.5 w-3.5" />
                    {resolvingId === req.id ? "Đang xử lý..." : "Đã xử lý"}
                  </Button>
                </li>
              ))}
            </ul>
          )}
        </section>
      </div>
    </AdminShell>
  );
}
