"use client";

import { AiCenterFrame, CenterGate, KV, Mono, Panel, useCenterLoad } from "@/components/ai-center/AiCenterFrame";
import { Notice, fmtDate } from "@/components/training-data/common";
import { Badge } from "@/components/ui/badge";
import { aiCenter } from "@/services/ai-center.service";

const Ok = ({ ok, yes = "OK", no = "Lỗi" }: { ok: boolean | undefined; yes?: string; no?: string }) => (ok ? <Badge variant="success">{yes}</Badge> : <Badge variant="destructive">{no}</Badge>);

export default function AiCenterHealthPage() {
  const state = useCenterLoad(aiCenter.health);
  return (
    <AiCenterFrame title="Sức khỏe hệ thống AI" subtitle="Kiểm tra trực tiếp khi tải trang: cơ sở dữ liệu, Redis/worker, Ollama và công cụ âm thanh. Chỉ đọc.">
      <CenterGate state={state}>
        {(h) => (
          <>
            <div className="flex items-center gap-2 text-sm">Tổng thể: <Ok ok={h.ok} yes="Sẵn sàng" no="Có thành phần lỗi" /> <button onClick={state.reload} className="ml-auto text-xs font-medium text-indigo-700 hover:underline">Kiểm tra lại</button></div>
            <div className="grid gap-4 lg:grid-cols-2">
              <Panel title="Cơ sở dữ liệu">
                <dl>
                  <KV k="Kết nối"><Ok ok={h.database.ok} /> <span className="text-slate-500">{h.database.ms} ms</span></KV>
                  <KV k="Migration đang áp dụng"><Mono>{h.database.revision ?? "—"}</Mono></KV>
                  <KV k="Head của mã nguồn"><Mono>{h.database.code_head ?? "—"}</Mono></KV>
                  <KV k="Đồng bộ">
                    {h.database.in_sync === null || h.database.in_sync === undefined ? (
                      <span className="text-xs text-slate-500">không kiểm tra được từ vai trò runtime (theo thiết kế: bảng alembic_version chỉ dành cho vai trò migration)</span>
                    ) : (
                      <Ok ok={h.database.in_sync} yes="khớp" no="LỆCH" />
                    )}
                  </KV>
                </dl>
              </Panel>
              <Panel title="Redis và worker">
                <dl>
                  <KV k="Redis"><Ok ok={h.redis_and_worker.ok} /></KV>
                  <KV k="Worker đang chạy"><Ok ok={h.redis_and_worker.worker_alive} yes="có heartbeat" no="KHÔNG thấy heartbeat" /></KV>
                  <KV k="Heartbeat gần nhất"><span className="break-all text-xs">{h.redis_and_worker.worker_heartbeat ?? "—"}</span></KV>
                  <KV k="Job đang chờ">{h.redis_and_worker.queue_length ?? "—"}</KV>
                </dl>
              </Panel>
              <Panel title="Ollama / model baseline">
                <dl>
                  <KV k="Kết nối"><Ok ok={h.ollama.ok} /> <span className="text-slate-500">{h.ollama.ms} ms</span></KV>
                  <KV k="Model">{h.ollama.model ?? "—"}</KV>
                  <KV k="Digest đang cài"><Mono>{h.ollama.installed_digest ?? "—"}</Mono></KV>
                  <KV k="Trạng thái baseline">{h.ollama.baseline_status ?? "chưa đăng ký"}</KV>
                  <KV k="Khớp digest đăng ký"><Ok ok={h.ollama.baseline_digest_matches} yes="khớp" no="KHÔNG khớp" /></KV>
                </dl>
              </Panel>
              <Panel title="Âm thanh và nhận dạng giọng nói">
                <dl>
                  <KV k="ffmpeg (API)"><Ok ok={h.local_tools.ffmpeg} yes="có" no="thiếu" /></KV>
                  <KV k="ffprobe (API)"><Ok ok={h.local_tools.ffprobe} yes="có" no="thiếu" /></KV>
                  <KV k="Vosk">{h.local_tools.vosk_model_visible_from_api ? "thấy từ API" : "chạy trong worker"}</KV>
                  <KV k="Speaking 7 ngày">{h.speaking_pipeline_7d.completed ?? 0} hoàn thành · {h.speaking_pipeline_7d.failed ?? 0} thất bại</KV>
                  <KV k="Hoàn thành gần nhất">{fmtDate(h.speaking_pipeline_7d.last_completed)}</KV>
                </dl>
                <p className="mt-2 text-xs text-slate-500">{h.local_tools.vosk_note}</p>
              </Panel>
            </div>
            <Notice kind="info">Trang này không khởi động lại hay thay đổi bất cứ dịch vụ nào.</Notice>
          </>
        )}
      </CenterGate>
    </AiCenterFrame>
  );
}
