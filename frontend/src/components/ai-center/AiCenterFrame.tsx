"use client";

import { useCallback, useEffect, useState, type FormEvent, type ReactNode } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { Lock } from "lucide-react";
import { AdminShell } from "@/components/dashboard/AdminShell";
import { ErrorState, LoadingState } from "@/components/dashboard/states";
import { Notice, errMsg } from "@/components/training-data/common";
import { Badge } from "@/components/ui/badge";
import { isCenterDisabled, newIdempotencyKey } from "@/services/ai-center.service";
import { useAuthStore } from "@/stores/useAuthStore";
import { cn } from "@/lib/utils";

const SECTIONS = [
  { href: "/admin/ai/center", label: "Tổng quan", exact: true },
  { href: "/admin/ai/center/datasets", label: "Dataset" },
  { href: "/admin/ai/center/training", label: "Training jobs" },
  { href: "/admin/ai/center/evaluations", label: "Evaluation" },
  { href: "/admin/ai/center/compare", label: "So sánh model" },
  { href: "/admin/ai/center/models", label: "Model registry & duyệt" },
  { href: "/admin/ai/center/serving", label: "Serving" },
  { href: "/admin/ai/center/runs", label: "Speaking runs" },
  { href: "/admin/ai/center/health", label: "Sức khỏe" },
  { href: "/admin/ai/center/governance", label: "Governance" },
  { href: "/admin/ai/center/audit", label: "Nhật ký" },
];

/** AI Center frame: shared admin shell + section tabs. Role gating here is UX only; every route is Admin-only in the backend. */
export function AiCenterFrame({ title, subtitle, actions, children }: { title: string; subtitle?: string; actions?: ReactNode; children: ReactNode }) {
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
      <nav aria-label="AI Center" className="flex w-full min-w-0 max-w-full gap-1 overflow-x-auto rounded-lg border border-slate-200 bg-white p-1">
        {SECTIONS.map((s) => {
          const active = s.exact ? pathname === s.href : pathname.startsWith(s.href);
          return (
            <Link
              key={s.href}
              href={s.href}
              aria-current={active ? "page" : undefined}
              className={cn(
                "whitespace-nowrap rounded-md px-3 py-1.5 text-xs font-medium transition-colors",
                active ? "bg-indigo-50 text-indigo-700" : "text-slate-500 hover:bg-slate-100 hover:text-slate-800",
              )}
            >
              {s.label}
            </Link>
          );
        })}
      </nav>
      {!ready ? <LoadingState className="py-12" /> : user?.role !== "admin" ? <Notice kind="error">Khu vực này chỉ dành cho Quản trị viên.</Notice> : children}
    </AdminShell>
  );
}

/** Loads once per `fn` identity and on reload(); shows loading / flag-off / error / empty / content. */
export function useCenterLoad<T>(fn: () => Promise<T>) {
  const [nonce, setNonce] = useState(0);
  const [res, setRes] = useState<{ fn: unknown; nonce: number; data: T | null; error: Error | null } | null>(null);
  useEffect(() => {
    let cancelled = false;
    fn()
      .then((data) => !cancelled && setRes({ fn, nonce, data, error: null }))
      .catch((e: Error) => !cancelled && setRes({ fn, nonce, data: null, error: e }));
    return () => {
      cancelled = true;
    };
  }, [fn, nonce]);
  // Only the FIRST load of a resource shows the loading state; a reload keeps the current content on screen (and any action result next to it) until the new data arrives.
  const loading = res === null || res.fn !== fn;
  const reload = useCallback(() => setNonce((n) => n + 1), []);
  return { data: loading ? null : res!.data, error: loading ? null : res!.error, loading, reload };
}

export function CenterGate<T>({ state, children }: { state: { data: T | null; error: Error | null; loading: boolean; reload: () => void }; children: (data: T) => ReactNode }) {
  if (state.loading) return <LoadingState className="py-12" />;
  if (state.error) {
    if (isCenterDisabled(state.error)) {
      return (
        <div role="status" className="flex flex-col items-center gap-2 rounded-xl border border-amber-200 bg-amber-50 px-6 py-10 text-center">
          <Lock className="h-5 w-5 text-amber-600" />
          <p className="text-sm font-semibold text-amber-900">AI Center chưa được bật trên máy chủ này</p>
          <p className="max-w-md text-xs text-amber-800">
            API quản trị vòng đời AI cần migration n5j0f2h4c6e8 và cờ AI_CENTER_API_ENABLED. Khi chưa bật, máy chủ không cung cấp các route này.
          </p>
        </div>
      );
    }
    return (
      <ErrorState
        message={state.error.message}
        action={
          <button onClick={state.reload} className="text-xs font-medium text-indigo-700 hover:underline">
            Thử lại
          </button>
        }
        className="py-12"
      />
    );
  }
  return <>{state.data !== null ? children(state.data) : null}</>;
}

