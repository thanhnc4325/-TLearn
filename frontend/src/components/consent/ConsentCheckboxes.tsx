"use client";

import React, { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { authService, ConsentAcceptance, ConsentDocument } from "@/services/auth.service";
import { cn } from "@/lib/utils";

export const EMPTY_CONSENTS: ConsentAcceptance = { serviceProcessing: false, aiTraining: false };

/**
 * The policy version these short summaries were written against. A summary is UI copy that restates the policy text; if the backend serves a different version the
 * summary is NOT shown (the first lines of the real text are shown instead), so the screen can never describe a text that has since changed.
 */
export const SUMMARY_REVIEWED_VERSION = "2026-11-17.1";
const SUMMARY: Record<ConsentDocument["type"], string> = {
  service_processing:
    "Cho phép TLearn xử lý bản ghi âm, bản chép lời, điểm số, nhận xét và lịch sử luyện nói của bạn để chấm điểm, phản hồi và lưu lịch sử Speaking Practice.",
  ai_training:
    "Bản ghi âm của bạn có thể được xem xét để cải thiện mô hình AI chấm điểm. Đồng ý này không có nghĩa mọi bản ghi sẽ thành dữ liệu huấn luyện: mỗi bản ghi còn phải qua kiểm tra riêng.",
};
const FIELD = { service_processing: "serviceProcessing", ai_training: "aiTraining" } as const;

/**
 * The consent the service itself needs, UNCHECKED by default. The backend is the gate (a student without it gets no session); this component only collects the tick and never pre-ticks it.
 * AI training is a separate, optional purpose: it is not asked when signing in or registering (owner directive 2026-12-15).
 */
export function ConsentCheckboxes({
  value,
  onChange,
  missing,
}: {
  value: ConsentAcceptance;
  onChange: (v: ConsentAcceptance) => void;
  missing?: string[];
}) {
  const [docs, setDocs] = useState<ConsentDocument[] | null>(null);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let alive = true;
    authService
      .getConsentDocuments()
      .then((r) => alive && setDocs(r.documents.filter((d) => d.type === "service_processing")))
      .catch(() => alive && setFailed(true));
    return () => {
      alive = false;
    };
  }, [attempt]);

  const retry = useCallback(() => {
    setFailed(false);
    setAttempt((n) => n + 1);
  }, []);

  if (failed) {
    return (
      <div role="alert" className="rounded-xl border border-red-200 bg-red-50 p-3 text-sm text-red-700">
        Không tải được điều khoản đồng ý.{" "}
        <button type="button" onClick={retry} className="font-semibold underline underline-offset-2">
          Thử lại
        </button>
      </div>
    );
  }
  if (!docs) {
    return (
      <div className="space-y-3" aria-busy="true" aria-label="Đang tải điều khoản">
        {[0].map((i) => (
          <div key={i} className="h-24 animate-pulse rounded-xl border border-slate-200 bg-slate-100" />
        ))}
      </div>
    );
  }

  return (
    <fieldset className="min-w-0" data-testid="consent-boxes" aria-label="Đồng ý của học viên">
      {/* One compact list inside the form (no per-item cards): hairline dividers, 2 text lines per consent. */}
      <div className="divide-y divide-slate-200 border-y border-slate-200">
        {docs.map((d) => {
          const key = FIELD[d.type];
          const checked = value[key];
          const needs = !!missing?.includes(d.type) && !checked;
          const summaryId = `consent-summary-${d.type}`;
          const inputId = `consent-input-${d.type}`;
          const text = d.version === SUMMARY_REVIEWED_VERSION ? SUMMARY[d.type] : d.body;
          return (
            <div key={d.type} data-consent-row data-missing={needs ? "true" : "false"} className="flex items-start gap-2.5" style={{ paddingTop: 5, paddingBottom: 5 }}>
              <input
                id={inputId}
                type="checkbox"
                className="mt-[2px] h-4 w-4 shrink-0 cursor-pointer accent-indigo-600"
                data-testid={`consent-${d.type}`}
                aria-describedby={summaryId}
                checked={checked}
                onChange={(e) => onChange({ ...value, [key]: e.target.checked })}
              />
              <div className="min-w-0 flex-1">
                {/* Title and description are both labels of the checkbox (large click target); "Đọc chi tiết" is outside any label, so it can never toggle the box. */}
                <label htmlFor={inputId} className={cn("block cursor-pointer text-[14px] font-semibold leading-[17px]", needs ? "text-red-700" : "text-slate-800")}>
                  {d.title}
                </label>
                <div className="flex items-baseline gap-1.5 leading-[15px]">
                  <label htmlFor={inputId} id={summaryId} title={text} className="w-0 min-w-0 flex-1 cursor-pointer truncate text-[13px] leading-[15px] text-slate-600">
                    {text}
                  </label>
                  <Link
                    href={`/privacy#${d.type}`}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="-my-[6px] inline-flex shrink-0 items-center whitespace-nowrap py-[6px] text-[13px] leading-[15px] font-semibold text-indigo-700 underline-offset-2 hover:underline"
                  >
                    Đọc chi tiết
                    <span className="sr-only"> (mở trong tab mới): {d.title}</span>
                  </Link>
                </div>
              </div>
            </div>
          );
        })}
      </div>
    </fieldset>
  );
}
