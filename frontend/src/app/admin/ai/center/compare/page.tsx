"use client";

import { useState } from "react";
import { EmptyState } from "@/components/dashboard/states";
import { AiCenterFrame, CenterGate, KV, Mono, Panel, RunBadge, short, useCenterLoad } from "@/components/ai-center/AiCenterFrame";
import { Notice, errMsg } from "@/components/training-data/common";
import { Button } from "@/components/ui/button";
import { aiCenter } from "@/services/ai-center.service";
import type { EvaluationRunRow } from "@/types/ai-center";

type Compared = Awaited<ReturnType<typeof aiCenter.compare>>;
type Num = number | null | undefined;
const f = (v: Num, d = 2) => (v === null || v === undefined ? "—" : v.toFixed(d));
const pct = (v: Num) => (v === null || v === undefined ? "—" : `${(v * 100).toFixed(1)}%`);
const DIMS = ["content", "grammar", "vocabulary", "fluency"] as const;

/** Reads one side's metrics defensively: figures a run did not record show as "—", never as 0. */
function read(m: Record<string, unknown>) {
  const agr = ((m.agreement_with_human_gold ?? m.agreement_with_pseudo_labels) ?? null) as Record<string, unknown> | null;
  const lat = (m.latency_ms ?? null) as { mean?: Num; p50?: Num; p95?: Num } | null;
  const val = (m.validator_compliance ?? null) as { rate?: Num } | null;
  const dim = (k: string) => ((agr?.[k] ?? {}) as Record<string, Num>);
  return {
    kind: m.agreement_with_human_gold ? "gold (người)" : m.agreement_with_pseudo_labels ? "silver (nhãn model)" : "—",
    n: m.n as Num, scored: m.scored as Num, failed: m.missing_or_failed as Num, malformed: m.malformed as Num,
    valid: val?.rate, lat,
    mae: agr?.total_mean_abs_error as Num, rmse: agr?.total_rmse as Num, pearson: agr?.total_pearson as Num, spearman: agr?.total_spearman as Num,
    within: agr?.total_within_tolerance as Num, exact: agr?.total_exact_agreement as Num,
    dMae: dim("per_dimension_mean_abs_error"), dRmse: dim("per_dimension_rmse"), dPearson: dim("per_dimension_pearson"),
  };
}

function Row({ label, a, b, fmt = f }: { label: string; a: Num; b: Num; fmt?: (v: Num) => string }) {
  return (
    <tr className="border-t border-slate-100">
      <td className="py-1 pr-3 text-slate-600">{label}</td>
      <td className="pr-3 tabular-nums">{fmt(a)}</td>
      <td className="pr-3 tabular-nums">{fmt(b)}</td>
    </tr>
  );
}

function Result({ r }: { r: Compared }) {
  const c = read(r.candidate.metrics as Record<string, unknown>);
  const b = read(r.baseline.metrics as Record<string, unknown>);
  return (
    <div className="space-y-3" data-testid="compare-result">
      <Panel title="Điều kiện so sánh (phải giống nhau)">
        <dl>
          <KV k="Dataset version"><Mono>{short(r.same.dataset_version_id)}</Mono></KV>
          <KV k="Split">{r.same.split}</KV>
          <KV k="Cấu hình đánh giá"><Mono>{short(r.same.eval_config_sha256, 12)}</Mono></KV>
          <KV k="Loại nhãn tham chiếu">{r.same.label_kind} — {c.kind}</KV>
        </dl>
      </Panel>
      <Panel title="Số liệu">
        <div className="max-w-full overflow-x-auto">
          <table className="w-full text-left text-xs">
            <caption className="sr-only">So sánh candidate với baseline</caption>
            <thead className="text-slate-500"><tr><th className="py-1 pr-3">Chỉ số</th><th className="pr-3">Candidate · {r.candidate.run.subject_ref}</th><th className="pr-3">Baseline · {r.baseline.run.subject_ref}</th></tr></thead>
            <tbody>
              <Row label="Số mục / chấm được" a={c.scored} b={b.scored} fmt={(v) => (v ?? "—").toString()} />
              <Row label="Lỗi / thiếu kết quả" a={c.failed} b={b.failed} fmt={(v) => (v ?? "—").toString()} />
              <Row label="Sai định dạng rubric" a={c.malformed} b={b.malformed} fmt={(v) => (v ?? "—").toString()} />
              <Row label="Tỉ lệ đầu ra hợp lệ" a={c.valid} b={b.valid} fmt={pct} />
              <Row label="MAE tổng (điểm /100)" a={c.mae} b={b.mae} />
              <Row label="RMSE tổng" a={c.rmse} b={b.rmse} />
              <Row label="Pearson (tổng)" a={c.pearson} b={b.pearson} />
              <Row label="Spearman (tổng)" a={c.spearman} b={b.spearman} />
              <Row label="Trong ngưỡng 10%" a={c.within} b={b.within} fmt={pct} />
              <Row label="Khớp tuyệt đối" a={c.exact} b={b.exact} fmt={pct} />
              {DIMS.map((d) => <Row key={d} label={`MAE ${d}`} a={c.dMae[d]} b={b.dMae[d]} />)}
              {DIMS.map((d) => <Row key={`r${d}`} label={`RMSE ${d}`} a={c.dRmse[d]} b={b.dRmse[d]} />)}
              <Row label="Độ trễ p50 (ms)" a={c.lat?.p50} b={b.lat?.p50} fmt={(v) => f(v, 0)} />
              <Row label="Độ trễ p95 (ms)" a={c.lat?.p95} b={b.lat?.p95} fmt={(v) => f(v, 0)} />
            </tbody>
          </table>
        </div>
        <p className="mt-2 text-xs text-slate-500">&quot;—&quot; nghĩa là run không ghi nhận chỉ số này (không phải 0). Mẫu nhỏ chỉ mang tính tham khảo.</p>
      </Panel>
      <Notice kind="info">Trang này chỉ hiển thị số liệu đã lưu. Nó không kết luận model nào tốt hơn, không phê duyệt, không kích hoạt và không đổi model đang phục vụ. Ngưỡng chấp nhận chính thức chưa được chủ dự án phê duyệt.</Notice>
    </div>
  );
}

