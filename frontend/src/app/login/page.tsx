"use client";

import React, { Suspense, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useAuthStore } from "@/stores/useAuthStore";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { BrandGlyph, BrandWordmark } from "@/components/brand/Brand";
import { ConsentCheckboxes, EMPTY_CONSENTS } from "@/components/consent/ConsentCheckboxes";
import { ApiError } from "@/services/api-client";

export default function LoginPage() {
  // useSearchParams() requires a Suspense boundary for static prerendering
  // (Next.js App Router requirement) -- the actual form lives below.
  return (
    <Suspense fallback={null}>
      <LoginForm />
    </Suspense>
  );
}

function LoginForm() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const sessionExpired = searchParams?.get("expired") === "1";
  const consentNeeded = searchParams?.get("consent") === "1";
  const { login } = useAuthStore();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [isLoading, setIsLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [consents, setConsents] = useState(EMPTY_CONSENTS);
  const [missing, setMissing] = useState<string[]>([]);
  // The consent boxes appear ONLY after the backend answers 403 consent_required (valid credentials, student without the service-processing consent in effect). Until then the form
  // is just email + password and the ticks are not sent. The backend decides what is missing; nothing here is trusted as proof of consent.
  const [needsConsent, setNeedsConsent] = useState(false);
  const canSubmit = !needsConsent || consents.serviceProcessing;

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!canSubmit) return; // Enter / programmatic submit can never bypass the disabled button
    setError(null);
    setIsLoading(true);
    try {
      await login(email, password, needsConsent ? consents : undefined);
      // Read the just-set user directly off the store (rather than
      // threading a return value through login()) -- by the time this
      // await resolves, useAuthStore's `set()` inside login() has already
      // run, so getState().user reflects the real, backend-authenticated
      // role/accountStatus from this exact login response, never a stale/
      // previous value.
      const loggedInUser = useAuthStore.getState().user;
      // ACCOUNT_ACTIVATION_IMPLEMENTATION_REPORT.md — a pending Student/
      // Teacher never reaches the normal role dashboard, regardless of
      // role, so this check comes first. Admin is never pending in
      // practice, but the check is role-agnostic on purpose (no special
      // case to accidentally get wrong).
      if (loggedInUser?.accountStatus === "pending_activation") {
        router.push("/pending-activation");
      } else if (loggedInUser?.role === "admin") {
        router.push("/admin");
      } else if (loggedInUser?.role === "teacher") {
        router.push("/courses");
      } else {
        router.push("/dashboard");
      }
    } catch (err) {
      if (err instanceof ApiError && err.code === "consent_required") {
        const miss = Array.isArray(err.data?.missing) ? (err.data.missing as string[]) : [];
        const docs = Array.isArray(err.data?.documents) ? (err.data.documents as { type: string; title: string }[]) : [];
        const names = docs.filter((d) => miss.includes(d.type)).map((d) => d.title);
        setMissing(miss);
        setConsents(EMPTY_CONSENTS); // never carry ticks over from an earlier state: the user confirms here, explicitly
        setNeedsConsent(true);
        setError(`Tài khoản học viên cần xác nhận đồng ý để tiếp tục${names.length ? `: ${names.join("; ")}` : ""}. Hãy tích ô bên dưới rồi đăng nhập lại.`);
      } else {
        setError(err instanceof Error ? err.message : "Đăng nhập thất bại.");
      }
    } finally {
      setIsLoading(false);
    }
  };

  return (
    <div className="flex min-h-screen">
      {/* Left hero panel — hidden on small screens, matches the reference
          layout's split-screen auth pattern. */}
      <div className="hidden lg:flex lg:w-1/2 flex-col justify-between bg-gradient-to-br from-indigo-900 via-indigo-800 to-indigo-900 p-10 text-white xl:p-14">
        <div className="flex items-center gap-2.5">
          <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-white/15 text-white">
            <BrandGlyph className="h-6 w-6" />
          </div>
          <span className="text-lg font-bold tracking-tight">
            <BrandWordmark accentClassName="text-indigo-300" />
          </span>
        </div>

        <div className="max-w-md space-y-4">
          <p className="text-xs font-semibold uppercase tracking-wider text-indigo-300">
            Nền tảng học tiếng Anh tích hợp AI
          </p>
          <h2 className="text-3xl xl:text-4xl font-extrabold leading-tight tracking-tight">
            Mỗi bài học, một bước tiến rõ ràng.
          </h2>
          <p className="text-sm text-indigo-100 leading-relaxed">
            Trợ giảng AI theo ngữ cảnh slide, chấm bài Viết &amp; Nói tự động, và phân tích tiến độ
            học tập — tất cả trong một không gian học duy nhất.
          </p>
        </div>

        <p className="text-xs text-indigo-300">© 2026 TLearn.</p>
      </div>

      {/* Right panel — login form */}
      <div className="flex flex-1 items-center justify-center bg-slate-50 px-4 py-12">
        <div className="w-full max-w-md space-y-6">
          {/* Header (mobile logo, shown only when the hero panel is hidden) */}
          <div className="text-center space-y-2 lg:hidden">
            <div className="inline-flex h-12 w-12 items-center justify-center rounded-2xl bg-indigo-600 text-white shadow-md shadow-indigo-200">
              <BrandGlyph className="h-7 w-7" />
            </div>
          </div>
          <div className="text-center space-y-1.5">
            <h1 className="text-3xl font-bold tracking-tight text-slate-900">
              Đăng nhập vào TLearn
            </h1>
            <p className="text-xs text-slate-500">
              Chào mừng bạn quay trở lại với không gian học tập tích hợp AI
            </p>
          </div>

          {/* Card Form */}
          <div className="rounded-2xl border border-slate-200 bg-white p-6 sm:p-8 shadow-xs space-y-5">
            {sessionExpired && (
              <p className="rounded-lg bg-amber-50 border border-amber-200 px-3 py-2 text-xs text-amber-700">
                Phiên đăng nhập của bạn đã hết hạn. Vui lòng đăng nhập lại.
              </p>
            )}
            {consentNeeded && (
              <p className="rounded-lg bg-amber-50 border border-amber-200 px-3 py-2 text-xs text-amber-700">
                Học viên cần đồng ý cho TLearn xử lý dữ liệu để cung cấp dịch vụ học tập.
              </p>
            )}
            <form onSubmit={handleSubmit} className="space-y-4">
              <div className="space-y-1">
                <label className="text-xs font-semibold text-slate-700">Email của bạn</label>
                <Input
                  type="email"
                  required
                  value={email}
                  onChange={(e) => {
                    setEmail(e.target.value);
                    if (needsConsent) {
                      // a different account: what it still has to confirm is unknown until the backend says so again
                      setNeedsConsent(false);
                      setMissing([]);
                      setConsents(EMPTY_CONSENTS);
                      setError(null);
                    }
                  }}
                  placeholder="name@example.com"
                />
              </div>

              <div className="space-y-1">
                <div className="flex items-center justify-between">
                  <label className="text-xs font-semibold text-slate-700">Mật khẩu</label>
                  <Link href="/forgot-password" className="text-xs text-indigo-600 hover:underline">
                    Quên mật khẩu?
                  </Link>
                </div>
                <Input
                  type="password"
                  required
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  placeholder="••••••••"
                />
              </div>

              {needsConsent && <ConsentCheckboxes value={consents} onChange={setConsents} missing={missing} />}

              {error && (
                <p className="rounded-lg bg-red-50 border border-red-200 px-3 py-2 text-xs text-red-600">
                  {error}
                </p>
              )}

              <Button
                type="submit"
                disabled={isLoading || !canSubmit}
                className="w-full bg-indigo-600 hover:bg-indigo-700 text-white h-10 shadow-xs disabled:cursor-not-allowed disabled:opacity-100 disabled:bg-slate-200 disabled:text-slate-500 disabled:shadow-none disabled:hover:bg-slate-200"
              >
                {isLoading ? "Đang xử lý..." : "Đăng nhập"}
              </Button>
            </form>
          </div>

          {/* Footer Link */}
          <p className="text-center text-xs text-slate-500">
            Chưa có tài khoản?{" "}
            <Link href="/register" className="font-semibold text-indigo-600 hover:underline">
              Đăng ký học viên mới
            </Link>
          </p>
        </div>
      </div>
    </div>
  );
}

