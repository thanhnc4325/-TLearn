"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { MODEL_AI_NAV } from "@/lib/admin-nav";
import { cn } from "@/lib/utils";

/** Secondary navigation of the Model AI section. Rendered once by app/admin/ai/layout.tsx, never by individual pages. */
export function ModelAiNav() {
  const pathname = usePathname() ?? "";
  return (
    <div className="border-b border-slate-200 bg-white">
      <div className="mx-auto flex max-w-7xl items-center gap-4 px-4 sm:px-6 lg:px-8">
        <span className="hidden shrink-0 text-xs font-semibold uppercase tracking-wider text-slate-400 sm:block">Model AI</span>
        <nav aria-label="Model AI" className="flex min-w-0 gap-1 overflow-x-auto">
          {MODEL_AI_NAV.map((item) => {
            const active = item.match(pathname);
            return (
              <Link
                key={item.href}
                href={item.href}
                aria-current={active ? "page" : undefined}
                className={cn(
                  "whitespace-nowrap border-b-2 px-3 py-3 text-sm font-medium transition-colors",
                  active ? "border-indigo-600 text-indigo-700" : "border-transparent text-slate-500 hover:text-slate-800"
                )}
              >
                {item.label}
              </Link>
            );
          })}
        </nav>
      </div>
    </div>
  );
}
