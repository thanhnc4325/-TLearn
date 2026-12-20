"use client";

import React, { useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useAuthStore } from "@/stores/useAuthStore";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Mic, Clock, Sparkles } from "lucide-react";
import { Footer } from "@/components/layout/Footer";

// ACCOUNT_ACTIVATION_IMPLEMENTATION_REPORT.md — the one shared landing
// experience for every self-registered account that hasn't been activated
// by an Admin yet, regardless of the role chosen at registration. Reached
// from: (1) right after a successful registration (always, both roles),
// (2) the login redirect for any Student/Teacher whose accountStatus is
// still "pending_activation". An activated account is redirected away
// from here entirely (see effect below) — this page never shows stale
// "pending" messaging to someone who has since been activated.
export default function PendingActivationPage() {
  const router = useRouter();
  const { user, hydrate, logout } = useAuthStore();
  const [isRoleReady, setIsRoleReady] = useState(false);

  useEffect(() => {
    let cancelled = false;
    hydrate().finally(() => {
      if (!cancelled) setIsRoleReady(true);
    });
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (!isRoleReady) return;
    if (!user) {
      router.replace("/login");
      return;
    }
    if (user.accountStatus === "active") {
      // Already activated (e.g. re-opened this page from a stale tab after
      // an Admin activated the account in the meantime) -- send to the
      // normal role destination instead of showing pending messaging.
      router.replace(user.role === "admin" ? "/admin" : user.role === "teacher" ? "/courses" : "/dashboard");
    }
  }, [isRoleReady, user, router]);

  if (!isRoleReady || !user || user.accountStatus !== "pending_activation") {
    return (
      <div className="flex flex-col min-h-screen">
        <div className="flex-1 bg-slate-50 py-16 text-center text-sm text-slate-500">Đang tải...</div>
        <Footer />
      </div>
    );
  }

  return (
    <div className="flex flex-col min-h-screen">
      <div className="flex-1 bg-slate-50 py-14">
        <div className="mx-auto max-w-lg px-4 sm:px-6 lg:px-8 text-center space-y-6">
          <Badge variant="warning" className="text-xs gap-1.5 mx-auto">
            <Clock className="h-3.5 w-3.5" />
            Đang chờ kích hoạt
          </Badge>

          <div className="space-y-2">
            <h1 className="text-2xl font-bold text-slate-900">
              Đăng ký tài khoản thành công!
            </h1>
            <p className="text-sm text-slate-600 leading-relaxed">
              Tài khoản <strong>{user.fullName}</strong> ({user.role === "teacher" ? "Giảng viên" : "Học viên"}) của
              bạn đang chờ Quản trị viên kích hoạt. Trong lúc chờ, bạn chỉ có thể sử dụng chức năng{" "}
              <strong>AI Speaking Partner</strong> — các chức năng khác sẽ mở ra ngay sau khi tài
              khoản được kích hoạt, không cần đăng ký lại.
            </p>
          </div>

          <div className="rounded-2xl border border-indigo-200 bg-white p-6 shadow-xs space-y-3">
            <div className="flex items-center justify-center gap-2 text-indigo-700">
              <Sparkles className="h-5 w-5" />
              <span className="font-bold text-sm">Luyện nói ngay với AI Speaking Partner</span>
            </div>
            <p className="text-xs text-slate-500">
              Tạo phiên hội thoại luyện nói, nhận phản hồi từ AI và xem lại lịch sử luyện tập của
              riêng bạn — không bị giới hạn trong thời gian chờ kích hoạt.
            </p>
            <Link href="/speaking/ai-partner" className="inline-block pt-1">
              <Button size="sm" className="bg-indigo-600 hover:bg-indigo-700 text-white gap-1.5">
                <Mic className="h-4 w-4" />
                Đến AI Speaking Partner
              </Button>
            </Link>
          </div>

          <button
            onClick={logout}
            className="text-xs text-slate-400 hover:text-slate-600 underline"
          >
            Đăng xuất
          </button>
        </div>
      </div>
      <Footer />
    </div>
  );
}
