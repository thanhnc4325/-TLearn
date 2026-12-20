"use client";

import { useEffect } from "react";
import { usePathname, useRouter } from "next/navigation";
import { useAuthStore } from "@/stores/useAuthStore";
import { guardDecision, PUBLIC_EXACT } from "@/lib/auth-guard";

/**
 * Client-side route guard (UX layer only: every API still enforces authentication and role on the server).
 * Protected pages are NOT rendered until the session is known, so private data/markup never flashes to an anonymous or wrong-role visitor.
 *
 *  - anonymous               -> /login?next=<path>
 *  - session being checked   -> neutral loading state (children not rendered)
 *  - pending_activation      -> only /speaking*, /profile, /pending-activation (account policy); everything else -> /pending-activation
 *  - /admin*                 -> admin only; /teacher* -> teacher only; wrong role -> that role's home
 *  - token changed/removed in another tab -> local state follows (cross-tab logout)
 */
export function AuthGate({ children }: { children: React.ReactNode }) {
  const router = useRouter();
  const pathname = usePathname() || "/";
  const { user, token, isHydrating, hydrate, hydrateError } = useAuthStore();
  const hasToken = !!token;
  const decision = guardDecision(pathname, user, hasToken, isHydrating);

  useEffect(() => {
    if (PUBLIC_EXACT.includes(pathname)) return;
    if (hasToken && !user && !isHydrating && !hydrateError) void hydrate();
  }, [pathname, hasToken, user, isHydrating, hydrateError, hydrate]);

  useEffect(() => {
    if (decision.redirect) router.replace(decision.redirect);
  }, [decision.redirect, router]);

  // cross-tab: another tab logged out / logged in
  useEffect(() => {
    const onStorage = (e: StorageEvent) => {
      if (e.key !== "tlearn_token") return;
      if (!e.newValue) useAuthStore.setState({ user: null, token: null, isAuthenticated: false });
      else void useAuthStore.getState().hydrate();
    };
    window.addEventListener("storage", onStorage);
    return () => window.removeEventListener("storage", onStorage);
  }, []);

  if (decision.wait) {
    return (
      <div role="status" aria-live="polite" className="flex flex-1 items-center justify-center p-10 text-sm text-slate-500">
        Đang kiểm tra phiên đăng nhập...
        {hydrateError && !isHydrating ? (
          <button className="ml-3 underline" onClick={() => void hydrate()}>Thử lại</button>
        ) : null}
      </div>
    );
  }
  return <>{children}</>;
}
