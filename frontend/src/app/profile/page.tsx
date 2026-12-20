"use client";

import React, { useState } from "react";
import { UserAvatar } from "@/components/ui/user-avatar";
import { useAuthStore } from "@/stores/useAuthStore";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Badge } from "@/components/ui/badge";
import { CheckCircle, Save, KeyRound } from "lucide-react";
import { Footer } from "@/components/layout/Footer";
import { ConsentSettings } from "@/components/consent/ConsentSettings";

export default function ProfilePage() {
  const { user, updateProfile, changePassword } = useAuthStore();

  // Derived, not synced by an effect: the edited value wins, otherwise the profile's current name.
  const [editedName, setName] = useState<string | null>(null);
  const name = editedName ?? user?.fullName ?? "";

  const [isSavingProfile, setIsSavingProfile] = useState(false);
  const [profileError, setProfileError] = useState<string | null>(null);
  const [savedSuccess, setSavedSuccess] = useState(false);

  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [isChangingPassword, setIsChangingPassword] = useState(false);
  const [passwordError, setPasswordError] = useState<string | null>(null);
  const [passwordSuccess, setPasswordSuccess] = useState(false);

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    setIsSavingProfile(true);
    setProfileError(null);
    try {
      await updateProfile(name);
      setSavedSuccess(true);
      setTimeout(() => setSavedSuccess(false), 2000);
    } catch (err) {
      setProfileError(err instanceof Error ? err.message : "Không thể cập nhật hồ sơ.");
    } finally {
      setIsSavingProfile(false);
    }
  };

  const handleChangePassword = async (e: React.FormEvent) => {
    e.preventDefault();
    setIsChangingPassword(true);
    setPasswordError(null);
    setPasswordSuccess(false);
    try {
      await changePassword(currentPassword, newPassword);
      setCurrentPassword("");
      setNewPassword("");
      setPasswordSuccess(true);
      setTimeout(() => setPasswordSuccess(false), 2000);
    } catch (err) {
      setPasswordError(err instanceof Error ? err.message : "Không thể đổi mật khẩu.");
    } finally {
      setIsChangingPassword(false);
    }
  };

  return (
    <div className="flex flex-col min-h-screen">
      <div className="flex-1 bg-slate-50 py-10">
        <div className="mx-auto max-w-4xl px-4 sm:px-6 lg:px-8 space-y-6">
          <div className="border-b border-slate-200 pb-4">
            <h1 className="text-3xl font-bold tracking-tight text-slate-900">
              Hồ Sơ Cá Nhân & Cài Đặt
            </h1>
            <p className="text-xs text-slate-500 mt-1">
              Quản lý thông tin tài khoản, vai trò và tiến độ học tập trên TLearn
            </p>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-3 gap-6">
            {/* Left Card: Avatar & Role Switcher */}
            <div className="rounded-xl border border-slate-200 bg-white p-6 shadow-xs flex flex-col items-center text-center space-y-4">
              <UserAvatar name={user?.fullName} role={user?.role} avatarUrl={user?.avatarUrl} size="xl" />
              <div>
                <h3 className="font-bold text-slate-900 text-base">{user?.fullName}</h3>
                <p className="text-xs text-slate-400">{user?.email}</p>
                <div className="mt-2">
                  <Badge variant="default" className="capitalize text-xs">
                    Vai trò: {user?.role}
                  </Badge>
                </div>
              </div>
            </div>

            {/* Right 2 Cols: Form Edit */}
            <div className="md:col-span-2 rounded-xl border border-slate-200 bg-white p-6 shadow-xs space-y-6">
              <form onSubmit={handleSave} className="space-y-4">
                <h3 className="font-bold text-slate-900 text-lg">Thông tin cơ bản</h3>

                <div className="space-y-1">
                  <label className="text-xs font-semibold text-slate-700">Họ và tên</label>
                  <Input
                    type="text"
                    value={name}
                    onChange={(e) => setName(e.target.value)}
                  />
                </div>

                <div className="space-y-1">
                  <label className="text-xs font-semibold text-slate-700">Email (Không thể thay đổi)</label>
                  <Input
                    type="email"
                    disabled
                    value={user?.email || ""}
                    className="bg-slate-50 text-slate-400 cursor-not-allowed"
                  />
                </div>

                {profileError && <p className="text-xs text-red-600">{profileError}</p>}

                <div className="pt-2 flex items-center justify-between">
                  <Button
                    type="submit"
                    size="sm"
                    disabled={isSavingProfile || name.trim().length === 0}
                    className="bg-indigo-600 hover:bg-indigo-700 text-white gap-1.5"
                  >
                    <Save className="h-4 w-4" /> {isSavingProfile ? "Đang lưu..." : "Lưu thông tin"}
                  </Button>

                  {savedSuccess && (
                    <span className="flex items-center gap-1 text-xs text-emerald-600 font-semibold">
                      <CheckCircle className="h-3.5 w-3.5" /> Đã cập nhật thành công!
                    </span>
                  )}
                </div>
              </form>

              <form onSubmit={handleChangePassword} className="border-t border-slate-100 pt-5 space-y-3">
                <h3 className="font-bold text-slate-900 text-lg">Đổi mật khẩu</h3>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                  <Input
                    type="password"
                    placeholder="Mật khẩu hiện tại"
                    value={currentPassword}
                    onChange={(e) => setCurrentPassword(e.target.value)}
                  />
                  <Input
                    type="password"
                    placeholder="Mật khẩu mới (tối thiểu 8 ký tự)"
                    value={newPassword}
                    onChange={(e) => setNewPassword(e.target.value)}
                  />
                </div>
                {passwordError && <p className="text-xs text-red-600">{passwordError}</p>}
                <div className="flex items-center gap-3">
                  <Button
                    type="submit"
                    variant="outline"
                    size="sm"
                    disabled={isChangingPassword || !currentPassword || newPassword.length < 8}
                    className="text-xs gap-1.5"
                  >
                    <KeyRound className="h-3.5 w-3.5" />
                    {isChangingPassword ? "Đang cập nhật..." : "Cập nhật mật khẩu"}
                  </Button>
                  {passwordSuccess && (
                    <span className="flex items-center gap-1 text-xs text-emerald-600 font-semibold">
                      <CheckCircle className="h-3.5 w-3.5" /> Đã đổi mật khẩu thành công!
                    </span>
                  )}
                </div>
              </form>

              {user?.role === "student" && <ConsentSettings />}
            </div>
          </div>
        </div>
      </div>
      <Footer />
    </div>
  );
}
