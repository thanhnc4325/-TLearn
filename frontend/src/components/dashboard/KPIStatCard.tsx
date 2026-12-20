import Link from "next/link";
import type { LucideIcon } from "lucide-react";
import { cn } from "@/lib/utils";

interface KPIStatCardProps {
  label: string;
  /** Pass `null` when the value is unavailable -- renders an em dash, never a fake 0. */
  value: number | string | null;
  hint?: string;
  icon: LucideIcon;
  href?: string;
  tone?: "default" | "warning" | "danger";
}

const TONE: Record<NonNullable<KPIStatCardProps["tone"]>, string> = {
  default: "bg-indigo-50 text-indigo-700",
  warning: "bg-amber-50 text-amber-700",
  danger: "bg-red-50 text-red-700",
};

export function KPIStatCard({ label, value, hint, icon: Icon, href, tone = "default" }: KPIStatCardProps) {
  const body = (
    <div className="flex h-full items-start justify-between gap-3 rounded-xl border border-slate-200 bg-white p-4 shadow-2xs">
      <div className="min-w-0">
        <p className="truncate text-xs font-medium text-slate-500">{label}</p>
        <p className="mt-1 text-2xl font-bold tabular-nums text-slate-900">{value ?? "—"}</p>
        {hint && <p className="mt-0.5 truncate text-xs text-slate-400">{hint}</p>}
      </div>
      <span className={cn("flex h-9 w-9 shrink-0 items-center justify-center rounded-lg", TONE[tone])}>
        <Icon className="h-4 w-4" />
      </span>
    </div>
  );
  return href ? (
    <Link href={href} className="block rounded-xl transition-shadow hover:shadow-sm focus-visible:outline-2 focus-visible:outline-indigo-600">
      {body}
    </Link>
  ) : (
    body
  );
}
