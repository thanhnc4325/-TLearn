import type { LucideIcon } from "lucide-react";
import type { ReactNode } from "react";

export interface TimelineItem {
  id: string;
  icon: LucideIcon;
  title: ReactNode;
  meta?: string;
  /** ISO timestamp */
  at: string;
}

export function ActivityTimeline({ items }: { items: TimelineItem[] }) {
  return (
    <ol className="relative space-y-4 border-l border-slate-200 pl-5">
      {items.map(({ id, icon: Icon, title, meta, at }) => (
        <li key={id} className="relative">
          <span className="absolute -left-[31px] flex h-6 w-6 items-center justify-center rounded-full border border-slate-200 bg-white">
            <Icon className="h-3 w-3 text-indigo-600" />
          </span>
          <p className="text-sm text-slate-800">{title}</p>
          <p className="text-xs text-slate-400">
            {meta && <>{meta} · </>}
            {new Date(at).toLocaleString("vi-VN")}
          </p>
        </li>
      ))}
    </ol>
  );
}
