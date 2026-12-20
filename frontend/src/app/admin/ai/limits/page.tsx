"use client";

import { useEffect, useState } from "react";
import { useAsyncLoad } from "@/hooks/useAsyncLoad";
import { AlertTriangle, Gauge, History, RefreshCw, RotateCcw, Save } from "lucide-react";
import { Button } from "@/components/ui/button";
import { AdminPageNotice, AdminShell } from "@/components/dashboard/AdminShell";
import { useAuthStore } from "@/stores/useAuthStore";
import { ApiError } from "@/services/api-client";
import { aiLimitsService, type AiLimitConfig } from "@/services/ai-limits.service";

const fmt = (iso: string) =>
  new Date(iso).toLocaleString("vi-VN", { dateStyle: "short", timeStyle: "short" });

export default function AdminAiLimitsPage() {
  const { user, hydrate } = useAuthStore();
  const isAdmin = user?.role === "admin";
  const [isRoleReady, setIsRoleReady] = useState(false);

  // Loaded with useAsyncLoad (no synchronous setState in an effect); a successful save shows the returned config.
  const { data: loadedConfig, error: loadError, loading: isLoading, reload } = useAsyncLoad(
    aiLimitsService.get,
    "Không tải được cấu hình giới hạn AI.",
    isRoleReady && isAdmin
  );
  const [savedConfig, setSavedConfig] = useState<AiLimitConfig | null>(null);
  const config = savedConfig ?? loadedConfig;

  // null = show the current effective limit; a string = what the Admin is typing
  const [limitDraft, setLimitDraft] = useState<string | null>(null);
  const limitInput = limitDraft ?? (config ? String(config.effectiveLimit) : "");
  const [reason, setReason] = useState("");
  const [isSaving, setIsSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [saveOk, setSaveOk] = useState<string | null>(null);

  const load = () => {
    setSavedConfig(null);
    setLimitDraft(null);
    reload();
  };

  useEffect(() => {
    let cancelled = false;
    hydrate().finally(() => {
      if (!cancelled) setIsRoleReady(true);
    });
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  if (!isRoleReady) return <AdminPageNotice>Đang tải...</AdminPageNotice>;
  if (!isAdmin) return <AdminPageNotice>Bạn không có quyền truy cập trang này.</AdminPageNotice>;

  const parsed = Number(limitInput);
  const limitValid =
    config !== null && limitInput.trim() !== "" && Number.isInteger(parsed) && parsed >= config.minLimit && parsed <= config.maxLimit;
  const reasonValid = reason.trim().length >= 5 && reason.trim().length <= 500;

  const submit = async (dailyLimit: number | null) => {
    if (!reasonValid || isSaving) return;
    setIsSaving(true);
    setSaveError(null);
    setSaveOk(null);
    try {
      const c = await aiLimitsService.set(dailyLimit, reason.trim());
      setSavedConfig(c);
      setLimitDraft(null);
      setReason("");
      setSaveOk(
        dailyLimit === null
          ? `Đã trở về giá trị mặc định của môi trường (${c.environmentDefault} yêu cầu/ngày). Có hiệu lực ngay.`
          : `Đã lưu giới hạn ${c.effectiveLimit} yêu cầu/ngày. Có hiệu lực ngay cho mọi yêu cầu AI tiếp theo.`
      );
    } catch (err) {
      setSaveError(err instanceof ApiError ? err.message : "Không lưu được giới hạn mới.");
      // a 503 after the row was written still changed the configuration: show what is stored now
      if (err instanceof ApiError && err.status === 503) load();
    } finally {
      setIsSaving(false);
    }
  };

  return (
    <AdminShell
      title="Giới hạn yêu cầu AI mỗi ngày"
      subtitle="Một giới hạn cho mỗi người dùng mỗi ngày, dùng chung cho mọi tính năng AI được liệt kê bên dưới."
      actions={
        <Button variant="outline" size="sm" onClick={load} disabled={isLoading} data-testid="ai-limits-refresh">
          <RefreshCw className={`mr-1 h-4 w-4 ${isLoading ? "animate-spin" : ""}`} /> Làm mới
        </Button>
      }
    >
      {loadError && (
        <div role="alert" className="rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700">
          {loadError}
        </div>
      )}
      {!config && !loadError && <p className="text-sm text-slate-500">Đang tải cấu hình...</p>}

      {config && (
        <>
          <div className="grid gap-4 md:grid-cols-3">
            <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-2xs">
              <p className="flex items-center gap-1.5 text-xs font-medium text-slate-500">
                <Gauge className="h-4 w-4 text-indigo-600" /> Giới hạn đang áp dụng
              </p>
              <p className="mt-1 text-3xl font-bold text-slate-900" data-testid="ai-limits-effective">
                {config.effectiveLimit}
              </p>
              <p className="text-xs text-slate-500">
                yêu cầu / người dùng / ngày ·{" "}
                {config.source === "admin" ? "do Admin đặt" : "mặc định của môi trường"}
              </p>
              {config.enforcedLimit !== null && config.enforcedLimit !== config.effectiveLimit && (
                <p className="mt-2 flex items-start gap-1 text-xs text-amber-700">
                  <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                  Bộ đếm đang dùng {config.enforcedLimit}; giá trị mới sẽ được áp dụng trong vòng 60 giây.
                </p>
              )}
              {config.enforcedLimit === null && (
                <p className="mt-2 text-xs text-red-600">
                  Không đọc được giới hạn từ Redis: các yêu cầu AI đang bị từ chối (503) cho tới khi Redis hoạt động lại.
                </p>
              )}
            </div>
            <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-2xs">
              <p className="text-xs font-medium text-slate-500">Mặc định của môi trường</p>
              <p className="mt-1 text-3xl font-bold text-slate-900">{config.environmentDefault}</p>
              <p className="text-xs text-slate-500">MAX_AI_REQUESTS_PER_DAY_PER_USER</p>
            </div>
            <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-2xs">
              <p className="text-xs font-medium text-slate-500">Hôm nay ({config.usageToday.day}, {config.timezone})</p>
              {config.usageToday.available ? (
                <div className="mt-1 space-y-0.5 text-sm text-slate-700" data-testid="ai-limits-usage">
                  <p><span className="font-semibold">{config.usageToday.usersWithUsage}</span> người dùng đã dùng AI</p>
                  <p><span className="font-semibold">{config.usageToday.requestsCounted}</span> yêu cầu được tính</p>
                  <p><span className="font-semibold">{config.usageToday.usersAtLimit}</span> người dùng đã chạm giới hạn</p>
                </div>
              ) : (
                <p className="mt-1 text-sm text-slate-500">Không đọc được số liệu sử dụng.</p>
              )}
              <p className="mt-1 text-xs text-slate-400">Đặt lại lúc {fmt(config.nextResetAt)}</p>
            </div>
          </div>

          <div className="grid gap-4 lg:grid-cols-2">
            <form
              className="space-y-3 rounded-xl border border-slate-200 bg-white p-4 shadow-2xs"
              onSubmit={(e) => {
                e.preventDefault();
                if (limitValid) submit(parsed);
              }}
            >
              <h2 className="text-sm font-semibold text-slate-900">Thay đổi giới hạn</h2>
              <label className="block text-xs font-medium text-slate-600">
                Số yêu cầu AI tối đa / người dùng / ngày ({config.minLimit}–{config.maxLimit})
                <input
                  type="number"
                  min={config.minLimit}
                  max={config.maxLimit}
                  step={1}
                  value={limitInput}
                  onChange={(e) => setLimitDraft(e.target.value)}
                  data-testid="ai-limits-input"
                  className="mt-1 block w-40 rounded-md border border-slate-300 px-2 py-1.5 text-sm focus:border-indigo-500 focus:outline-none"
                />
              </label>
              {limitInput.trim() !== "" && !limitValid && (
                <p className="text-xs text-red-600">
                  Nhập số nguyên từ {config.minLimit} đến {config.maxLimit}.
                </p>
              )}
              <label className="block text-xs font-medium text-slate-600">
                Lý do thay đổi (bắt buộc, được lưu vào lịch sử)
                <textarea
                  rows={2}
                  maxLength={500}
                  value={reason}
                  onChange={(e) => setReason(e.target.value)}
                  data-testid="ai-limits-reason"
                  className="mt-1 block w-full rounded-md border border-slate-300 px-2 py-1.5 text-sm focus:border-indigo-500 focus:outline-none"
                />
              </label>
              {reason.trim() !== "" && !reasonValid && (
                <p className="text-xs text-red-600">Lý do cần từ 5 đến 500 ký tự.</p>
              )}
              {saveError && (
                <p role="alert" className="text-xs text-red-600" data-testid="ai-limits-error">{saveError}</p>
              )}
              {saveOk && (
                <p role="status" className="text-xs text-emerald-700" data-testid="ai-limits-ok">{saveOk}</p>
              )}
              <div className="flex flex-wrap gap-2">
                <Button type="submit" size="sm" disabled={!limitValid || !reasonValid || isSaving} data-testid="ai-limits-save">
                  <Save className="mr-1 h-4 w-4" /> {isSaving ? "Đang lưu..." : "Lưu giới hạn"}
                </Button>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  disabled={!reasonValid || isSaving || config.source === "environment"}
                  onClick={() => submit(null)}
                  data-testid="ai-limits-reset"
                  title="Bỏ giá trị do Admin đặt và dùng lại mặc định của môi trường"
                >
                  <RotateCcw className="mr-1 h-4 w-4" /> Dùng mặc định ({config.environmentDefault})
                </Button>
              </div>
              <p className="text-xs text-slate-400">
                Thay đổi có hiệu lực ngay cho mọi yêu cầu AI tiếp theo. Số yêu cầu đã dùng hôm nay được giữ nguyên:
                hạ giới hạn xuống dưới mức một người đã dùng sẽ chặn họ tới khi đặt lại.
              </p>
            </form>

            <div className="space-y-2 rounded-xl border border-slate-200 bg-white p-4 shadow-2xs">
              <h2 className="text-sm font-semibold text-slate-900">Các tính năng được tính vào giới hạn</h2>
              <ul className="list-disc space-y-1 pl-5 text-sm text-slate-700">
                {config.countedFeatures.map((f) => (
                  <li key={f.key}>{f.label}</li>
                ))}
              </ul>
              <p className="text-xs text-slate-400">
                Yêu cầu thất bại do hệ thống AI (lỗi hoặc quá thời gian) được hoàn lại; yêu cầu bị người dùng dừng giữa chừng thì không.
              </p>
            </div>
          </div>

          <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-2xs">
            <h2 className="mb-2 flex items-center gap-1.5 text-sm font-semibold text-slate-900">
              <History className="h-4 w-4 text-indigo-600" /> Lịch sử thay đổi
            </h2>
            {config.history.length === 0 ? (
              <p className="text-sm text-slate-500">Chưa có thay đổi nào; đang dùng mặc định của môi trường.</p>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-left text-sm" data-testid="ai-limits-history">
                  <thead className="text-xs text-slate-500">
                    <tr>
                      <th className="p-2">Thời điểm</th>
                      <th className="p-2">Giới hạn</th>
                      <th className="p-2">Người thay đổi</th>
                      <th className="p-2">Lý do</th>
                    </tr>
                  </thead>
                  <tbody>
                    {config.history.map((h) => (
                      <tr key={h.id} className="border-t border-slate-100">
                        <td className="whitespace-nowrap p-2">{fmt(h.createdAt)}</td>
                        <td className="p-2">{h.dailyLimit ?? `Mặc định (${config.environmentDefault})`}</td>
                        <td className="p-2">{h.changedBy.fullName || h.changedBy.email}</td>
                        <td className="p-2">{h.reason}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </>
      )}
    </AdminShell>
  );
}
