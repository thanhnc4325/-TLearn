"use client";

import { useEffect, useState, type ReactNode } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { AdminShell } from "@/components/dashboard/AdminShell";
import { LoadingState } from "@/components/dashboard/states";
import { useAuthStore } from "@/stores/useAuthStore";
import { cn } from "@/lib/utils";
import { Notice } from "./common";

const SECTIONS = [
  { href: "/admin/ai/training-data", label: "Tổng quan", exact: true },
  { href: "/admin/ai/training-data/student", label: "Dữ liệu học viên" },
  { href: "/admin/ai/training-data/teacher", label: "Dữ liệu giáo viên" },
  { href: "/admin/ai/training-data/external", label: "Import bộ dữ liệu ngoài" },
  { href: "/admin/ai/training-data/approved", label: "Dữ liệu đã duyệt" },
  { href: "/admin/ai/training-data/datasets", label: "Phiên bản dataset" },
  { href: "/admin/ai/training-data/synthetic-gold", label: "Nhãn dữ liệu tổng hợp" },
  { href: "/admin/ai/training-data/consent-policy", label: "Chính sách consent" },
  { href: "/admin/ai/training-data/consent-status", label: "Trạng thái tham gia & chẩn đoán" },
  { href: "/admin/ai/training-data/gold-criteria", label: "Tiêu chí đồng thuận" },
];

/** Admin Training Data Workspace frame: the shared admin shell + section tabs. Role gating here is UX only; the backend enforces it. */
export function AdminTrainingFrame({ title, subtitle, actions, children }: { title: string; subtitle?: string; actions?: ReactNode; children: ReactNode }) {
  const pathname = usePathname() ?? "";
  const { user, hydrate } = useAuthStore();
  const [ready, setReady] = useState(false);
  useEffect(() => {
    let cancelled = false;
    hydrate().finally(() => !cancelled && setReady(true));
    return () => {
      cancelled = true;
    };
  }, [hydrate]);

  return (
    <AdminShell title={title} subtitle={subtitle} actions={actions}>
      <nav aria-label="Dữ liệu huấn luyện" className="flex w-full min-w-0 max-w-full gap-1 overflow-x-auto rounded-lg border border-slate-200 bg-white p-1">
        {SECTIONS.map((s) => {
          const active = s.exact ? pathname === s.href : pathname.startsWith(s.href);
          return (
            <Link
              key={s.href}
              href={s.href}
              aria-current={active ? "page" : undefined}
              className={cn(
                "whitespace-nowrap rounded-md px-3 py-1.5 text-xs font-medium transition-colors",
                active ? "bg-indigo-50 text-indigo-700" : "text-slate-500 hover:bg-slate-100 hover:text-slate-800"
              )}
            >
              {s.label}
            </Link>
          );
        })}
      </nav>
      {!ready ? (
        <LoadingState className="py-12" />
      ) : user?.role !== "admin" ? (
        <Notice kind="error">Khu vực này chỉ dành cho Quản trị viên.</Notice>
      ) : (
        children
      )}
    </AdminShell>
  );
}
