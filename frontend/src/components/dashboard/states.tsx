import { AlertTriangle, Inbox, Loader2 } from "lucide-react";
import type { ReactNode } from "react";
import { cn } from "@/lib/utils";

export function LoadingState({ label = "Đang tải...", className }: { label?: string; className?: string }) {
  return (
    <div
      role="status"
      aria-live="polite"
      className={cn("flex h-full min-h-40 items-center justify-center gap-2 text-sm text-slate-500", className)}
    >
      <Loader2 className="h-4 w-4 animate-spin" />
      {label}
    </div>
  );
}

export function EmptyState({
  title = "Chưa có dữ liệu",
  description,
  className,
}: {
  title?: string;
  description?: string;
  className?: string;
}) {
  return (
    <div className={cn("flex h-full min-h-40 flex-col items-center justify-center gap-1 text-center", className)}>
      <Inbox className="h-5 w-5 text-slate-400" />
      <p className="text-sm font-medium text-slate-600">{title}</p>
      {description && <p className="max-w-xs text-xs text-slate-400">{description}</p>}
    </div>
  );
}

export function ErrorState({
  message,
  action,
  className,
}: {
  message: string;
  action?: ReactNode;
  className?: string;
}) {
  return (
    <div
      role="alert"
      className={cn("flex h-full min-h-40 flex-col items-center justify-center gap-2 text-center", className)}
    >
      <AlertTriangle className="h-5 w-5 text-red-500" />
      <p className="max-w-sm text-xs text-red-700">{message}</p>
      {action}
    </div>
  );
}
