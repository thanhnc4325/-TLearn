"use client";

import React, { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useAuthStore } from "@/stores/useAuthStore";
import { coursesService } from "@/services/courses.service";
import { Course, CourseLevel } from "@/types/course";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Input } from "@/components/ui/input";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogDescription,
  DialogFooter,
} from "@/components/ui/dialog";
import { Plus, BookOpen, Users, Settings, Layers, Search } from "lucide-react";
import { Footer } from "@/components/layout/Footer";
import { AdminShell } from "@/components/dashboard/AdminShell";
import { DataTable, type Column } from "@/components/dashboard/DataTable";
import { KPIStatCard } from "@/components/dashboard/KPIStatCard";
import { BarChartCard } from "@/components/dashboard/charts";
import { levelLabel } from "@/components/dashboard/labels";

const SELECT_CLASS =
  "h-9 w-full rounded-md border border-slate-200 bg-white px-2.5 text-xs shadow-sm focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-indigo-500";

export default function TeacherCoursesPage() {
  const router = useRouter();
  const { user, hydrate } = useAuthStore();
  const isTeacherOrAdmin = user?.role === "teacher" || user?.role === "admin";

  const [isRoleReady, setIsRoleReady] = useState(false);
  const [courses, setCourses] = useState<Course[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [isCreateOpen, setIsCreateOpen] = useState(false);
  const [newTitle, setNewTitle] = useState("");
  const [newDescription, setNewDescription] = useState("");
  const [newLevel, setNewLevel] = useState<CourseLevel>("beginner");
  const [isCreating, setIsCreating] = useState(false);
  const [createError, setCreateError] = useState<string | null>(null);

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

  const fetchCourses = () => {
    coursesService
      .getCourses()
      .then((result) => {
        setError(null);
        setCourses(result);
      })
      .catch((err) => setError(err instanceof Error ? err.message : "Không thể tải danh sách khóa học."))
      .finally(() => setIsLoading(false));
  };

  useEffect(() => {
    if (!isRoleReady) return;
    // ACCOUNT_ACTIVATION_IMPLEMENTATION_REPORT.md -- a pending Teacher would
    // see this page's course list fine (GET /courses is public) but every
    // create/manage action on it 403s; redirect rather than show a
    // seemingly-usable management page.
    if (user?.accountStatus === "pending_activation") {
      router.replace("/pending-activation");
      return;
    }
    if (!isTeacherOrAdmin) return;
    fetchCourses();
  }, [isRoleReady, isTeacherOrAdmin, user, router]);

  const myCourses = useMemo(
    () => (user?.role === "admin" ? courses : courses.filter((c) => c.teacherId === user?.id)),
    [courses, user?.id, user?.role]
  );

  const [search, setSearch] = useState("");
  const [levelFilter, setLevelFilter] = useState<CourseLevel | "">("");
  const [teacherFilter, setTeacherFilter] = useState("");

  const filteredCourses = useMemo(() => {
    const q = search.trim().toLowerCase();
    return myCourses.filter(
      (c) =>
        (!levelFilter || c.level === levelFilter) &&
        (!teacherFilter || c.teacherId === teacherFilter) &&
        (!q || c.title.toLowerCase().includes(q) || c.teacherName.toLowerCase().includes(q))
    );
  }, [myCourses, search, levelFilter, teacherFilter]);

  const totals = useMemo(
    () => ({
      lessons: myCourses.reduce((n, c) => n + c.totalLessons, 0),
      students: myCourses.reduce((n, c) => n + c.enrolledStudentsCount, 0),
    }),
    [myCourses]
  );

  const levelData = useMemo(() => {
    const counts = new Map<string, number>();
    for (const c of myCourses) counts.set(c.level, (counts.get(c.level) ?? 0) + 1);
    return [...counts.entries()].map(([k, v]) => ({ name: levelLabel(k), value: v }));
  }, [myCourses]);

  const studentsData = useMemo(
    () =>
      [...myCourses]
        .sort((a, b) => b.enrolledStudentsCount - a.enrolledStudentsCount)
        .slice(0, 6)
        .map((c) => ({
          name: c.title.length > 18 ? c.title.slice(0, 17) + "…" : c.title,
          value: c.enrolledStudentsCount,
        })),
    [myCourses]
  );

  const teacherOptions = useMemo(
    () => [...new Map(myCourses.map((c) => [c.teacherId, c.teacherName] as const)).entries()],
    [myCourses]
  );

  const handleCreateCourse = async (e: React.FormEvent) => {
    e.preventDefault();
    setIsCreating(true);
    setCreateError(null);
    try {
      const created = await coursesService.createCourse({
        title: newTitle,
        description: newDescription,
        level: newLevel,
      });
      setIsCreateOpen(false);
      setNewTitle("");
      setNewDescription("");
      setNewLevel("beginner");
      setCourses((prev) => [created, ...prev]);
    } catch (err) {
      setCreateError(err instanceof Error ? err.message : "Không thể tạo khóa học.");
    } finally {
      setIsCreating(false);
    }
  };

  if (!isRoleReady || (isTeacherOrAdmin && isLoading && !error)) {
    return (
      <div className="flex flex-col min-h-screen">
        <div className="flex-1 bg-slate-50 py-16 text-center text-sm text-slate-500">Đang tải...</div>
        <Footer />
      </div>
    );
  }

  if (!isTeacherOrAdmin) {
    return (
      <div className="flex flex-col min-h-screen">
        <div className="flex-1 bg-slate-50 py-16">
          <div className="mx-auto max-w-lg px-4 text-center space-y-4">
            <h1 className="text-2xl font-bold text-slate-900">Trang này dành cho giảng viên</h1>
            <Link href="/courses" className="inline-block pt-2">
              <Button size="sm" className="bg-indigo-600 hover:bg-indigo-700 text-white">
                Đến danh sách khóa học
              </Button>
            </Link>
          </div>
        </div>
        <Footer />
      </div>
    );
  }

  const isAdminView = user?.role === "admin";
  const title = isAdminView ? "Quản lý khóa học" : "Khóa học của tôi";
  const subtitle = isAdminView
    ? "Xem và quản lý toàn bộ khóa học trên hệ thống"
    : "Quản lý khóa học, bài học và slide bài giảng";
  const createButton = (
    <Button
      size="sm"
      className="gap-1.5 bg-indigo-600 text-xs text-white hover:bg-indigo-700"
      onClick={() => setIsCreateOpen(true)}
    >
      <Plus className="h-3.5 w-3.5" />
      Tạo khóa học mới
    </Button>
  );

  const columns: Column<Course>[] = [
    {
      key: "title",
      header: "Khóa học",
      render: (c) => (
        <div className="min-w-0">
          <p className="truncate font-semibold text-slate-900" title={c.title}>
            {c.title}
          </p>
          <p className="line-clamp-1 text-xs text-slate-500">{c.description || "Chưa có mô tả"}</p>
        </div>
      ),
    },
    {
      key: "teacher",
      header: "Giảng viên",
      hideBelow: "md",
      render: (c) => <span className="whitespace-nowrap text-xs">{c.teacherName}</span>,
    },
    {
      key: "level",
      header: "Cấp độ",
      render: (c) => (
        <Badge
          variant={c.level === "advanced" ? "destructive" : c.level === "intermediate" ? "default" : "secondary"}
          className="text-xs"
        >
          {levelLabel(c.level)}
        </Badge>
      ),
    },
    {
      key: "lessons",
      header: "Bài học",
      align: "right",
      render: (c) => <span className="tabular-nums">{c.totalLessons}</span>,
    },
    {
      key: "students",
      header: "Học viên",
      align: "right",
      render: (c) => <span className="tabular-nums">{c.enrolledStudentsCount}</span>,
    },
    {
      key: "duration",
      header: "Thời lượng",
      align: "right",
      hideBelow: "lg",
      render: (c) => <span className="whitespace-nowrap text-xs tabular-nums">{c.durationHours} giờ</span>,
    },
    {
      key: "created",
      header: "Ngày tạo",
      hideBelow: "lg",
      render: (c) => (
        <time dateTime={c.createdAt} className="whitespace-nowrap text-xs text-slate-500">
          {new Date(c.createdAt).toLocaleDateString("vi-VN")}
        </time>
      ),
    },
    {
      key: "actions",
      header: "Thao tác",
      align: "right",
      render: (c) => (
        <Link href={`/teacher/courses/${c.id}`}>
          <Button size="sm" variant="outline" className="h-7 gap-1.5 whitespace-nowrap text-xs">
            <Settings className="h-3.5 w-3.5" />
            Quản lý
          </Button>
        </Link>
      ),
    },
  ];

  const body = (
    <>
      {error && (
        <div role="alert" className="rounded-xl border border-red-200 bg-red-50 p-3 text-xs text-red-700">
          {error}
        </div>
      )}

      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <KPIStatCard label="Khóa học" value={myCourses.length} icon={BookOpen} />
        <KPIStatCard label="Tổng bài học" value={totals.lessons} icon={Layers} />
        <KPIStatCard label="Lượt đăng ký" value={totals.students} hint="Cộng dồn theo từng khóa" icon={Users} />
        <KPIStatCard
          label="Bình quân học viên / khóa"
          value={myCourses.length ? (totals.students / myCourses.length).toFixed(1) : null}
          icon={Users}
        />
      </div>

      {myCourses.length > 0 && (
        <div className="grid gap-4 md:grid-cols-2">
          <BarChartCard
            title="Khóa học theo cấp độ"
            data={levelData}
            isEmpty={levelData.length === 0}
            heightClass="h-52"
          />
          <BarChartCard
            title="Học viên theo khóa học"
            description="Tối đa 6 khóa có nhiều học viên nhất"
            data={studentsData}
            isEmpty={studentsData.length === 0}
            heightClass="h-52"
          />
        </div>
      )}

      <div className="flex flex-wrap items-center gap-2 rounded-xl border border-slate-200 bg-white p-3">
        <div className="relative min-w-[200px] flex-1">
          <Search className="absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-400" />
          <Input
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Tìm theo tên khóa học hoặc giảng viên..."
            aria-label="Tìm kiếm khóa học"
            className="h-9 pl-8"
          />
        </div>
        <select
          aria-label="Lọc theo cấp độ"
          className={`${SELECT_CLASS} !w-auto`}
          value={levelFilter}
          onChange={(e) => setLevelFilter(e.target.value as CourseLevel | "")}
        >
          <option value="">Tất cả cấp độ</option>
          <option value="beginner">Cơ bản</option>
          <option value="intermediate">Trung cấp</option>
          <option value="advanced">Nâng cao</option>
        </select>
        {isAdminView && teacherOptions.length > 1 && (
          <select
            aria-label="Lọc theo giảng viên"
            className={`${SELECT_CLASS} !w-auto`}
            value={teacherFilter}
            onChange={(e) => setTeacherFilter(e.target.value)}
          >
            <option value="">Tất cả giảng viên</option>
            {teacherOptions.map(([id, name]) => (
              <option key={id} value={id}>
                {name}
              </option>
            ))}
          </select>
        )}
      </div>

      <div className="overflow-hidden rounded-xl border border-slate-200 bg-white shadow-2xs">
        <DataTable
          columns={columns}
          rows={filteredCourses}
          rowKey={(c) => c.id}
          emptyTitle={
            myCourses.length === 0
              ? isAdminView
                ? "Hệ thống chưa có khóa học nào"
                : "Bạn chưa có khóa học nào"
              : "Không có khóa học khớp bộ lọc"
          }
          emptyDescription={myCourses.length === 0 && !isAdminView ? "Hãy tạo khóa học đầu tiên." : undefined}
        />
      </div>
      <p className="text-xs text-slate-400">
        Hệ thống hiện chưa lưu trạng thái khóa học (nháp / xuất bản) nên chưa thể lọc hoặc hiển thị theo trạng thái.
      </p>
    </>
  );

  return (
    <>
      {isAdminView ? (
        <AdminShell title={title} subtitle={subtitle} actions={createButton}>
          {body}
        </AdminShell>
      ) : (
        <div className="flex min-h-screen flex-col">
          <div className="flex-1 bg-slate-50 py-8">
            <div className="mx-auto max-w-7xl space-y-6 px-4 sm:px-6 lg:px-8">
              <div className="flex flex-col justify-between gap-3 sm:flex-row sm:items-end">
                <div>
                  <h1 className="text-2xl font-bold tracking-tight text-slate-900">{title}</h1>
                  <p className="mt-1 text-sm text-slate-500">{subtitle}</p>
                </div>
                <div className="flex flex-wrap gap-2">
                  <Link href="/teacher/training-data" className="inline-flex h-9 items-center rounded-lg border border-slate-200 bg-white px-4 text-sm font-semibold text-slate-700 shadow-sm hover:bg-slate-50">
                    Dữ liệu huấn luyện
                  </Link>
                  {createButton}
                </div>
              </div>
              {body}
            </div>
          </div>
          <Footer />
        </div>
      )}

      <Dialog open={isCreateOpen} onOpenChange={setIsCreateOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Tạo khóa học mới</DialogTitle>
            <DialogDescription>Khóa học mới sẽ thuộc quyền quản lý của bạn.</DialogDescription>
          </DialogHeader>
          <form onSubmit={handleCreateCourse} className="space-y-3 py-2">
            <div className="space-y-1">
              <label className="text-xs font-semibold text-slate-700">Tên khóa học</label>
              <Input value={newTitle} onChange={(e) => setNewTitle(e.target.value)} required />
            </div>
            <div className="space-y-1">
              <label className="text-xs font-semibold text-slate-700">Mô tả</label>
              <textarea
                value={newDescription}
                onChange={(e) => setNewDescription(e.target.value)}
                className="w-full rounded-md border border-slate-200 p-2.5 text-xs min-h-[80px] focus:border-indigo-500 focus:outline-none"
              />
            </div>
            <div className="space-y-1">
              <label className="text-xs font-semibold text-slate-700">Cấp độ</label>
              <select className={SELECT_CLASS} value={newLevel} onChange={(e) => setNewLevel(e.target.value as CourseLevel)}>
                <option value="beginner">Cơ bản</option>
                <option value="intermediate">Trung cấp</option>
                <option value="advanced">Nâng cao</option>
              </select>
            </div>
            {createError && <p className="text-xs text-red-600">{createError}</p>}
            <DialogFooter>
              <Button type="button" variant="outline" size="sm" onClick={() => setIsCreateOpen(false)}>
                Hủy
              </Button>
              <Button type="submit" size="sm" disabled={isCreating}>
                {isCreating ? "Đang tạo..." : "Tạo khóa học"}
              </Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>
    </>
  );
}
