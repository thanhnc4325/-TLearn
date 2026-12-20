"use client";

import { useCallback, useEffect, useId, useState } from "react";
import { speakingAiService } from "@/services/speaking-ai.service";
import { autoSelection, selectorStatus, type SelectorStatus } from "@/lib/model-selector-state";
import type { ModelOptionsPayload } from "@/types/speaking-ai";

/**
 * Model picker shown at submission time (Master 4.2). The SERVER decides everything: which options exist (ineligible models are never sent, so nothing greyed-out is ever shown) and which one is
 * recommended ("Qwen3:8B (Khuyến nghị)" comes from the server, never from this file).
 *
 * States: off (renders nothing, existing UI unchanged) · loading · error (message + retry, the recording is untouched) · empty (no usable model: message + retry) ·
 * choose (usable models but no recommended one: nothing is pre-selected, the user must pick) · ready (the recommended deployed model is pre-selected).
 * A training/candidate model is NEVER pre-selected. `onStatus` lets the page keep its submit button disabled while the selector cannot offer a usable model.
 */
export function ModelSelector({
  value,
  onChange,
  disabled,
  onStatus,
}: {
  value: string | null;
  onChange: (id: string | null) => void;
  disabled?: boolean;
  onStatus?: (s: SelectorStatus) => void;
}) {
  const groupName = useId(); // each selector is its own radio group: two selectors on one page must not unselect each other
  const [payload, setPayload] = useState<ModelOptionsPayload | null | undefined>(undefined);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [nonce, setNonce] = useState(0);

  const retry = useCallback(() => {
    setLoading(true);
    setError(null);
    setNonce((n) => n + 1);
  }, []);

  useEffect(() => {
    let alive = true;
    speakingAiService
      .listModels()
      .then((p) => {
        if (!alive) return;
        setPayload(p);
        setLoading(false);
        onChange(autoSelection(p)); // only the server-recommended deployed model, otherwise nothing
      })
      .catch((e) => {
        if (!alive) return;
        setError(e instanceof Error ? e.message : "Không tải được danh sách mô hình.");
        setLoading(false);
        onChange(null);
      });
    return () => {
      alive = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [nonce]);

  const status = selectorStatus({ loading, error: error !== null, payload });
  useEffect(() => {
    onStatus?.(status);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [status]);

  if (status === "off") return null;
  if (status === "loading") {
    return (
      <p role="status" aria-live="polite" className="text-sm text-slate-500" data-testid="model-selector-loading">
        Đang tải danh sách mô hình chấm điểm…
      </p>
    );
  }
  if (status === "error") {
    return (
      <div role="alert" className="space-y-1 text-sm text-red-600" data-testid="model-selector-error">
        <p>{error} Bản ghi âm của bạn vẫn được giữ nguyên.</p>
        <button type="button" onClick={retry} className="font-medium underline">
          Thử lại
        </button>
      </div>
    );
  }
  if (status === "empty") {
    return (
      <div role="alert" className="space-y-1 text-sm text-amber-700" data-testid="model-selector-empty">
        <p>Hiện chưa có mô hình chấm điểm nào khả dụng (mô hình khuyến nghị tạm thời không sẵn sàng). Bản ghi âm của bạn vẫn được giữ nguyên; hãy thử lại sau.</p>
        <button type="button" onClick={retry} className="font-medium underline">
          Thử lại
        </button>
      </div>
    );
  }
  const options = payload?.options.filter((o) => o.selectable) ?? [];
  return (
    <fieldset className="space-y-2" disabled={disabled} data-testid="model-selector">
      <legend className="text-sm font-medium text-slate-700">Mô hình chấm điểm</legend>
      {status === "choose" && (
        <p className="text-xs text-amber-700" data-testid="model-selector-choose">
          Mô hình khuyến nghị hiện không khả dụng. Hãy chọn một mô hình trong danh sách bên dưới để tiếp tục.
        </p>
      )}
      {options.map((o) => (
        <label key={o.optionId} className="flex items-start gap-2 text-sm">
          <input type="radio" name={`model-option-${groupName}`} value={o.optionId} checked={value === o.optionId} onChange={() => onChange(o.optionId)} />
          <span>{o.label}</span>
        </label>
      ))}
    </fieldset>
  );
}
