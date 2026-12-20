"use client";

import React, { useEffect, useRef, useState } from "react";
import { UserAvatar } from "@/components/ui/user-avatar";
import Link from "next/link";
import { useAuthStore } from "@/stores/useAuthStore";
import { adminService } from "@/services/admin.service";
import { ApiError } from "@/services/api-client";
import { AccountDeletionCheck, AdminUser } from "@/types/admin";
import { AccountStatus, UserRole } from "@/types/user";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Input } from "@/components/ui/input";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogDescription,
  DialogFooter,
} from "@/components/ui/dialog";
import { UserPlus, Search, Trash2 } from "lucide-react";
import { AdminPageNotice, AdminShell } from "@/components/dashboard/AdminShell";
import { DataTable, type Column } from "@/components/dashboard/DataTable";
import { EmptyState, ErrorState, LoadingState } from "@/components/dashboard/states";
import { newUuid } from "@/lib/uuid";
import {
  allowedCountRows,
  blockedCountRows,
  canChangeAccountState,
  canOfferDeletion,
  emailConfirmationMatches,
  isConfirmedDeletion,
} from "@/lib/account-deletion";

const SELECT_CLASS =
  "h-9 rounded-md border border-slate-200 bg-white px-2.5 text-xs shadow-sm focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-indigo-500";

const ROLE_LABELS: Record<UserRole, string> = {
  student: "Học viên",
  teacher: "Giảng viên",
  admin: "Quản trị viên",
};

const ACCOUNT_STATUS_LABELS: Record<AccountStatus, string> = {
  pending_activation: "Chờ kích hoạt",
  active: "Đã kích hoạt",
};

