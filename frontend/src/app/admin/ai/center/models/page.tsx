"use client";

import Link from "next/link";
import { EmptyState } from "@/components/dashboard/states";
import { AiCenterFrame, CenterGate, LifecycleBadge, Mono, Panel, short, useCenterLoad } from "@/components/ai-center/AiCenterFrame";
import { Notice } from "@/components/training-data/common";
import { aiCenter } from "@/services/ai-center.service";

export default function AiCenterModelsPage() {
  const state = useCenterLoad(aiCenter.models);
  return (
    <AiCenterFrame title="Model registry & duyệt" subtitle="Mỗi trạng thái (huấn luyện, đánh giá, đăng ký, duyệt, serving) được hiển thị riêng, không gộp thành một cờ.">
      <CenterGate state={state}>
        {(models) =>
          models.length === 0 ? (
            <EmptyState title="Registry trống" description="Chưa có model nào được đăng ký trong môi trường này." />
          ) : (
            <div className="space-y-4">
              {models.map((m) => (
                <Panel key={m.id} title={`${m.display_name} · ${m.provider} · ${m.model_type}`}>
                  <ul className="divide-y divide-slate-100">
                    {m.versions.map((v) => (
                      <li key={v.id} className="flex flex-wrap items-center justify-between gap-2 py-2 text-xs">
                        <span>
                          <Link href={`/admin/ai/center/models/${v.id}`} className="font-mono text-indigo-700 hover:underline">{short(v.id)}</Link> · {v.label} · {v.origin}
                          <span className="ml-2 text-slate-500">status <Mono>{v.status}</Mono> · eval <Mono>{v.evaluation_status}</Mono></span>
                        </span>
                        <LifecycleBadge label={v.lifecycle_label} />
                      </li>
                    ))}
                  </ul>
                </Panel>
              ))}
              <Notice kind="info">Không có nút kích hoạt (activation) ở đây: đưa một model vào phục vụ là quyết định riêng, cần phê duyệt riêng. Đăng ký baseline thật là quy trình operator + Admin của registry.</Notice>
            </div>
          )
        }
      </CenterGate>
    </AiCenterFrame>
  );
}
