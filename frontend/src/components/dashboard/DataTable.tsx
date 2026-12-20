import type { ReactNode } from "react";
import { cn } from "@/lib/utils";
import { EmptyState, ErrorState, LoadingState } from "./states";

export interface Column<T> {
  key: string;
  header: string;
  render: (row: T) => ReactNode;
  className?: string;
  /** hide this column below the given breakpoint to keep the table readable on small screens */
  hideBelow?: "sm" | "md" | "lg";
  align?: "left" | "right";
}

const HIDE: Record<NonNullable<Column<unknown>["hideBelow"]>, string> = {
  sm: "hidden sm:table-cell",
  md: "hidden md:table-cell",
  lg: "hidden lg:table-cell",
};

interface DataTableProps<T> {
  columns: Column<T>[];
  rows: T[];
  rowKey: (row: T) => string;
  isLoading?: boolean;
  error?: string | null;
  emptyTitle?: string;
  emptyDescription?: string;
  className?: string;
  /** Tailwind min-width for the <table>; below it the wrapper scrolls horizontally (never the page). */
  minWidthClass?: string;
  /** Keep the header visible while the wrapper scrolls vertically (set `maxHeightClass` too). */
  stickyHeader?: boolean;
  maxHeightClass?: string;
  /** Use table-fixed so per-column width classes are honoured exactly. */
  fixedLayout?: boolean;
}

export function DataTable<T>({
  columns,
  rows,
  rowKey,
  isLoading,
  error,
  emptyTitle,
  emptyDescription,
  className,
  minWidthClass = "min-w-[32rem]",
  stickyHeader,
  maxHeightClass,
  fixedLayout,
}: DataTableProps<T>) {
  if (isLoading) return <LoadingState className="py-12" />;
  if (error) return <ErrorState message={error} className="py-12" />;
  if (rows.length === 0) return <EmptyState title={emptyTitle} description={emptyDescription} className="py-12" />;

  return (
    <div className={cn("max-w-full overflow-x-auto", stickyHeader && "overflow-y-auto", maxHeightClass, className)}>
      <table className={cn("w-full text-left text-sm", minWidthClass, fixedLayout && "table-fixed")}>
        <thead className={cn(stickyHeader && "sticky top-0 z-10")}>
          <tr className="border-b border-slate-200 bg-slate-50 text-xs uppercase tracking-wide text-slate-500">
            {columns.map((c) => (
              <th
                key={c.key}
                scope="col"
                className={cn(
                  "px-4 py-2.5 font-semibold",
                  c.align === "right" && "text-right",
                  c.hideBelow && HIDE[c.hideBelow],
                  c.className
                )}
              >
                {c.header}
              </th>
            ))}
          </tr>
        </thead>
        <tbody className="divide-y divide-slate-100">
          {rows.map((row) => (
            <tr key={rowKey(row)} className="transition-colors hover:bg-slate-50/60">
              {columns.map((c) => (
                <td
                  key={c.key}
                  className={cn(
                    "px-4 py-3 align-middle text-slate-700",
                    c.align === "right" && "text-right",
                    c.hideBelow && HIDE[c.hideBelow],
                    c.className
                  )}
                >
                  {c.render(row)}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
