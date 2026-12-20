import type { ReactNode } from "react";
import { cn } from "@/lib/utils";
import { EmptyState, ErrorState, LoadingState } from "./states";

export interface ChartCardState {
  isLoading?: boolean;
  error?: string | null;
  isEmpty?: boolean;
  emptyTitle?: string;
  emptyDescription?: string;
}

interface ChartCardProps extends ChartCardState {
  title: string;
  description?: string;
  action?: ReactNode;
  className?: string;
  heightClass?: string;
  children: ReactNode;
}

/** Card frame shared by every chart: title, loading / error / empty handling, fixed plot height. */
export function ChartCard({
  title,
  description,
  action,
  isLoading,
  error,
  isEmpty,
  emptyTitle,
  emptyDescription,
  className,
  heightClass = "h-64",
  children,
}: ChartCardProps) {
  return (
    <section className={cn("flex flex-col rounded-xl border border-slate-200 bg-white shadow-2xs", className)}>
      <header className="flex items-start justify-between gap-3 border-b border-slate-100 px-5 py-3.5">
        <div className="min-w-0">
          <h2 className="truncate text-sm font-bold text-slate-900">{title}</h2>
          {description && <p className="mt-0.5 text-xs text-slate-500">{description}</p>}
        </div>
        {action}
      </header>
      <div className={cn("px-3 py-4 sm:px-5", heightClass)}>
        {isLoading ? (
          <LoadingState />
        ) : error ? (
          <ErrorState message={error} />
        ) : isEmpty ? (
          <EmptyState title={emptyTitle} description={emptyDescription} />
        ) : (
          children
        )}
      </div>
    </section>
  );
}
