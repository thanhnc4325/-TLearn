"use client";

import { useCallback, useEffect, useState, type ReactNode } from "react";
import Link from "next/link";
import { AlertTriangle, ArrowLeft, Lock } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Footer } from "@/components/layout/Footer";
import { ErrorState, LoadingState } from "@/components/dashboard/states";
import { isFeatureDisabled } from "@/services/training-data.service";
import { useAuthStore } from "@/stores/useAuthStore";

/** Fetches once per `fn` identity (wrap `fn` in useCallback) and on `reload()`. No state is set synchronously inside the effect. */
export function useLoad<T>(fn: () => Promise<T>) {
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

  const loading = res === null || res.fn !== fn || res.nonce !== nonce;
  const reload = useCallback(() => setNonce((n) => n + 1), []);
  return { data: loading ? null : res!.data, error: loading ? null : res!.error, loading, reload };
}

export function errMsg(e: unknown): string {
  return e instanceof Error ? e.message : "Đã có lỗi xảy ra.";
}

export function fmtDate(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? "—" : d.toLocaleString("vi-VN");
}

/** The whole API is off by default on the server; say so plainly instead of showing a generic error. */
export function FeatureDisabled() {
  return (
    <div role="status" className="flex flex-col items-center gap-2 rounded-xl border border-amber-200 bg-amber-50 px-6 py-10 text-center">
      <Lock className="h-5 w-5 text-amber-600" />
      <p className="text-sm font-semibold text-amber-900">Tính năng dữ liệu huấn luyện chưa được bật trên máy chủ</p>
      <p className="max-w-md text-xs text-amber-800">
        Các chức năng này cần migration cơ sở dữ liệu đã được phê duyệt (CR-11) và cờ tính năng ở phía máy chủ. Khi chưa bật,
        máy chủ không cung cấp các API này nên trang chỉ hiển thị thông báo này.
      </p>
    </div>
  );
}

