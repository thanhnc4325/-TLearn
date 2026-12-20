"use client";

import { useState } from "react";
import { usePathname } from "next/navigation";
import { X } from "lucide-react";
import { JOINED_MESSAGE, SpeakingEntryConsentModal } from "./SpeakingEntryConsentModal";

/** Pages under /speaking that are NOT an entry to Speaking practice: the management page itself (it has its own controls) and the public share view. */
const NOT_AN_ENTRY = ["/speaking/training-consent", "/speaking/share"];

/**
 * Consent & labeling workflow (2026-12-14): mounted once by app/speaking/layout.tsx, so the dialog appears on the first entry to ANY Speaking page
 * (free practice, topic practice, AI partner, history) and never twice. After "Tôi đồng ý tham gia" a confirmation is shown; after
 * "Tôi không tham gia lúc này" the page simply continues.
 */
export function SpeakingEntryGate() {
  const pathname = usePathname() ?? "";
  const [joined, setJoined] = useState(false);
  if (NOT_AN_ENTRY.some((p) => pathname.startsWith(p))) return null;
  return (
    <>
      <SpeakingEntryConsentModal onDecided={(_, join) => setJoined(join)} />
      {joined && (
        <div role="status" className="fixed bottom-4 left-1/2 z-[61] flex w-[min(92vw,28rem)] -translate-x-1/2 items-start gap-2 rounded-xl border border-emerald-200 bg-emerald-50 px-4 py-3 text-sm text-emerald-900 shadow-lg" data-testid="speaking-entry-joined">
          <span className="flex-1">{JOINED_MESSAGE}</span>
          <button type="button" aria-label="Đóng thông báo" className="text-emerald-700 hover:text-emerald-900" onClick={() => setJoined(false)}>
            <X className="h-4 w-4" />
          </button>
        </div>
      )}
    </>
  );
}
