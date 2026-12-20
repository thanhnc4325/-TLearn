"use client";

import React, { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { ArrowLeft, FileText, Fingerprint, ShieldCheck } from "lucide-react";
import { authService, ConsentDocument } from "@/services/auth.service";
import { SUMMARY_REVIEWED_VERSION } from "@/components/consent/ConsentCheckboxes";
import { cn } from "@/lib/utils";

/** What the backend says about the legal state of each text. Unknown values are shown as-is and never rephrased as an approval. */
const LEGAL_LABEL: Record<string, string> = {
  draft_pending_owner_legal_review: "Bản nháp chờ rà soát pháp lý",
};

const NAV_LABEL: Record<ConsentDocument["type"], string> = {
  service_processing: "Xử lý dữ liệu để cung cấp dịch vụ học tập",
  ai_training: "Cho phép xem xét dữ liệu để huấn luyện AI",
};

export default function PrivacyPage() {
  const [docs, setDocs] = useState<ConsentDocument[] | null>(null);
  const [error, setError] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [active, setActive] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    authService
      .getConsentDocuments()
      .then((r) => alive && setDocs(r.documents))
      .catch(() => alive && setError(true));
    return () => {
      alive = false;
    };
  }, [attempt]);

  // Content arrives after the page has loaded, so the browser cannot honour a #hash by itself: scroll to it once the sections exist.
  useEffect(() => {
    if (!docs) return;
    const id = window.location.hash.replace("#", "");
    if (id) document.getElementById(id)?.scrollIntoView({ block: "start" });
  }, [docs]);

  // Highlight the section being read (state is set from the observer callback, never synchronously in the effect body).
  useEffect(() => {
    if (!docs) return;
    const io = new IntersectionObserver(
      (entries) => {
        const visible = entries.filter((e) => e.isIntersecting).sort((a, b) => a.boundingClientRect.top - b.boundingClientRect.top)[0];
        if (visible) setActive(visible.target.id);
      },
      { rootMargin: "-20% 0px -60% 0px" },
    );
    docs.forEach((d) => {
      const el = document.getElementById(d.type);
      if (el) io.observe(el);
    });
    return () => io.disconnect();
  }, [docs]);

  const retry = useCallback(() => {
    setError(false);
    setAttempt((n) => n + 1);
  }, []);

  const current = active ?? docs?.[0]?.type ?? null;

  return (
    <div className="bg-slate-50">
      {/* Page header: the legal state is stated first and never implies approval. */}
      <header className="bg-gradient-to-br from-indigo-900 via-indigo-800 to-indigo-900 text-white">
        <div className="mx-auto max-w-6xl px-4 py-10 sm:px-6 sm:py-14 lg:px-8">
          <div>
            <Link href="/login" className="inline-flex items-center gap-1.5 text-sm text-indigo-200 hover:text-white">
              <ArrowLeft className="h-4 w-4" aria-hidden /> Quay lại đăng nhập
            </Link>
          </div>
          <p className="mt-6 inline-flex items-center gap-2 rounded-full bg-amber-100 px-3 py-1 text-[13px] font-semibold text-amber-900" data-testid="legal-status">
            <span className="h-2 w-2 rounded-full bg-amber-500" aria-hidden />
            Bản nháp đang chờ chủ dự án rà soát pháp lý
          </p>
          <h1 className="mt-4 text-3xl font-extrabold tracking-tight sm:text-4xl">Chính sách dữ liệu và đồng ý</h1>
          <p className="mt-3 max-w-2xl text-base leading-relaxed text-indigo-100">
            Trang này trình bày nguyên văn hai văn bản đồng ý riêng biệt. Chỉ văn bản về dịch vụ học tập được hỏi khi đăng nhập hoặc đăng ký. Mỗi văn bản có phiên bản và mã SHA-256 riêng. Văn bản
            chưa được phê duyệt về mặt pháp lý.
          </p>
        </div>
      </header>

      <div className="mx-auto max-w-6xl px-4 py-8 sm:px-6 lg:grid lg:grid-cols-[17rem_minmax(0,1fr)] lg:gap-10 lg:px-8 lg:py-12">
        {/* Consent navigation: a pill bar on small screens, a sticky side list on large ones. */}
        <nav aria-label="Các văn bản đồng ý" className="mb-6 lg:mb-0">
          <div className="lg:sticky lg:top-28">
            <p className="mb-2 hidden text-[13px] font-semibold uppercase tracking-wider text-slate-500 lg:block">Hai văn bản đồng ý</p>
            <ul className="flex flex-col gap-2 sm:flex-row lg:flex-col">
              {(docs ?? []).map((d, i) => (
                <li key={d.type} className="sm:flex-1 lg:flex-none">
                  <a
                    href={`#${d.type}`}
                    aria-current={current === d.type ? "true" : undefined}
                    className={cn(
                      "flex items-start gap-3 rounded-xl border px-3.5 py-3 text-sm font-medium leading-snug transition-colors",
                      current === d.type ? "border-indigo-300 bg-indigo-50 text-indigo-800" : "border-slate-200 bg-white text-slate-700 hover:border-indigo-200 hover:bg-indigo-50/50",
                    )}
                  >
                    <span
                      className={cn(
                        "mt-px flex h-6 w-6 shrink-0 items-center justify-center rounded-full text-[13px] font-bold",
                        current === d.type ? "bg-indigo-600 text-white" : "bg-slate-100 text-slate-600",
                      )}
                      aria-hidden
                    >
                      {i + 1}
                    </span>
                    {NAV_LABEL[d.type] ?? d.title}
                  </a>
                </li>
              ))}
              {!docs && !error && [0, 1].map((i) => <li key={i} className="h-14 animate-pulse rounded-xl bg-slate-200 sm:flex-1" aria-hidden />)}
            </ul>
          </div>
        </nav>

        <main className="min-w-0 space-y-8">
          {error && (
            <div role="alert" className="rounded-xl border border-red-200 bg-red-50 p-4 text-sm text-red-700">
              Không tải được văn bản.{" "}
              <button type="button" onClick={retry} className="font-semibold underline underline-offset-2">
                Thử lại
              </button>
            </div>
          )}
          {!docs && !error && (
            <div className="space-y-4" aria-busy="true" aria-label="Đang tải văn bản">
              {[0, 1].map((i) => (
                <div key={i} className="h-64 animate-pulse rounded-2xl border border-slate-200 bg-white" />
              ))}
            </div>
          )}

          {docs?.map((d, i) => (
            <article key={d.type} id={d.type} aria-labelledby={`${d.type}-title`} className="scroll-mt-28 rounded-2xl border border-slate-200 bg-white p-5 shadow-xs sm:p-8">
              <div className="flex items-start gap-4">
                <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-indigo-50 text-indigo-700" aria-hidden>
                  <FileText className="h-5 w-5" />
                </span>
                <div className="min-w-0">
                  <p className="text-[13px] font-semibold uppercase tracking-wider text-indigo-700">Đồng ý {i + 1}</p>
                  <h2 id={`${d.type}-title`} className="mt-0.5 text-xl font-bold leading-snug tracking-tight text-slate-900 sm:text-2xl">
                    {d.title}
                  </h2>
                </div>
              </div>

              <dl className="mt-5 flex flex-wrap gap-x-6 gap-y-3 border-y border-slate-100 py-4 text-sm">
                <div>
                  <dt className="text-[13px] text-slate-500">Phiên bản</dt>
                  <dd className="mt-0.5 font-semibold text-slate-800">{d.version}</dd>
                </div>
                <div>
                  <dt className="text-[13px] text-slate-500">Trạng thái pháp lý</dt>
                  <dd className="mt-0.5 font-semibold text-amber-800">{LEGAL_LABEL[d.legalStatus] ?? d.legalStatus}</dd>
                </div>
                <div className="min-w-0 basis-full">
                  <dt className="flex items-center gap-1 text-[13px] text-slate-500">
                    <Fingerprint className="h-3.5 w-3.5" aria-hidden /> SHA-256 của đúng văn bản này
                  </dt>
                  <dd className="mt-1">
                    <code className="block break-all rounded-md bg-slate-50 px-2.5 py-1.5 font-mono text-[13px] leading-relaxed text-slate-700">{d.sha256}</code>
                  </dd>
                </div>
              </dl>

              {/* The text is shown exactly as served (its hash covers these characters); only the typography changes. */}
              <div className="mt-6 max-w-[68ch] whitespace-pre-line text-base/8 text-slate-800 sm:text-[17px]/8">{d.body}</div>
            </article>
          ))}

          {docs && <Notes docs={docs} />}
        </main>
      </div>
    </div>
  );
}

