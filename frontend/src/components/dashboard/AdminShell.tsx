"use client";

import type { ReactNode } from "react";
import { cn } from "@/lib/utils";
import { Footer } from "@/components/layout/Footer";

// The admin section links (Tổng quan / Người dùng / Quản lý khóa học / Model AI) live in the primary Navbar.
// The AI module links (AI Center … Giới hạn AI) are rendered only inside the Model AI section, by
// app/admin/ai/layout.tsx (ModelAiNav). This shell therefore carries no navigation of its own.

interface AdminShellProps {
  title: string;
  subtitle?: string;
  actions?: ReactNode;
  /**
   * Opt-in. Title block and actions share a row only from `xl` (1280px) up; below that the
   * actions sit under the title at full width and lay themselves out (the caller decides how).
   * Default (false) keeps the original header used by every other admin page.
   */
  responsiveHeader?: boolean;
  children: ReactNode;
}

/** Shared admin page frame: page header + consistent width/spacing. */
export function AdminShell({ title, subtitle, actions, responsiveHeader = false, children }: AdminShellProps) {
  return (
    <div className="flex min-h-screen flex-col">
      <div className="flex-1 bg-slate-50">
        <div className="mx-auto max-w-7xl space-y-6 px-4 py-6 sm:px-6 lg:px-8">
          <div
            className={
              responsiveHeader
                ? "flex flex-col gap-3 xl:flex-row xl:items-center xl:justify-between"
                : "flex flex-col justify-between gap-3 sm:flex-row sm:items-end"
            }
          >
            <div className={responsiveHeader ? "min-w-0" : undefined}>
              <h1 className="text-2xl font-bold tracking-tight text-slate-900">{title}</h1>
              {subtitle && (
                <p className={cn("mt-1 text-sm text-slate-500", responsiveHeader && "text-balance")}>
                  {subtitle}
                </p>
              )}
            </div>
            {actions && (
              <div className={responsiveHeader ? "w-full xl:w-auto xl:shrink-0" : "flex flex-wrap gap-2"}>
                {actions}
              </div>
            )}
          </div>
          {children}
        </div>
      </div>
      <Footer />
    </div>
  );
}

/** Replaces the page body while auth/role is still resolving or the role is wrong. */
export function AdminPageNotice({ children }: { children: ReactNode }) {
  return (
    <div className="flex min-h-screen flex-col">
      <div className="flex-1 bg-slate-50 py-16">
        <div className="mx-auto max-w-lg space-y-4 px-4 text-center text-sm text-slate-500">{children}</div>
      </div>
      <Footer />
    </div>
  );
}