export default function AdminUsersPage() {
  const { user, hydrate } = useAuthStore();
  const isAdmin = user?.role === "admin";

  const [isRoleReady, setIsRoleReady] = useState(false);
  const [users, setUsers] = useState<AdminUser[]>([]);
  const [totalPages, setTotalPages] = useState(1);
  const [totalItems, setTotalItems] = useState(0);
  const [page, setPage] = useState(1);
  const [search, setSearch] = useState("");
  const [roleFilter, setRoleFilter] = useState<UserRole | "">("");
  const [accountStatusFilter, setAccountStatusFilter] = useState<AccountStatus | "">(() => {
    // Deep link like /admin/users?accountStatus=pending_activation (Admin
    // dashboard "Chờ kích hoạt" card). Plain window.location read so the page
    // needs no Suspense boundary; the page renders a loading shell until the
    // role is ready, so the initial value never shows in server markup.
    if (typeof window === "undefined") return "";
    const initial = new URLSearchParams(window.location.search).get("accountStatus");
    return initial === "pending_activation" || initial === "active" ? initial : "";
  });
  const [isFetching, setIsFetching] = useState(true);
  // Which filter/page combination the shown rows belong to; loading is derived
  // from it so the effect never has to set state synchronously.
  const [loadedKey, setLoadedKey] = useState<string | null>(null);
  const filterKey = `${page}|${roleFilter}|${accountStatusFilter}`;
  const isLoading = isFetching || loadedKey !== filterKey;
  const [error, setError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [actionSuccess, setActionSuccess] = useState<string | null>(null);
  const [savingUserId, setSavingUserId] = useState<string | null>(null);

  // Confirmation dialog before changing activation status (task requirement
  // §3.7) -- holds the target user + the status we're about to set, so the
  // dialog's own confirm button knows exactly what to execute.
  const [activationTarget, setActivationTarget] = useState<AdminUser | null>(null);
  const [activationError, setActivationError] = useState<string | null>(null);
  const [isActivationSaving, setIsActivationSaving] = useState(false);

  // Confirmation for the other sensitive actions (role change, lock/unlock):
  // the row controls only *request* the change; nothing is sent until the
  // admin confirms in the dialog.
  const [pendingChange, setPendingChange] = useState<
    { kind: "role"; user: AdminUser; role: UserRole } | { kind: "lock"; user: AdminUser } | null
  >(null);
  const [isChangeSaving, setIsChangeSaving] = useState(false);

  // Admin account deletion (owner decisions D1-D6). The UI only displays what the server decides: every check is repeated
  // server-side and, finally, by the database function. `deletionEnabled` comes from the server (feature flag, default OFF).
  const [deletionEnabled, setDeletionEnabled] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<AdminUser | null>(null);
  const [deleteCheck, setDeleteCheck] = useState<AccountDeletionCheck | null>(null);
  const [deleteCheckError, setDeleteCheckError] = useState<string | null>(null);
  const [isDeleteChecking, setIsDeleteChecking] = useState(false);
  const [deleteConfirmEmail, setDeleteConfirmEmail] = useState("");
  const [isDeleting, setIsDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState<{ message: string; recommendation?: string } | null>(null);
  // One operation id per attempt: reused only when the request got NO answer (network), so a retry is idempotent on the server.
  const deleteOperationId = useRef<string>("");

  const [isCreateOpen, setIsCreateOpen] = useState(false);
  const [newEmail, setNewEmail] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [newFullName, setNewFullName] = useState("");
  const [newRole, setNewRole] = useState<UserRole>("teacher");
  const [isCreating, setIsCreating] = useState(false);
  const [createError, setCreateError] = useState<string | null>(null);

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

  const fetchUsers = () => {
    const requestKey = filterKey;
    adminService
      .listUsers({
        search: search || undefined,
        role: roleFilter || undefined,
        accountStatus: accountStatusFilter || undefined,
        page,
        pageSize: 10,
      })
      .then((result) => {
        setError(null);
        setUsers(result.items);
        setTotalPages(result.pageInfo.totalPages);
        setTotalItems(result.pageInfo.totalItems);
      })
      .catch((err) => {
        setError(err instanceof Error ? err.message : "Không thể tải danh sách người dùng.");
      })
      .finally(() => {
        setIsFetching(false);
        setLoadedKey(requestKey);
      });
  };

  // Explicit user actions show the loading state; the effect (filter/page
  // change) relies on the derived `isLoading` instead of setting state.
  const loadUsers = () => {
    setIsFetching(true);
    fetchUsers();
  };

  useEffect(() => {
    if (!isRoleReady || !isAdmin) return;
    fetchUsers();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isRoleReady, isAdmin, page, roleFilter, accountStatusFilter]);

  useEffect(() => {
    if (!isRoleReady || !isAdmin) return;
    let cancelled = false;
    adminService
      .getAccountDeletionStatus()
      .then((s) => {
        if (!cancelled) setDeletionEnabled(s.enabled === true);
      })
      .catch(() => {
        if (!cancelled) setDeletionEnabled(false);
      });
    return () => {
      cancelled = true;
    };
  }, [isRoleReady, isAdmin]);

  const handleSearchSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    setPage(1);
    loadUsers();
  };

  const handleRoleChange = async (targetUser: AdminUser, role: UserRole) => {
    setSavingUserId(targetUser.id);
    setActionError(null);
    try {
      const updated = await adminService.updateUser(targetUser.id, { role });
      setUsers((prev) => prev.map((u) => (u.id === updated.id ? updated : u)));
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "Không thể cập nhật vai trò.");
    } finally {
      setSavingUserId(null);
    }
  };

  const handleToggleActive = async (targetUser: AdminUser) => {
    setSavingUserId(targetUser.id);
    setActionError(null);
    try {
      const updated = await adminService.updateUser(targetUser.id, { isActive: !targetUser.isActive });
      setUsers((prev) => prev.map((u) => (u.id === updated.id ? updated : u)));
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "Không thể cập nhật trạng thái tài khoản.");
    } finally {
      setSavingUserId(null);
    }
  };

  const confirmPendingChange = async () => {
    if (!pendingChange) return;
    setIsChangeSaving(true);
    try {
      if (pendingChange.kind === "role") await handleRoleChange(pendingChange.user, pendingChange.role);
      else await handleToggleActive(pendingChange.user);
    } finally {
      setIsChangeSaving(false);
      setPendingChange(null);
    }
  };

  const startActivationChange = (targetUser: AdminUser) => {
    setActivationError(null);
    setActivationTarget(targetUser);
  };

  const nextAccountStatus = (current: AccountStatus): AccountStatus =>
    current === "pending_activation" ? "active" : "pending_activation";

  const confirmActivationChange = async () => {
    if (!activationTarget) return;
    const target = nextAccountStatus(activationTarget.accountStatus);
    setIsActivationSaving(true);
    setActivationError(null);
    try {
      const updated = await adminService.updateUser(activationTarget.id, { accountStatus: target });
      setUsers((prev) => prev.map((u) => (u.id === updated.id ? updated : u)));
      setActionSuccess(
        target === "active"
          ? `Đã kích hoạt tài khoản "${updated.fullName}".`
          : `Đã hạn chế lại tài khoản "${updated.fullName}" (chỉ còn dùng được AI Speaking Partner).`
      );
      setTimeout(() => setActionSuccess(null), 4000);
      setActivationTarget(null);
    } catch (err) {
      setActivationError(
        err instanceof Error ? err.message : "Không thể cập nhật trạng thái kích hoạt."
      );
    } finally {
      setIsActivationSaving(false);
    }
  };

  const runDeletionCheck = async (target: AdminUser): Promise<AccountDeletionCheck | null> => {
    setIsDeleteChecking(true);
    setDeleteCheckError(null);
    try {
      const result = await adminService.checkUserDeletion(target.id);
      setDeleteCheck(result);
      return result;
    } catch (err) {
      setDeleteCheck(null);
      setDeleteCheckError(err instanceof Error ? err.message : "Không thể kiểm tra điều kiện xóa tài khoản.");
      return null;
    } finally {
      setIsDeleteChecking(false);
    }
  };

  const startDeletion = (target: AdminUser) => {
    setDeleteTarget(target);
    setDeleteCheck(null);
    setDeleteConfirmEmail("");
    setDeleteError(null);
    deleteOperationId.current = newUuid();
    void runDeletionCheck(target);
  };

  const closeDeletion = () => {
    if (isDeleting) return;
    setDeleteTarget(null);
    setDeleteCheck(null);
    setDeleteCheckError(null);
    setDeleteConfirmEmail("");
    setDeleteError(null);
  };

  const confirmDeletion = async () => {
    const target = deleteTarget;
    if (!target || isDeleting) return;
    setIsDeleting(true);
    setSavingUserId(target.id);
    setDeleteError(null);
    try {
      // Re-validate immediately before executing; the server validates again inside its own transaction.
      const fresh = await runDeletionCheck(target);
      if (!fresh || fresh.status !== "eligible") return;
      if (!emailConfirmationMatches(deleteConfirmEmail, fresh.email)) {
        setDeleteError({ message: "Email xác nhận không khớp. Hãy nhập chính xác email của tài khoản." });
        return;
      }
      const result = await adminService.deleteUser(target.id, {
        confirmEmail: deleteConfirmEmail.trim(),
        operationId: deleteOperationId.current || newUuid(),
      });
      if (!isConfirmedDeletion(result)) {
        setDeleteError({ message: "Máy chủ chưa xác nhận việc xóa. Hãy tải lại danh sách để kiểm tra." });
        return;
      }
      setUsers((prev) => prev.filter((u) => u.id !== target.id));
      setTotalItems((n) => Math.max(0, n - 1));
      setActionSuccess(`Đã xóa tài khoản ${fresh.email}.`);
      setTimeout(() => setActionSuccess(null), 5000);
      setDeleteTarget(null);
      setDeleteCheck(null);
      setDeleteConfirmEmail("");
      fetchUsers(); // reload the list from the server (the row above is only removed optimistically)
    } catch (err) {
      if (err instanceof ApiError) {
        // The server answered: this attempt is finished (its outcome is audited). A new attempt gets a new operation id.
        deleteOperationId.current = newUuid();
        const recommendation = typeof err.data?.recommendation === "string" ? err.data.recommendation : undefined;
        setDeleteError({ message: err.message, recommendation });
        if (err.status === 409) void runDeletionCheck(target);
      } else {
        setDeleteError({
          message: "Không nhận được phản hồi từ máy chủ. Nhấn “Xóa vĩnh viễn” lần nữa để thử lại an toàn (yêu cầu sẽ không bị thực hiện hai lần).",
        });
      }
    } finally {
      setIsDeleting(false);
      setSavingUserId(null);
    }
  };

  const switchFromDeletion = (target: AdminUser, kind: "lock" | "restrict") => {
    setDeleteTarget(null);
    setDeleteCheck(null);
    setDeleteConfirmEmail("");
    setDeleteError(null);
    if (kind === "lock") setPendingChange({ kind: "lock", user: target });
    else startActivationChange(target);
  };

  const handleCreateUser = async (e: React.FormEvent) => {
    e.preventDefault();
    setIsCreating(true);
    setCreateError(null);
    try {
      await adminService.createUser({
        email: newEmail,
        password: newPassword,
        fullName: newFullName,
        role: newRole,
      });
      setIsCreateOpen(false);
      setNewEmail("");
      setNewPassword("");
      setNewFullName("");
      setNewRole("teacher");
      setPage(1);
      loadUsers();
    } catch (err) {
      setCreateError(err instanceof Error ? err.message : "Không thể tạo tài khoản.");
    } finally {
      setIsCreating(false);
    }
  };

  if (!isRoleReady || (isAdmin && isLoading && users.length === 0 && !error)) {
    return <AdminPageNotice>Đang tải...</AdminPageNotice>;
  }

  if (!isAdmin) {
    return (
      <AdminPageNotice>
        <h1 className="text-2xl font-bold text-slate-900">Trang này dành cho quản trị viên</h1>
        <Link href="/courses" className="inline-block pt-2">
          <Button size="sm" className="bg-indigo-600 text-white hover:bg-indigo-700">
            Đến danh sách khóa học
          </Button>
        </Link>
      </AdminPageNotice>
    );
  }

  // Shared cell renderers: the desktop table and the mobile cards render the same
  // controls, so behaviour (confirmation dialogs, disabled-while-saving) is identical.
  const renderUserIdentity = (u: AdminUser) => (
    <div className="flex min-w-0 items-center gap-3">
      <UserAvatar name={u.fullName} role={u.role} avatarUrl={u.avatarUrl} size="sm" decorative />
      <div className="min-w-0">
        <p className="truncate font-semibold text-slate-900" title={u.fullName}>
          {u.fullName}
        </p>
        <p className="truncate text-xs text-slate-500" title={u.email}>
          {u.email}
        </p>
      </div>
    </div>
  );

  const renderRoleSelect = (u: AdminUser) => (
    <select
      aria-label={`Vai trò của ${u.fullName}`}
      className={`${SELECT_CLASS} w-full`}
      value={u.role}
      disabled={savingUserId === u.id || !canChangeAccountState(u)}
      title={canChangeAccountState(u) ? undefined : "Tài khoản quản trị chính: không thể đổi vai trò"}
      onChange={(e) => setPendingChange({ kind: "role", user: u, role: e.target.value as UserRole })}
    >
      <option value="student">{ROLE_LABELS.student}</option>
      <option value="teacher">{ROLE_LABELS.teacher}</option>
      <option value="admin">{ROLE_LABELS.admin}</option>
    </select>
  );

  const renderAccountBadge = (u: AdminUser) => (
    <Badge variant={u.isActive ? "success" : "destructive"} className="whitespace-nowrap text-xs">
      {u.isActive ? "Đang hoạt động" : "Đã khóa"}
    </Badge>
  );

  const renderActivationBadge = (u: AdminUser) =>
    u.role === "admin" ? (
      <span className="whitespace-nowrap text-xs text-slate-400" title="Quản trị viên không cần kích hoạt">
        Không áp dụng
      </span>
    ) : (
      <Badge variant={u.accountStatus === "active" ? "success" : "warning"} className="whitespace-nowrap text-xs">
        {ACCOUNT_STATUS_LABELS[u.accountStatus]}
      </Badge>
    );

  const renderActionButtons = (u: AdminUser) => (
    <>
      {u.role !== "admin" ? (
        <Button
          size="sm"
          variant="outline"
          disabled={savingUserId === u.id}
          onClick={() => startActivationChange(u)}
          className="h-8 w-28 whitespace-nowrap text-xs"
        >
          {u.accountStatus === "pending_activation" ? "Kích hoạt" : "Hạn chế lại"}
        </Button>
      ) : (
        <span aria-hidden className="hidden w-28 md:block" />
      )}
      {canChangeAccountState(u) ? (
        <Button
          size="sm"
          variant="outline"
          disabled={savingUserId === u.id}
          onClick={() => setPendingChange({ kind: "lock", user: u })}
          className={`h-8 w-24 whitespace-nowrap text-xs ${u.isActive ? "text-red-700 hover:text-red-800" : ""}`}
        >
          {u.isActive ? "Khóa" : "Mở khóa"}
        </Button>
      ) : (
        <span className="w-24 whitespace-nowrap text-center text-xs text-slate-400" title="Tài khoản quản trị chính được bảo vệ">
          Được bảo vệ
        </span>
      )}
      {deletionEnabled &&
        (canOfferDeletion(u, user?.id, deletionEnabled) ? (
          <Button
            size="sm"
            variant="outline"
            disabled={savingUserId === u.id}
            onClick={() => startDeletion(u)}
            aria-label={`Xóa tài khoản ${u.email}`}
            className="h-8 w-20 gap-1 whitespace-nowrap border-red-300 text-xs text-red-700 hover:bg-red-50 hover:text-red-800"
          >
            <Trash2 className="h-3.5 w-3.5" aria-hidden />
            Xóa
          </Button>
        ) : (
          <span aria-hidden className="hidden w-20 md:block" />
        ))}
    </>
  );

  // Widths are fixed per column (table-fixed), so badges never wrap word-by-word and the
  // actions column keeps one stable width; the name/email column takes the remaining space.
  const columns: Column<AdminUser>[] = [
    { key: "user", header: "Người dùng", render: (u) => renderUserIdentity(u) },
    { key: "role", header: "Vai trò", className: "w-36", render: (u) => renderRoleSelect(u) },
    { key: "status", header: "Tài khoản", className: "w-36 whitespace-nowrap", render: (u) => renderAccountBadge(u) },
    {
      key: "activation",
      header: "Kích hoạt",
      className: "w-36 whitespace-nowrap",
      render: (u) => renderActivationBadge(u),
    },
    {
      key: "createdAt",
      header: "Ngày tạo",
      className: "w-28 whitespace-nowrap",
      render: (u) => (
        <time dateTime={u.createdAt} className="text-xs text-slate-500">
          {new Date(u.createdAt).toLocaleDateString("vi-VN")}
        </time>
      ),
    },
    {
      key: "actions",
      header: "Thao tác",
      align: "right",
      className: deletionEnabled ? "w-[21rem]" : "w-[15.5rem]",
      render: (u) => (
        <div className="flex items-center justify-end gap-2">
          {renderActionButtons(u)}
        </div>
      ),
    },
  ];

  return (
    <>
      <AdminShell
        title="Quản lý tài khoản"
        subtitle={`${totalItems} tài khoản khớp bộ lọc hiện tại`}
        actions={
          <Button
            size="sm"
            className="gap-1.5 bg-indigo-600 text-xs text-white hover:bg-indigo-700"
            onClick={() => setIsCreateOpen(true)}
          >
            <UserPlus className="h-3.5 w-3.5" />
            Tạo tài khoản Giảng viên/Quản trị
          </Button>
        }
      >
        <form
          onSubmit={handleSearchSubmit}
          className="flex flex-wrap items-center gap-2 rounded-xl border border-slate-200 bg-white p-3"
        >
          <div className="relative min-w-[200px] flex-1">
            <Search className="absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-400" />
            <Input
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Tìm theo tên hoặc email..."
              aria-label="Tìm kiếm người dùng"
              className="h-9 pl-8"
            />
          </div>
          <select
            aria-label="Lọc theo vai trò"
            className={SELECT_CLASS}
            value={roleFilter}
            onChange={(e) => {
              setRoleFilter(e.target.value as UserRole | "");
              setPage(1);
            }}
          >
            <option value="">Tất cả vai trò</option>
            <option value="student">Học viên</option>
            <option value="teacher">Giảng viên</option>
            <option value="admin">Quản trị viên</option>
          </select>
          <select
            aria-label="Lọc theo trạng thái kích hoạt"
            className={SELECT_CLASS}
            value={accountStatusFilter}
            onChange={(e) => {
              setAccountStatusFilter(e.target.value as AccountStatus | "");
              setPage(1);
            }}
          >
            <option value="">Tất cả trạng thái kích hoạt</option>
            <option value="pending_activation">Chờ kích hoạt</option>
            <option value="active">Đã kích hoạt</option>
          </select>
          <Button type="submit" size="sm" variant="outline" className="text-xs">
            Tìm kiếm
          </Button>
        </form>

        {actionSuccess && (
          <div role="status" className="rounded-xl border border-emerald-200 bg-emerald-50 p-3 text-xs text-emerald-700">
            {actionSuccess}
          </div>
        )}
        {actionError && (
          <div role="alert" className="rounded-xl border border-red-200 bg-red-50 p-3 text-xs text-red-700">
            {actionError}
          </div>
        )}

        <div className="min-w-0 overflow-hidden rounded-xl border border-slate-200 bg-white shadow-2xs">
          {/* Tablet + desktop: table. Below `lg` the table scrolls inside its own wrapper (never the page). */}
          <div className="hidden md:block">
            <DataTable
              columns={columns}
              rows={users}
              rowKey={(u) => u.id}
              isLoading={isLoading && users.length === 0}
              error={error}
              emptyTitle="Không tìm thấy người dùng nào"
              emptyDescription="Thử thay đổi từ khóa hoặc bộ lọc."
              minWidthClass="min-w-[60rem]"
              fixedLayout
              stickyHeader
              maxHeightClass="max-h-[70vh]"
            />
          </div>

          {/* Mobile: one card per user, actions in their own area. */}
          <div className="md:hidden">
            {isLoading && users.length === 0 ? (
              <LoadingState className="py-12" />
            ) : error ? (
              <ErrorState message={error} className="py-12" />
            ) : users.length === 0 ? (
              <EmptyState
                title="Không tìm thấy người dùng nào"
                description="Thử thay đổi từ khóa hoặc bộ lọc."
                className="py-12"
              />
            ) : (
              <ul className="divide-y divide-slate-100">
                {users.map((u) => (
                  <li key={u.id} className={`space-y-3 p-4 ${savingUserId === u.id ? "opacity-50" : ""}`}>
                    {renderUserIdentity(u)}
                    <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
                      {renderAccountBadge(u)}
                      {renderActivationBadge(u)}
                      <time dateTime={u.createdAt} className="text-xs text-slate-400">
                        {new Date(u.createdAt).toLocaleDateString("vi-VN")}
                      </time>
                    </div>
                    <div className="space-y-2 rounded-lg bg-slate-50 p-3">
                      <p className="text-xs font-semibold text-slate-500">Thao tác</p>
                      {renderRoleSelect(u)}
                      <div className="flex flex-wrap gap-2">
                        {renderActionButtons(u)}
                      </div>
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </div>

          {totalPages > 1 && (
            <div className="flex items-center justify-between border-t border-slate-100 px-4 py-3">
              <span className="text-xs text-slate-500">
                Trang {page} / {totalPages}
              </span>
              <div className="flex gap-2">
                <Button
                  size="sm"
                  variant="outline"
                  disabled={page <= 1}
                  onClick={() => setPage((p) => Math.max(1, p - 1))}
                  className="text-xs"
                >
                  Trước
                </Button>
                <Button
                  size="sm"
                  variant="outline"
                  disabled={page >= totalPages}
                  onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
                  className="text-xs"
                >
                  Sau
                </Button>
              </div>
            </div>
          )}
        </div>
      </AdminShell>

      <Dialog open={isCreateOpen} onOpenChange={setIsCreateOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Tạo tài khoản Giảng viên / Quản trị viên</DialogTitle>
            <DialogDescription>
              Đăng ký công khai chỉ tạo tài khoản Học viên. Tài khoản Giảng viên/Quản trị chỉ được tạo tại đây.
            </DialogDescription>
          </DialogHeader>
          <form onSubmit={handleCreateUser} className="space-y-3 py-2">
            <div className="space-y-1">
              <label className="text-xs font-semibold text-slate-700">Họ và tên</label>
              <Input value={newFullName} onChange={(e) => setNewFullName(e.target.value)} required />
            </div>
            <div className="space-y-1">
              <label className="text-xs font-semibold text-slate-700">Email</label>
              <Input type="email" value={newEmail} onChange={(e) => setNewEmail(e.target.value)} required />
            </div>
            <div className="space-y-1">
              <label className="text-xs font-semibold text-slate-700">Mật khẩu ban đầu</label>
              <Input
                type="password"
                value={newPassword}
                onChange={(e) => setNewPassword(e.target.value)}
                placeholder="Tối thiểu 8 ký tự"
                required
              />
            </div>
            <div className="space-y-1">
              <label className="text-xs font-semibold text-slate-700">Vai trò</label>
              <select
                className={`${SELECT_CLASS} w-full h-9`}
                value={newRole}
                onChange={(e) => setNewRole(e.target.value as UserRole)}
              >
                <option value="teacher">{ROLE_LABELS.teacher}</option>
                <option value="admin">{ROLE_LABELS.admin}</option>
              </select>
            </div>
            {createError && <p className="text-xs text-red-600">{createError}</p>}
            <DialogFooter>
              <Button type="button" variant="outline" size="sm" onClick={() => setIsCreateOpen(false)}>
                Hủy
              </Button>
              <Button type="submit" size="sm" disabled={isCreating}>
                {isCreating ? "Đang tạo..." : "Tạo tài khoản"}
              </Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>

      <Dialog open={activationTarget !== null} onOpenChange={(open) => !open && setActivationTarget(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>
              {activationTarget?.accountStatus === "pending_activation"
                ? "Kích hoạt tài khoản?"
                : "Hạn chế lại tài khoản?"}
            </DialogTitle>
            <DialogDescription>
              {activationTarget?.accountStatus === "pending_activation" ? (
                <>
                  Tài khoản <strong>{activationTarget?.fullName}</strong> ({activationTarget?.email}) sẽ nhận đầy đủ
                  quyền {activationTarget && ROLE_LABELS[activationTarget.role]} ngay sau khi xác nhận.
                </>
              ) : (
                <>
                  Tài khoản <strong>{activationTarget?.fullName}</strong> ({activationTarget?.email}) sẽ chỉ còn
                  dùng được AI Speaking Partner, giống như một tài khoản mới đăng ký chưa được kích hoạt. Lịch sử
                  luyện nói và dữ liệu khác của tài khoản này không bị xóa.
                </>
              )}
            </DialogDescription>
          </DialogHeader>
          {activationError && <p className="text-xs text-red-600">{activationError}</p>}
          <DialogFooter>
            <Button type="button" variant="outline" size="sm" onClick={() => setActivationTarget(null)}>
              Hủy
            </Button>
            <Button type="button" size="sm" disabled={isActivationSaving} onClick={confirmActivationChange}>
              {isActivationSaving ? "Đang lưu..." : "Xác nhận"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog
        open={pendingChange !== null}
        onOpenChange={(open) => !open && !isChangeSaving && setPendingChange(null)}
      >
        <DialogContent>
          <DialogHeader>
            <DialogTitle>
              {pendingChange?.kind === "role"
                ? "Đổi vai trò người dùng?"
                : pendingChange?.user.isActive
                  ? "Khóa tài khoản?"
                  : "Mở khóa tài khoản?"}
            </DialogTitle>
            <DialogDescription>
              {pendingChange?.kind === "role" ? (
                <>
                  Vai trò của <strong>{pendingChange.user.fullName}</strong> ({pendingChange.user.email}) sẽ đổi từ{" "}
                  {ROLE_LABELS[pendingChange.user.role]} sang <strong>{ROLE_LABELS[pendingChange.role]}</strong>.
                  Quyền truy cập thay đổi ngay sau khi xác nhận.
                </>
              ) : pendingChange ? (
                pendingChange.user.isActive ? (
                  <>
                    <strong>{pendingChange.user.fullName}</strong> ({pendingChange.user.email}) sẽ không thể đăng
                    nhập cho đến khi được mở khóa. Dữ liệu của tài khoản không bị xóa.
                  </>
                ) : (
                  <>
                    <strong>{pendingChange.user.fullName}</strong> ({pendingChange.user.email}) sẽ có thể đăng nhập
                    trở lại.
                  </>
                )
              ) : null}
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={isChangeSaving}
              onClick={() => setPendingChange(null)}
            >
              Hủy
            </Button>
            <Button type="button" size="sm" disabled={isChangeSaving} onClick={confirmPendingChange}>
              {isChangeSaving ? "Đang lưu..." : "Xác nhận"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog open={deleteTarget !== null} onOpenChange={(open) => !open && closeDeletion()}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle className="text-red-700">Xóa vĩnh viễn tài khoản?</DialogTitle>
            <DialogDescription>
              Email: <strong className="break-all text-slate-900">{deleteTarget?.email}</strong>
              <br />
              Vai trò: <strong className="text-slate-900">{deleteTarget && ROLE_LABELS[deleteTarget.role]}</strong>
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-3 text-sm" aria-live="polite">
            {isDeleteChecking && !deleteCheck && <p className="text-slate-500">Đang kiểm tra điều kiện xóa...</p>}
            {deleteCheckError && (
              <p role="alert" className="rounded-lg border border-red-200 bg-red-50 p-3 text-xs text-red-700">
                {deleteCheckError}
              </p>
            )}
            {deleteCheck && deleteCheck.status === "eligible" && (
              <>
                <div className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-xs text-amber-900">
                  <p className="font-semibold">{deleteCheck.message}</p>
                  {allowedCountRows(deleteCheck.dependencyCounts.allowed).length > 0 ? (
                    <ul className="mt-2 list-disc space-y-0.5 pl-5">
                      {allowedCountRows(deleteCheck.dependencyCounts.allowed).map((r) => (
                        <li key={r.key}>
                          {r.label}: {r.count}
                        </li>
                      ))}
                    </ul>
                  ) : (
                    <p className="mt-1">Tài khoản không có dữ liệu kèm theo.</p>
                  )}
                  <p className="mt-2 font-semibold">Thao tác này không thể hoàn tác.</p>
                </div>
                <div className="space-y-1">
                  <label htmlFor="delete-confirm-email" className="text-xs font-semibold text-slate-700">
                    Nhập chính xác email <span className="break-all font-mono">{deleteCheck.email}</span> để xác nhận
                  </label>
                  <Input
                    id="delete-confirm-email"
                    value={deleteConfirmEmail}
                    onChange={(e) => setDeleteConfirmEmail(e.target.value)}
                    autoComplete="off"
                    spellCheck={false}
                    disabled={isDeleting}
                  />
                </div>
              </>
            )}
            {deleteCheck && deleteCheck.status !== "eligible" && (
              <div role="alert" className="rounded-lg border border-red-200 bg-red-50 p-3 text-xs text-red-800">
                <p className="font-semibold">
                  {deleteCheck.status === "protected" ? "Tài khoản được bảo vệ" : "Không thể xóa tài khoản này"}
                </p>
                <p className="mt-1">{deleteCheck.message}</p>
                {blockedCountRows(deleteCheck.dependencyCounts.blocked).length > 0 && (
                  <ul className="mt-2 list-disc space-y-0.5 pl-5">
                    {blockedCountRows(deleteCheck.dependencyCounts.blocked).map((r) => (
                      <li key={r.key}>
                        {r.label}: {r.count}
                      </li>
                    ))}
                  </ul>
                )}
                {deleteCheck.recommendation && <p className="mt-2">{deleteCheck.recommendation}</p>}
              </div>
            )}
            {deleteError && (
              <div role="alert" className="rounded-lg border border-red-200 bg-red-50 p-3 text-xs text-red-700">
                <p>{deleteError.message}</p>
                {deleteError.recommendation && <p className="mt-1">{deleteError.recommendation}</p>}
              </div>
            )}
          </div>
          <DialogFooter className="flex-wrap gap-2">
            {deleteTarget && deleteCheck && deleteCheck.status !== "eligible" && canChangeAccountState(deleteTarget) && (
              <>
                {deleteTarget.isActive && (
                  <Button type="button" variant="outline" size="sm" onClick={() => switchFromDeletion(deleteTarget, "lock")}>
                    Khóa tài khoản này
                  </Button>
                )}
                {deleteTarget.role !== "admin" && deleteTarget.accountStatus === "active" && (
                  <Button type="button" variant="outline" size="sm" onClick={() => switchFromDeletion(deleteTarget, "restrict")}>
                    Hạn chế lại
                  </Button>
                )}
              </>
            )}
            <Button type="button" variant="outline" size="sm" disabled={isDeleting} onClick={closeDeletion}>
              Hủy
            </Button>
            {deleteCheck?.status === "eligible" && (
              <Button
                type="button"
                variant="destructive"
                size="sm"
                disabled={
                  isDeleting || isDeleteChecking || !emailConfirmationMatches(deleteConfirmEmail, deleteCheck.email)
                }
                onClick={confirmDeletion}
              >
                {isDeleting ? "Đang xóa..." : "Xóa vĩnh viễn"}
              </Button>
            )}
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}