/** loading / disabled / error / content in one place. */
export function Gate<T>({
  state,
  children,
}: {
  state: { data: T | null; error: Error | null; loading: boolean; reload: () => void };
  children: (data: T) => ReactNode;
}) {
  if (state.loading) return <LoadingState className="py-12" />;
  if (state.error) {
    if (isFeatureDisabled(state.error)) return <FeatureDisabled />;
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

const STATUS_STYLE: Record<string, { label: string; variant: "default" | "secondary" | "success" | "warning" | "destructive" | "info" | "outline" }> = {
  pending_teacher_review: { label: "Chờ giáo viên review", variant: "warning" },
  pending_admin: { label: "Chờ Admin duyệt", variant: "info" },
  needs_correction: { label: "Cần sửa", variant: "warning" },
  approved: { label: "Đã duyệt", variant: "success" },
  rejected: { label: "Từ chối", variant: "destructive" },
  withdrawn: { label: "Đã rút consent", variant: "secondary" },
  uploaded: { label: "Chờ tải gói", variant: "secondary" },
  validating: { label: "Đang kiểm tra", variant: "info" },
  validated: { label: "Đã kiểm tra", variant: "info" },
  validation_failed: { label: "Kiểm tra thất bại", variant: "destructive" },
  valid: { label: "Hợp lệ", variant: "success" },
  invalid: { label: "Không hợp lệ", variant: "destructive" },
  duplicate: { label: "Trùng lặp", variant: "warning" },
  draft: { label: "Nháp", variant: "secondary" },
  published: { label: "Đang mở", variant: "success" },
  closed: { label: "Đã đóng", variant: "secondary" },
  cancelled: { label: "Đã hủy", variant: "destructive" },
  locked: { label: "Đã khóa", variant: "success" },
};

export function StatusBadge({ status }: { status: string }) {
  const s = STATUS_STYLE[status] ?? { label: status, variant: "outline" as const };
  return <Badge variant={s.variant}>{s.label}</Badge>;
}

export const SOURCE_LABEL: Record<string, string> = { student: "Học viên", teacher: "Giáo viên", external: "Bộ dữ liệu ngoài" };
export const TASK_LABEL: Record<string, string> = {
  asr: "Nhận dạng giọng nói (ASR)",
  speaking_scoring: "Chấm điểm Speaking",
  pronunciation: "Phát âm",
  dialogue_evaluation: "Đánh giá hội thoại",
};

export function Notice({ kind, children }: { kind: "error" | "success" | "info"; children: ReactNode }) {
  const cls =
    kind === "error"
      ? "border-red-200 bg-red-50 text-red-800"
      : kind === "success"
        ? "border-emerald-200 bg-emerald-50 text-emerald-800"
        : "border-sky-200 bg-sky-50 text-sky-800";
  return (
    <div role={kind === "error" ? "alert" : "status"} className={`flex items-start gap-2 rounded-lg border px-3 py-2 text-xs ${cls}`}>
      {kind === "error" && <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />}
      <div>{children}</div>
    </div>
  );
}

/** Plays authorised audio: fetched with the Bearer token and played from an object URL (an <audio src> cannot send headers). */
export function AuthorizedAudio({ load, label = "Bản ghi âm" }: { load: () => Promise<Blob>; label?: string }) {
  const [state, setState] = useState<{ url: string | null; error: string | null; load: unknown } | null>(null);

  useEffect(() => {
    let cancelled = false;
    let objectUrl: string | null = null;
    load()
      .then((blob) => {
        if (cancelled) return;
        objectUrl = URL.createObjectURL(blob);
        setState({ url: objectUrl, error: null, load });
      })
      .catch((e: Error) => !cancelled && setState({ url: null, error: e.message, load }));
    return () => {
      cancelled = true;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [load]);

  if (!state || state.load !== load) return <LoadingState label="Đang tải âm thanh..." className="min-h-16" />;
  if (state.error) return <Notice kind="error">Không phát được âm thanh: {state.error}</Notice>;
  return (
    <figure className="space-y-1">
      <figcaption className="text-xs font-medium text-slate-600">{label}</figcaption>
      <audio controls preload="metadata" src={state.url ?? undefined} className="w-full" />
    </figure>
  );
}

/** Frame for the teacher workspace (kept separate from the Admin nav). UX gating only -- the backend decides. */
export function TeacherTrainingShell({
  title,
  subtitle,
  back,
  children,
}: {
  title: string;
  subtitle?: string;
  back?: { href: string; label: string };
  children: ReactNode;
}) {
  const { user, hydrate } = useAuthStore();
  const [ready, setReady] = useState(false);
  useEffect(() => {
    let cancelled = false;
    hydrate().finally(() => !cancelled && setReady(true));
    return () => {
      cancelled = true;
    };
  }, [hydrate]);

  const allowed = user?.role === "teacher";
  return (
    <div className="flex min-h-screen flex-col">
      <div className="flex-1 bg-slate-50">
        <div className="mx-auto max-w-5xl space-y-6 px-4 py-6 sm:px-6 lg:px-8">
          {back && (
            <Link href={back.href} className="inline-flex items-center gap-1 text-xs font-medium text-slate-500 hover:text-slate-800">
              <ArrowLeft className="h-3.5 w-3.5" />
              {back.label}
            </Link>
          )}
          <div>
            <h1 className="text-2xl font-bold tracking-tight text-slate-900">{title}</h1>
            {subtitle && <p className="mt-1 text-sm text-slate-500">{subtitle}</p>}
          </div>
          {!ready ? (
            <LoadingState className="py-12" />
          ) : !allowed ? (
            <Notice kind="error">Khu vực này dành cho tài khoản Giáo viên. Vui lòng đăng nhập bằng tài khoản phù hợp.</Notice>
          ) : (
            children
          )}
        </div>
      </div>
      <Footer />
    </div>
  );
}

export const SELECT_CLASS =
  "h-9 w-full rounded-md border border-slate-200 bg-white px-2.5 text-sm shadow-sm focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-indigo-500";
