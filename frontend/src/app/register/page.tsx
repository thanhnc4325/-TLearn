"use client";

import React, { useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useAuthStore } from "@/stores/useAuthStore";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { BrandGlyph, BrandWordmark } from "@/components/brand/Brand";
import { ConsentCheckboxes, EMPTY_CONSENTS } from "@/components/consent/ConsentCheckboxes";
import { UserRole } from "@/types/user";

export default function RegisterPage() {
  const router = useRouter();
  const { register } = useAuthStore();
  const [fullName, setFullName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [role, setRole] = useState<UserRole>("student");
  const [isLoading, setIsLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [consents, setConsents] = useState(EMPTY_CONSENTS);
  // Students must tick the service-processing consent (AI training is not asked here); teacher accounts are shown no consent boxes. The backend remains the gate.
  const canSubmit = role !== "student" || consents.serviceProcessing;

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!canSubmit) return; // Enter / programmatic submit can never bypass the disabled button
    setError(null);
    setIsLoading(true);
    try {
      await register(email, password, fullName, role, consents);
      // Every self-registered account (Student or Teacher alike) starts
      // pending_activation (ACCOUNT_ACTIVATION_IMPLEMENTATION_REPORT.md) --
      // always land on the pending-activation experience next, never the
      // normal role dashboard, regardless of which role was chosen above.
      router.push("/pending-activation");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Đăng ký thất bại.");
    } finally {
      setIsLoading(false);
    }
  };

  return (
    <div className="flex min-h-screen">
      {/* Left hero panel — hidden on small screens, matches /login. */}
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
            Bắt đầu hành trình học tập của bạn.
          </h2>
          <p className="text-sm text-indigo-100 leading-relaxed">
            Tạo tài khoản để truy cập bài giảng tương tác, trợ giảng AI và các bài tập được chấm
            điểm tự động.
          </p>
        </div>

        <p className="text-xs text-indigo-300">© 2026 TLearn.</p>
      </div>

      {/* Right panel — register form */}
      <div className="flex flex-1 items-center justify-center bg-slate-50 px-4 py-12">
      <div className="w-full max-w-md space-y-6">
        <div className="text-center space-y-2 lg:hidden">
          <div className="inline-flex h-12 w-12 items-center justify-center rounded-2xl bg-indigo-600 text-white shadow-md shadow-indigo-200">
            <BrandGlyph className="h-7 w-7" />
          </div>
        </div>
        <div className="text-center space-y-1.5">
          <h1 className="text-3xl font-bold tracking-tight text-slate-900">
            Đăng ký tài khoản TLearn
          </h1>
          <p className="text-xs text-slate-500">
            Tham gia cộng đồng học tiếng Anh cùng công nghệ AI tiên tiến
          </p>
        </div>

        <div className="rounded-2xl border border-slate-200 bg-white p-6 sm:p-8 shadow-xs space-y-5">
          <form onSubmit={handleSubmit} className="space-y-4">
            <div className="space-y-1">
              <label className="text-xs font-semibold text-slate-700">Họ và tên của bạn</label>
              <Input
                type="text"
                required
                value={fullName}
                onChange={(e) => setFullName(e.target.value)}
                placeholder="Nguyễn Văn A"
              />
            </div>

            <div className="space-y-1">
              <label className="text-xs font-semibold text-slate-700">Email học tập</label>
              <Input
                type="email"
                required
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                placeholder="name@example.com"
              />
            </div>

            <div className="space-y-1">
              <label className="text-xs font-semibold text-slate-700">Mật khẩu</label>
              <Input
                type="password"
                required
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder="Tối thiểu 8 ký tự"
              />
            </div>

            <div className="space-y-1.5">
              <label className="text-xs font-semibold text-slate-700">Bạn là</label>
              <div className="grid grid-cols-2 gap-2">
                <button
                  type="button"
                  onClick={() => setRole("student")}
                  className={`rounded-lg border px-3 py-2 text-xs font-semibold transition-colors ${
                    role === "student"
                      ? "border-indigo-500 bg-indigo-50 text-indigo-700"
                      : "border-slate-200 text-slate-600 hover:bg-slate-50"
                  }`}
                >
                  Học viên
                </button>
                <button
                  type="button"
                  onClick={() => setRole("teacher")}
                  className={`rounded-lg border px-3 py-2 text-xs font-semibold transition-colors ${
                    role === "teacher"
                      ? "border-indigo-500 bg-indigo-50 text-indigo-700"
                      : "border-slate-200 text-slate-600 hover:bg-slate-50"
                  }`}
                >
                  Giảng viên
                </button>
              </div>
            </div>

            <p className="text-xs text-slate-400 leading-relaxed">
              Tài khoản mới (Học viên hoặc Giảng viên) cần được Quản trị viên kích hoạt trước khi
              dùng đầy đủ chức năng. Sau khi đăng ký, bạn có thể đăng nhập và dùng ngay AI Speaking
              Partner trong lúc chờ kích hoạt.
            </p>

            {role === "student" && <ConsentCheckboxes value={consents} onChange={setConsents} />}

            {error && (
              <p className="rounded-lg bg-red-50 border border-red-200 px-3 py-2 text-xs text-red-600">
                {error}
              </p>
            )}

            <Button
              type="submit"
              disabled={isLoading || !canSubmit}
              className="w-full bg-indigo-600 hover:bg-indigo-700 text-white h-10 shadow-xs mt-2 disabled:cursor-not-allowed disabled:opacity-100 disabled:bg-slate-200 disabled:text-slate-500 disabled:shadow-none disabled:hover:bg-slate-200"
            >
              {isLoading ? "Đang khởi tạo tài khoản..." : "Hoàn tất đăng ký"}
            </Button>
          </form>
        </div>

        <p className="text-center text-xs text-slate-500">
          Đã có tài khoản?{" "}
          <Link href="/login" className="font-semibold text-indigo-600 hover:underline">
            Đăng nhập ngay
          </Link>
        </p>
      </div>
      </div>
    </div>
  );
}

