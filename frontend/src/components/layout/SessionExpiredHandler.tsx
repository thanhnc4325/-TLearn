"use client";

import { useEffect } from "react";
import { useRouter, usePathname } from "next/navigation";
import { SESSION_EXPIRED_EVENT } from "@/services/api-client";
import { useAuthStore } from "@/stores/useAuthStore";

// Routes where a user is explicitly NOT expected to be logged in -- a
// session-expired redirect here would be wrong (at best pointless, at
// worst a redirect loop, e.g. /login navigating itself again). The
// landing page "/" is deliberately NOT excluded: it's public to browse,
// but a logged-in user whose session just expired while sitting on "/"
// still benefits from being told to log back in, and there is no loop
// risk there (redirecting "/" -> "/login" only ever happens once).
const EXCLUDED_PATHS = ["/login", "/register", "/forgot-password", "/reset-password"];

/** Mounted once at the root layout (next to <Navbar />). Listens for the
 * narrowly-scoped SESSION_EXPIRED_EVENT dispatched by api-client.ts (see
 * its own doc for the exact conditions -- real 401 with a token that was
 * actually sent, never 403, never the routine hydrate() check) and turns
 * it into one client-side navigation to /login, with the Zustand auth
 * state cleared so the UI (Navbar, etc.) reflects logged-out immediately
 * rather than waiting for a future API call to notice. */
export function SessionExpiredHandler() {
  const router = useRouter();
  const pathname = usePathname();

  useEffect(() => {
    const handler = () => {
      if (EXCLUDED_PATHS.includes(pathname)) return;
      useAuthStore.getState().logout();
      router.push("/login?expired=1");
    };
    window.addEventListener(SESSION_EXPIRED_EVENT, handler);
    return () => window.removeEventListener(SESSION_EXPIRED_EVENT, handler);
  }, [pathname, router]);

  return null;
}
