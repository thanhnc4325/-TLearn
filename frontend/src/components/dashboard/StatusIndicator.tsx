import { cn } from "@/lib/utils";

export type IndicatorStatus = "ok" | "error" | "warning" | "unknown";

const DOT: Record<IndicatorStatus, string> = {
  ok: "bg-emerald-500",
  error: "bg-red-500",
  warning: "bg-amber-500",
  unknown: "bg-slate-400",
};
const TEXT: Record<IndicatorStatus, string> = {
  ok: "text-emerald-700",
  error: "text-red-700",
  warning: "text-amber-700",
  unknown: "text-slate-500",
};

/** `unknown` is a first-class state: use it when a check could not run, never `ok`/`error` by guess. */
export function StatusIndicator({
  status,
  label,
  className,
}: {
  status: IndicatorStatus;
  label: string;
  className?: string;
}) {
  return (
    <span className={cn("inline-flex items-center gap-1.5 text-xs font-semibold", TEXT[status], className)}>
      <span aria-hidden className={cn("h-2 w-2 rounded-full", DOT[status])} />
      {label}
    </span>
  );
}
