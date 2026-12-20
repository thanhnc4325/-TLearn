"use client";

import { useCallback, useState } from "react";
import { EmptyState } from "@/components/dashboard/states";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { fmtDate } from "@/components/training-data/common";
import { LiveView, ReviewStatusBadge, useLive } from "@/features/speaking-review/ReviewParts";
import { GROUPS, gpuText } from "@/features/speaking-review/status";
import { AdminReviewDetail } from "./AdminReviewDetail";
import { formatScore } from "@/lib/score-format";
import { speakingReviewAdmin } from "@/services/speaking-review.service";
import type { ReviewGroup, ReviewOverview } from "@/types/speaking-review";

function Health({ o }: { o: ReviewOverview }) {
  const rows: { label: string; ok: boolean; text: string }[] = [
    { label: "Tự động chuyển bài", ok: o.enabled, text: o.enabled ? `bật từ ${fmtDate(o.enrolFrom)}` : "đang tắt" },
    { label: "Worker", ok: o.worker.alive === true, text: o.worker.alive ? `đang chạy · ${o.worker.ongoing ?? 0} việc đang làm, ${o.worker.queued ?? 0} việc chờ` : "không có tín hiệu" },
    { label: "Mô hình AI", ok: o.ai.reachable, text: !o.ai.reachable ? "Ollama không phản hồi" : `${o.ai.model} · ${o.ai.loaded ? "đã nạp" : "sẽ nạp khi có bài"}` },
    { label: "Nhiệt độ GPU", ok: o.gpu.state === "ok", text: gpuText(o.gpu) },
    { label: "Giáo viên chỉ định", ok: o.teacherAvailable, text: o.teacherAvailable ? "sẵn sàng" : "không hoạt động" },
    { label: "Admin chỉ định", ok: o.adminAvailable, text: o.adminAvailable ? "sẵn sàng" : "không hoạt động" },
    { label: "Đưa dữ liệu vào huấn luyện", ok: !o.production.autoSubmission, text: o.production.autoSubmission ? "ĐANG BẬT" : "tắt" },
  ];
  return (
    <dl className="grid gap-2 rounded-xl border border-slate-200 bg-white p-4 text-sm sm:grid-cols-2 lg:grid-cols-3" data-testid="review-health">
      {rows.map((r) => (
        <div key={r.label} className="flex items-baseline gap-2">
          <span aria-hidden className={`h-2 w-2 shrink-0 rounded-full ${r.ok ? "bg-emerald-500" : "bg-rose-500"}`} />
          <dt className="font-medium text-slate-800">{r.label}:</dt>
          <dd className={r.ok ? "text-slate-600" : "font-semibold text-rose-700"}>{r.text}</dd>
        </div>
      ))}
    </dl>
  );
}

/** Every Speaking submission with its review stage AND, separately, its dataset eligibility. */
export function SpeakingReviewInbox() {
  const [open, setOpen] = useState<string | null>(null);
  const [group, setGroup] = useState<ReviewGroup | null>(null);
  const [page, setPage] = useState(1);
  const overview = useLive(speakingReviewAdmin.overview, () => true, 8000);
  const load = useCallback(() => speakingReviewAdmin.list(group, page), [group, page]);
  const list = useLive(load, () => true, 8000);
  const pick = (g: ReviewGroup | null) => {
    setGroup(g);
    setPage(1);
  };
  return (
    <div className="space-y-5">
      <LiveView state={overview}>
        {(o) => (
          <>
            <Health o={o} />
            <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-5" data-testid="review-totals">
              {[{ key: null, label: "Tổng bài nộp", n: o.total }, ...GROUPS.map((g) => ({ ...g, n: o.groups[g.key] }))].map((c) => {
                const alarm = (c.key === "ai_failed" || c.key === "assignment_failed") && c.n > 0;
                return (
                  <button
                    key={c.label}
                    type="button"
                    aria-pressed={group === c.key}
                    onClick={() => pick(c.key)}
                    className={`rounded-xl border bg-white p-3 text-left transition-colors hover:border-indigo-300 ${group === c.key ? "border-indigo-500 ring-1 ring-indigo-500" : "border-slate-200"}`}
                  >
                    <span className="block text-xs text-slate-600">{c.label}</span>
                    <span className={`text-2xl font-bold ${alarm ? "text-rose-700" : "text-slate-900"}`}>{c.n}</span>
                  </button>
                );
              })}
            </div>
          </>
        )}
      </LiveView>
      <LiveView state={list}>
        {(d) =>
          d.items.length === 0 ? (
            <div className="rounded-xl border border-slate-200 bg-white">
              <EmptyState title="Không có bài nào ở nhóm này" />
            </div>
          ) : (
            <>
              <div className="overflow-x-auto rounded-xl border border-slate-200 bg-white">
                <table className="w-full min-w-[720px] text-left text-sm" data-testid="review-admin-table">
                  <thead className="border-b border-slate-200 text-xs text-slate-500">
                    <tr>
                      {["Chủ đề", "Mã học viên", "Nộp lúc", "Điểm AI", "Trạng thái", "Dataset", ""].map((h, i) => (
                        <th key={i} className="px-4 py-2.5 font-medium">
                          {h}
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {d.items.map((i) => (
                      <tr key={i.submissionId}>
                        <td className="max-w-64 truncate px-4 py-3 font-medium text-slate-900">{i.topic}</td>
                        <td className="whitespace-nowrap px-4 py-3 text-slate-600">{i.studentRef}</td>
                        <td className="whitespace-nowrap px-4 py-3 text-slate-600">{fmtDate(i.submittedAt)}</td>
                        <td className="px-4 py-3 text-slate-900">{i.aiOverall === null ? "—" : formatScore(i.aiOverall)}</td>
                        <td className="px-4 py-3">
                          <ReviewStatusBadge status={i.status} />
                          {i.failureMessage && <p className="mt-1 max-w-72 text-xs text-rose-700">{i.failureMessage}</p>}
                        </td>
                        <td className="px-4 py-3">
                          <Badge variant={i.dataset === "eligible" ? "success" : "outline"} data-testid="review-dataset-state">
                            {i.dataset === "eligible" ? "Đủ điều kiện" : "Chưa đủ điều kiện"}
                          </Badge>
                        </td>
                        <td className="px-4 py-3 text-right">
                          <Button size="sm" variant="outline" onClick={() => setOpen(i.submissionId)}>
                            Mở
                          </Button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              {d.total > d.pageSize && (
                <div className="flex items-center justify-end gap-2 text-xs text-slate-600">
                  <Button size="sm" variant="outline" disabled={page === 1} onClick={() => setPage(page - 1)}>
                    Trang trước
                  </Button>
                  <span>
                    Trang {page} / {Math.ceil(d.total / d.pageSize)}
                  </span>
                  <Button size="sm" variant="outline" disabled={page * d.pageSize >= d.total} onClick={() => setPage(page + 1)}>
                    Trang sau
                  </Button>
                </div>
              )}
            </>
          )
        }
      </LiveView>
      <Dialog
        open={open !== null}
        onOpenChange={(o) => {
          if (o) return;
          setOpen(null);
          overview.reload();
          list.reload();
        }}
      >
        <DialogContent className="max-h-[90vh] max-w-5xl overflow-y-auto">
          <DialogHeader>
            <DialogTitle>Chi tiết bài Speaking</DialogTitle>
            <DialogDescription>Bản ghi âm, transcript, điểm AI, đánh giá của Giáo viên, quyết định và nhật ký.</DialogDescription>
          </DialogHeader>
          {open && <AdminReviewDetail id={open} />}
        </DialogContent>
      </Dialog>
    </div>
  );
}