const LABEL_VARIANT: Record<string, "default" | "secondary" | "success" | "warning" | "destructive" | "info" | "outline"> = {
  ACTIVE_BASELINE: "info",
  ACTIVE: "success",
  APPROVED: "success",
  EVALUATION_PASSED: "success",
  EVALUATION_PENDING: "warning",
  EVALUATION_FAILED: "destructive",
  TRAINED_CANDIDATE: "secondary",
  REGISTERED: "secondary",
  INACTIVE: "outline",
};
export function LifecycleBadge({ label }: { label: string }) {
  const base = label.split(" ")[0];
  return <Badge variant={LABEL_VARIANT[base] ?? "outline"}>{label}</Badge>;
}

const JOB_VARIANT: Record<string, "default" | "secondary" | "success" | "warning" | "destructive" | "info" | "outline"> = {
  queued: "secondary",
  running: "info",
  completed: "success",
  failed: "destructive",
  cancelled: "outline",
  in_progress: "info",
  pass: "success",
  fail: "destructive",
  inconclusive: "warning",
};
export function RunBadge({ status }: { status: string }) {
  return <Badge variant={JOB_VARIANT[status] ?? "outline"}>{status}</Badge>;
}

export function Panel({ title, children, className }: { title?: string; children: ReactNode; className?: string }) {
  return (
    <section className={cn("rounded-xl border border-slate-200 bg-white p-4 shadow-2xs", className)}>
      {title && <h2 className="mb-3 text-sm font-bold text-slate-900">{title}</h2>}
      {children}
    </section>
  );
}

export function KV({ k, children }: { k: string; children: ReactNode }) {
  return (
    <div className="flex flex-col gap-0.5 py-1 sm:flex-row sm:gap-3">
      <dt className="w-44 shrink-0 text-xs font-medium text-slate-500">{k}</dt>
      <dd className="min-w-0 break-words text-xs text-slate-800">{children}</dd>
    </div>
  );
}

export function Mono({ children }: { children: ReactNode }) {
  return <span className="break-all font-mono text-[11px]">{children}</span>;
}

export function short(id: string | null | undefined, n = 8): string {
  return id ? id.slice(0, n) : "—";
}

/** One audited, idempotent action: a reason is mandatory; the Idempotency-Key is created once per form instance so a double submit cannot repeat the side effect. */
export function ReasonAction({
  label,
  confirm,
  variant = "primary",
  disabled,
  disabledReason,
  run,
  onDone,
}: {
  label: string;
  confirm: string;
  variant?: "primary" | "danger";
  disabled?: boolean;
  disabledReason?: string;
  run: (reason: string, key: string) => Promise<string>;
  onDone?: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<{ kind: "success" | "error"; text: string } | null>(null);
  const [key, setKey] = useState(() => newIdempotencyKey());

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (busy) return;
    setBusy(true);
    setResult(null);
    try {
      const text = await run(reason.trim(), key);
      setResult({ kind: "success", text });
      setKey(newIdempotencyKey());
      setReason("");
      setOpen(false);
      onDone?.();
    } catch (err) {
      setResult({ kind: "error", text: errMsg(err) });
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="space-y-2">
      {!open ? (
        <button
          type="button"
          disabled={disabled}
          title={disabled ? disabledReason : undefined}
          onClick={() => setOpen(true)}
          className={cn(
            "rounded-md px-3 py-1.5 text-xs font-medium text-white disabled:cursor-not-allowed disabled:opacity-40",
            variant === "danger" ? "bg-red-600 hover:bg-red-700" : "bg-indigo-600 hover:bg-indigo-700",
          )}
        >
          {label}
        </button>
      ) : (
        <form onSubmit={submit} className="space-y-2 rounded-lg border border-slate-200 bg-slate-50 p-3">
          <p className="text-xs text-slate-600">{confirm}</p>
          <label className="block text-xs font-medium text-slate-700">
            Lý do (bắt buộc, ghi vào nhật ký)
            <input
              value={reason}
              onChange={(e) => setReason(e.target.value)}
              minLength={5}
              maxLength={500}
              required
              className="mt-1 w-full rounded-md border border-slate-300 px-2 py-1 text-xs"
            />
          </label>
          <div className="flex gap-2">
            <button
              type="submit"
              disabled={busy || reason.trim().length < 5}
              className={cn("rounded-md px-3 py-1.5 text-xs font-medium text-white disabled:opacity-40", variant === "danger" ? "bg-red-600" : "bg-indigo-600")}
            >
              {busy ? "Đang gửi..." : "Xác nhận"}
            </button>
            <button type="button" onClick={() => setOpen(false)} className="rounded-md border border-slate-300 px-3 py-1.5 text-xs text-slate-700">
              Hủy
            </button>
          </div>
        </form>
      )}
      {disabled && disabledReason && <p className="text-[11px] text-slate-500">{disabledReason}</p>}
      {result && result.text && <Notice kind={result.kind}>{result.text}</Notice>}
    </div>
  );
}