export default function AiCenterComparePage() {
  const runs = useCenterLoad(aiCenter.evaluations);
  const [cand, setCand] = useState("");
  const [base, setBase] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [res, setRes] = useState<Compared | null>(null);

  async function go() {
    setBusy(true);
    setErr(null);
    setRes(null);
    try {
      setRes(await aiCenter.compare(cand, base));
    } catch (e) {
      setErr(errMsg(e));
    } finally {
      setBusy(false);
    }
  }

  const label = (r: EvaluationRunRow) => `${r.subject_ref} · ${r.split} · ${r.item_count ?? "?"} mục · ${r.label_kind} · ${short(r.id)}`;
  return (
    <AiCenterFrame title="So sánh model" subtitle="So hai evaluation run đã hoàn tất trên cùng dataset, split và cấu hình. Chỉ đọc.">
      <CenterGate state={runs}>
        {(d) => {
          const done = d.runs.filter((r) => r.status === "completed");
          const cands = done.filter((r) => !r.is_baseline);
          const bases = done.filter((r) => r.is_baseline);
          if (cands.length === 0 || bases.length === 0) {
            return (
              <EmptyState
                title="Chưa có cặp run để so sánh"
                description="Cần ít nhất một run candidate và một run baseline đã hoàn tất trên cùng dataset. Run được tạo bởi evaluation runner trên máy vận hành sau khi Admin gửi yêu cầu ở mục Evaluation; chưa có dữ liệu thì không có gì để hiển thị."
              />
            );
          }
          return (
            <>
              <Panel title="Chọn hai run">
                <div className="grid gap-3 sm:grid-cols-2">
                  <label className="text-xs">Candidate
                    <select className="mt-1 w-full rounded border border-slate-300 px-2 py-1" value={cand} onChange={(e) => setCand(e.target.value)} data-testid="compare-candidate">
                      <option value="">— chọn —</option>{cands.map((r) => <option key={r.id} value={r.id}>{label(r)}</option>)}
                    </select>
                  </label>
                  <label className="text-xs">Baseline
                    <select className="mt-1 w-full rounded border border-slate-300 px-2 py-1" value={base} onChange={(e) => setBase(e.target.value)} data-testid="compare-baseline">
                      <option value="">— chọn —</option>{bases.map((r) => <option key={r.id} value={r.id}>{label(r)}</option>)}
                    </select>
                  </label>
                </div>
                <div className="mt-3 flex items-center gap-3">
                  <Button size="sm" disabled={!cand || !base || busy} onClick={go}>{busy ? "Đang so sánh…" : "So sánh"}</Button>
                  {cand && <span className="text-xs text-slate-500"><RunBadge status={cands.find((r) => r.id === cand)?.verdict ?? "—"} /></span>}
                </div>
                {err && <p role="alert" className="mt-2 rounded border border-rose-200 bg-rose-50 p-2 text-xs text-rose-800">{err}</p>}
              </Panel>
              {res && <Result r={res} />}
            </>
          );
        }}
      </CenterGate>
    </AiCenterFrame>
  );
}
