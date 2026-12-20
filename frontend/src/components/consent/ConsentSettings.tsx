"use client";

import React, { useCallback, useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { authService, ConsentState } from "@/services/auth.service";

const LABEL: Record<string, string> = { service_processing: "Xử lý dữ liệu để cung cấp dịch vụ", ai_training: "Cho phép xem xét dữ liệu để huấn luyện AI" };

/** Profile panel (students): current state, version, timestamp, withdraw, full history. Only withdrawing the SERVICE consent signs the student out; AI training is optional and changes nothing else. */
export function ConsentSettings() {
  const [state, setState] = useState<ConsentState | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(() => {
    authService.getConsents().then(setState).catch(() => setError("Không tải được trạng thái đồng ý."));
  }, []);
  useEffect(load, [load]);

  const withdraw = async (type: string) => {
    const service = type === "service_processing";
    const question = service
      ? "Rút lại đồng ý này? Bạn sẽ không thể tiếp tục dùng TLearn cho đến khi đồng ý lại."
      : "Rút lại đồng ý xem xét dữ liệu để huấn luyện AI? Bạn vẫn đăng nhập và học bình thường.";
    if (!window.confirm(question)) return;
    setBusy(true);
    try {
      await authService.withdrawConsent(type, "withdrawn_in_settings");
      if (!service) {
        load();
        setBusy(false);
        return;
      }
      // Full navigation (not the store's logout + router.push): the route guard would otherwise race to /login?next=/profile and drop the notice.
      await authService.logout();
      window.location.assign("/login?consent=1");
    } catch {
      setError("Không rút lại được. Vui lòng thử lại.");
      setBusy(false);
    }
  };

  if (error) return <p className="text-xs text-red-600">{error}</p>;
  if (!state) return <p className="text-xs text-slate-400">Đang tải...</p>;
  return (
    <section className="border-t border-slate-100 pt-5 space-y-3" data-testid="consent-settings">
      <h3 className="font-bold text-slate-900 text-lg">Quyền riêng tư và đồng ý</h3>
      {state.consents.map((c) => (
        <div key={c.type} className="flex items-center justify-between gap-3 rounded-lg border border-slate-200 p-3 text-xs">
          <div>
            <p className="font-semibold text-slate-800">
              {LABEL[c.type] ?? c.type}
              {c.type === "ai_training" && <span className="font-normal text-slate-500"> (không bắt buộc)</span>}
            </p>
            <p className="text-slate-500">
              {c.effective ? "Đã đồng ý" : c.status === "withdrawn" ? "Đã rút lại" : c.versionChanged ? "Cần đồng ý lại (phiên bản mới)" : "Chưa đồng ý"} · phiên bản {c.grantedVersion ?? "—"}
              {c.recordedAt ? ` · ${new Date(c.recordedAt).toLocaleString("vi-VN")}` : ""}
            </p>
          </div>
          {c.effective && (
            <Button type="button" variant="outline" size="sm" disabled={busy} className="text-xs" onClick={() => withdraw(c.type)}>
              Rút lại
            </Button>
          )}
        </div>
      ))}
      <details className="text-xs text-slate-600">
        <summary className="cursor-pointer font-semibold">Lịch sử đồng ý ({state.history.length})</summary>
        <ul className="mt-2 space-y-1">
          {state.history.map((h, i) => (
            <li key={i}>
              {new Date(h.at).toLocaleString("vi-VN")} · {LABEL[h.type] ?? h.type} · {h.status === "granted" ? "đồng ý" : "rút lại"} · v{h.version} · {h.source}
            </li>
          ))}
        </ul>
      </details>
    </section>
  );
}