function Notes({ docs }: { docs: ConsentDocument[] }) {
  const reviewed = docs.length > 0 && docs.every((d) => d.version === SUMMARY_REVIEWED_VERSION);
  return (
    <section aria-labelledby="notes-title" className="scroll-mt-28 rounded-2xl border border-indigo-200 bg-indigo-50/60 p-5 sm:p-8">
      <h2 id="notes-title" className="flex items-center gap-2 text-lg font-bold text-indigo-900">
        <ShieldCheck className="h-5 w-5" aria-hidden /> Lưu ý khi đọc
      </h2>
      <ul className="mt-4 max-w-[68ch] space-y-4 text-[15px] leading-7 text-slate-800">
        <li>
          <strong className="font-semibold text-slate-900">Hai đồng ý khác nhau.</strong> Đồng ý 1 liên quan đến việc vận hành chức năng học tập. Đồng ý 2 liên quan đến việc cho phép xem xét
          bản ghi âm để cải thiện mô hình AI. Mỗi đồng ý được ghi nhận riêng.
        </li>
        <li>
          <strong className="font-semibold text-slate-900">Khi đăng nhập.</strong> Học viên chỉ cần đồng ý 1 còn hiệu lực; nếu chưa có (lần đầu, đã rút lại hoặc văn bản đổi phiên bản) thì được hỏi khi đăng nhập hoặc đăng ký. Đồng ý 2 không bắt buộc: thiếu hoặc rút lại đồng ý này không ảnh hưởng đến việc đăng nhập và học tập. Giáo viên và quản trị viên không cần tích.
        </li>
        <li>
          <strong className="font-semibold text-slate-900">Rút lại đồng ý.</strong>{" "}
          {reviewed ? (
            <>
              Theo văn bản 1, bạn có thể rút lại trong phần Hồ sơ; khi đó bạn không thể tiếp tục sử dụng dịch vụ. Theo văn bản 2, bạn có thể rút lại bất kỳ lúc nào; việc rút lại có hiệu
              lực cho các lần xử lý sau và dữ liệu đã dùng sẽ được thay thế trong các phiên bản dữ liệu mới theo quy trình thu hồi.
            </>
          ) : (
            <>Cách rút lại được nêu trong từng văn bản ở trên; hãy đọc phần cuối của mỗi văn bản.</>
          )}
        </li>
      </ul>
      <p className="mt-4 max-w-[68ch] text-[13px] leading-relaxed text-slate-600">
        Phần lưu ý chỉ tóm tắt lại các văn bản ở trên. Hãy đọc văn bản đầy đủ để biết chính xác từng nội dung.
      </p>
    </section>
  );
}
