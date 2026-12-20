"use client";

import { useCallback, useState } from "react";
import { EmptyState } from "@/components/dashboard/states";
import { AiCenterFrame, CenterGate, Mono, Panel, RunBadge, short, useCenterLoad } from "@/components/ai-center/AiCenterFrame";
import { fmtDate } from "@/components/training-data/common";
import { aiCenter } from "@/services/ai-center.service";

const TYPES = ["", "training_job", "evaluation_request", "model_version"] as const;

export default function AiCenterAuditPage() {
  const [type, setType] = useState<(typeof TYPES)[number]>("");
  const fn = useCallback(() => aiCenter.audit(type || undefined), [type]);
  const state = useCenterLoad(fn);
  return (
    <AiCenterFrame title="Nhật ký AI" subtitle="Nhật ký append-only của mọi thao tác Admin trong AI Center, kể cả thao tác bị từ chối. Không thể sửa hay xóa.">
      <Panel>
        <div className="mb-3 flex flex-wrap gap-1" role="group" aria-label="Lọc theo đối tượng">
          {TYPES.map((t) => (
            <button key={t || "all"} type="button" aria-pressed={type === t} onClick={() => setType(t)} className={`rounded-md border px-2 py-1 text-[11px] ${type === t ? "border-indigo-400 bg-indigo-50 text-indigo-700" : "border-slate-200 text-slate-600"}`}>
              {t || "tất cả"}
            </button>
          ))}
        </div>
        <CenterGate state={state}>
          {(d) =>
            d.items.length === 0 ? (
              <EmptyState title="Chưa có thao tác nào được ghi" />
            ) : (
              <div className="overflow-x-auto">
                <div className="max-w-full overflow-x-auto"><table className="w-full text-left text-xs">
                  <caption className="sr-only">Nhật ký thao tác Admin</caption>
                  <thead className="text-slate-500"><tr><th className="py-1 pr-3">Thời điểm</th><th className="pr-3">Admin</th><th className="pr-3">Thao tác</th><th className="pr-3">Đối tượng</th><th className="pr-3">Kết quả</th><th>Chi tiết</th></tr></thead>
                  <tbody>
                    {d.items.map((e) => (
                      <tr key={e.id} className="border-t border-slate-100 align-top">
                        <td className="py-1.5 pr-3">{fmtDate(e.ts)}</td><td className="pr-3">{e.actor}</td><td className="pr-3">{e.action}</td>
                        <td className="pr-3">{e.entity_type} <Mono>{short(e.entity_id)}</Mono></td>
                        <td className="pr-3"><RunBadge status={e.outcome === "ok" ? "completed" : "failed"} /></td>
                        <td className="max-w-xs break-words text-[11px] text-slate-600">{JSON.stringify(e.detail)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table></div>
              </div>
            )
          }
        </CenterGate>
      </Panel>
    </AiCenterFrame>
  );
}
