"use client";

import React, { useEffect, useState } from "react";
import { UserAvatar } from "@/components/ui/user-avatar";
import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  BookOpen,
  BarChart2,
  FileCheck,
  User as UserIcon,
  LogOut,
  Menu,
  X,
  GraduationCap,
  PlayCircle,
  Mic,
  ShieldCheck,
  Settings,
  Users,
  BrainCircuit,
  ClipboardCheck,
} from "lucide-react";
import { ADMIN_PRIMARY_NAV } from "@/lib/admin-nav";
import { activeNavIndex } from "@/lib/nav-active";
import { BrandGlyph, BrandWordmark } from "@/components/brand/Brand";
import { Button } from "@/components/ui/button";
import { useAuthStore } from "@/stores/useAuthStore";

export function Navbar() {
  const pathname = usePathname();
  const { user, isAuthenticated, logout, hydrate } = useAuthStore();
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);
  // R-21: the menu closes on any route change, not only when one of its own items is tapped (back/forward,
  // links elsewhere on the page). Adjusting state during render is React's recommended alternative to an effect.
  const [menuPathname, setMenuPathname] = useState(pathname);
  if (menuPathname !== pathname) {
    setMenuPathname(pathname);
    setMobileMenuOpen(false);
  }

  // LOCAL-TEACHER-LEARNING-MODE-P1: useAuthStore's `user` was only ever
  // populated by a fresh login()/register() call in the SAME browser
  // session -- `hydrate()` (which re-derives `user` from the stored token
  // via GET /auth/me) already existed but was never called from
  // anywhere, confirmed by grepping the whole frontend. Without this, a
  // hard reload left `user` (and therefore `user.role`) null, which the
  // role-based nav entry below depends on. Navbar is mounted once per
  // full page load (it lives in the root layout, outside each page's own
  // `children`), so this fires once, not on every client-side route
  // change. Reads the REAL role from the backend-authenticated session --
  // never affected by the Profile page's own "Mock" role-switch button,
  // which only overwrites `user` locally and would itself be overwritten
  // back to the real value the next time this runs.
  useEffect(() => {
    hydrate();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Hide global navbar on lesson viewer page to give maximum immersion,
  // the lesson viewer has its own specialized custom top header!
  const isLessonViewer = pathname.includes("/learn/");
  // Auth pages use a full-bleed split layout (their own left-side hero
  // panel) with no top nav, same reasoning as the lesson viewer above.
  const isAuthPage =
    pathname === "/login" || pathname === "/register" || pathname === "/forgot-password";
  if (isLessonViewer || isAuthPage) {
    return null;
  }

  // The Student learning space ("Bảng điều khiển", /dashboard) calls Student-only endpoints (GET /enrollments/me, ...).
  // Teacher used to get a "Chế độ học tập" entry here that pointed at /courses -- the same page as "Khóa học". Owner
  // decision 2026-12-09 (option A, docs/bugfixes/NAVBAR_COURSES_VS_LEARNING_MODE.md): Teacher has NO entry in this slot;
  // the catalog, course detail and Lesson Viewer stay reachable through "Khóa học". Student keeps "Bảng điều khiển";
  // `dashboard/page.tsx` still guards the Student-only call independently (defense in depth).
  const isTeacher = user?.role === "teacher";
  const isAdmin = user?.role === "admin";
  const dashboardLink = isTeacher ? null : { href: "/dashboard", label: "Bảng điều khiển", icon: GraduationCap };
  // Teacher's last slot swaps the Student-only "Phân tích AI" (a dead-end fallback for Teacher) for course management.
  // Result: Student 5 items, Teacher 5 items (the last one is the existing review page, where Speaking submissions arrive).
  const studentOrTeacherNavLinks = [
    { href: "/courses", label: "Khóa học", icon: BookOpen },
    ...(dashboardLink ? [dashboardLink] : []),
    { href: "/assignments", label: "Bài tập & Chấm điểm", icon: FileCheck },
    { href: "/speaking", label: "Luyện Nói", icon: Mic },
    isTeacher
      ? { href: "/teacher/courses", label: "Quản lý khóa học", icon: Settings }
      : { href: "/analytics", label: "Phân tích AI", icon: BarChart2 },
    ...(isTeacher ? [{ href: "/teacher/training-data/student", label: "Review bản ghi học viên", icon: ClipboardCheck }] : []),
  ];
  // Admin's own nav, deliberately NOT a superset/variant of the Student
  // nav above (ROUND-4-ADMIN-NAV): Admin manages the platform, it doesn't
  // browse the course catalog or do Speaking/Assignment practice itself,
  // so none of "Khóa học" (catalog)/"Bài tập & Chấm điểm"/"Luyện Nói"/
  // "Phân tích AI" (Student's own analytics) belong here. "Quản lý khóa
  // học" below reuses /teacher/courses (verified: that page's own
  // `isTeacherOrAdmin` guard and its list-view's `user.role === "admin"`
  // branch already show Admin every course, not just ones they "own";
  // backend ownership checks already allow ADMIN too, confirmed live in
  // Round 3) rather than linking to the Student-facing /courses catalog.
  // Labels, order and active-state rules come from lib/admin-nav.ts (unit-tested). "Model AI" groups the
  // AI modules (/admin/ai/*); their own secondary navigation appears only inside that section.
  const ADMIN_ICONS: Record<string, typeof ShieldCheck> = {
    "/admin": ShieldCheck,
    "/admin/users": Users,
    "/teacher/courses": Settings,
    "/admin/ai": BrainCircuit,
  };
  const adminNavLinks = ADMIN_PRIMARY_NAV.map((n) => ({ href: n.href, label: n.label, icon: ADMIN_ICONS[n.href] ?? Settings, match: n.match }));
  // Pending Student/Teacher (ACCOUNT_ACTIVATION_IMPLEMENTATION_REPORT.md):
  // none of the normal Student/Teacher nav items lead anywhere usable yet
  // (every one of them 403s server-side) -- show only the one thing that
  // IS usable, never a link to a feature that would just error out.
  const isPendingActivation = user?.accountStatus === "pending_activation";
  const pendingNavLinks = [
    { href: "/pending-activation", label: "Trạng thái tài khoản", icon: ShieldCheck },
    { href: "/speaking/ai-partner", label: "AI Speaking Partner", icon: Mic },
  ];
  const navLinks = isPendingActivation
    ? pendingNavLinks
    : isAdmin
      ? adminNavLinks
      : studentOrTeacherNavLinks;
  // One active item for desktop and mobile alike (lib/nav-active.ts; ties between equal hrefs go to the first item).
  const activeIndex = activeNavIndex(pathname, navLinks);
  // R-22: width from which the full one-line nav is shown; below it the menu button is used instead. Measured on the
  // real page (docs/responsive_audit/phase1/evidence/navbar_role_width_*.json): the Student/guest and Teacher label sets
  // need about 1480-1495px of viewport, Admin and pending accounts about 1180px. 1520px keeps a margin, so no link is ever
  // clipped by the nav's overflow-x-auto safety net. Literal class strings, so Tailwind can see them.
  const compactNav = isAdmin || isPendingActivation;
  const desktopNavShow = compactNav ? "xl:flex" : "min-[1520px]:flex";
  const desktopNavHide = compactNav ? "xl:hidden" : "min-[1520px]:hidden";

  return (
    <header className="sticky top-0 z-40 w-full border-b border-slate-200/80 bg-white/95 backdrop-blur-sm">
      {/*
        No max-w-7xl cap here (unlike the content-area pages, which keep
        their own max-w-* on purpose) -- the navbar's own content (logo +
        5 nav links + the account group) measures wider than max-w-7xl's
        1280px at the enlarged text/padding sizes from the prior scale-up
        pass, which is exactly what was forcing "Bài tập & Chấm điểm" /
        "Bảng điều khiển" to wrap even on a 1440-1920px viewport: widening
        the browser window never helped, because the inner row was still
        capped at 1280px regardless. `max-w-[1920px]` is a generous ceiling
        for ultra-wide monitors, not a re-introduction of that cap -- it is
        comfortably wider than every size this task tests. */}
      <div className="mx-auto flex h-18 max-w-[1920px] items-center justify-between gap-4 px-4 sm:px-6 lg:px-8">
        {/* Left: Logo + nav, as ONE flex item so `justify-between` only
            ever inserts space between this group and the account group on
            the right -- never between the logo and the nav links
            themselves. */}
        <div className="flex items-center gap-5 min-w-0">
          <Link href="/" className="flex items-center gap-2.5 shrink-0">
            <div className="flex h-11 w-11 items-center justify-center rounded-xl bg-gradient-to-tr from-indigo-600 to-indigo-500 text-white shadow-md shadow-indigo-200 shrink-0">
              <BrandGlyph className="h-7 w-7" />
            </div>
            <div className="flex flex-col">
              <span className="text-2xl font-bold tracking-tight text-slate-900 leading-none whitespace-nowrap">
                <BrandWordmark />
              </span>
              {/* Hidden below sm (640px): forcing this long tagline to
                  stay on one line (whitespace-nowrap, needed so it can't
                  push the logo column wider than its own text at desktop
                  sizes) made it wide enough to overflow the page
                  horizontally on mobile -- a real regression confirmed via
                  an actual 390px screenshot. Purely decorative, so hiding
                  it below sm is the narrowest fix that doesn't touch
                  anything outside the navbar.

                  Locked to text-[15px]/leading-[1.375rem] instead of the
                  text-xs class: this exact logo lockup was named as the
                  one exception the --text-xs 15px -> 15.5px bump should
                  skip, so this spells out the token's pre-bump value
                  directly rather than inheriting whatever --text-xs
                  resolves to next. */}
              <span className="hidden sm:block text-[15px] leading-[1.375rem] text-slate-400 font-medium tracking-wide whitespace-nowrap">
                TECHNOLOGY & HUMAN LEARNING
              </span>
            </div>
          </Link>

          {/* Desktop Navigation -- whitespace-nowrap + shrink-0 on every
              link (not just the common container) guarantees no label
              ever wraps onto a second line, even under contention;
              `overflow-x-auto` is a last-resort safety net (not the
              layout strategy) so a future 6th nav item degrades to a
              horizontal scroll within the nav strip, never a page-level
              overflow or wrap.

              Breakpoint (R-22, 2026-12-20): the previous fixed 1360px
              cutover was measured live to clip "Phân tích AI" for guests at
              1360-1479px and again at 1536-1599px, so the cutover is now
              per label set (desktopNavShow above) -- narrower viewports get
              the menu button instead, per the standing instruction to
              prefer a collapsed menu over clipped/cramped content. */}
          <nav aria-label="Điều hướng chính" className={`hidden ${desktopNavShow} items-center gap-1 min-w-0 overflow-x-auto`}>
            {navLinks.map((item, i) => {
              const Icon = item.icon;
              // Exactly one active item (lib/nav-active.ts): active = aria-current + tint + inset underline (hover never gets the
              // underline; the hover and active tints measured almost identical, so the underline is what tells them apart);
              // keyboard focus shows a ring (focus-visible), never the active tint.
              const isActive = i === activeIndex;
              return (
                <Link
                  key={item.label}
                  href={item.href}
                  aria-current={isActive ? "page" : undefined}
                  className={`flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-lg px-2.5 py-2.5 text-base font-semibold transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500 focus-visible:ring-offset-2 ${
                    isActive
                      ? "bg-indigo-50 text-indigo-700 shadow-[inset_0_-2px_0_0_currentColor]"
                      : "text-slate-600 hover:bg-slate-100 hover:text-slate-900"
                  }`}
                >
                  <Icon className="h-5 w-5 shrink-0" />
                  {item.label}
                </Link>
              );
            })}
          </nav>
        </div>

        {/* Right side: Quick Courses Link + User Profile -- shrink-0 so
            this group is never the one that gets squeezed; the nav
            strip above has its own overflow-x-auto escape hatch instead. */}
        <div className="hidden sm:flex items-center gap-2.5 shrink-0">
          {/* Duplicates the "Khóa học" nav link above to the same route --
              a real screenshot at 1440px (see NAVBAR_FIX_REPORT in this
              session) showed it was specifically what pushed "Phân tích
              AI" past the available width even with every other gap
              trimmed and nowrap applied everywhere. R-22: at 2xl (1536px)
              it was measured live to clip "Phân tích AI" again up to
              1599px, so it now waits until 1680px, where the measured row
              (Teacher labels, the widest set) still fits; shown at 1920px.
              Admin-only hidden entirely (ROUND-4-ADMIN-NAV): this is a
              Student/Teacher course-catalog shortcut, not part of Admin's
              own nav (adminNavLinks above has no "/courses" entry at all). */}
          {!isAdmin && !isPendingActivation && (
            <Link href="/courses" className="hidden min-[1680px]:block">
              <Button size="sm" className="gap-1.5 whitespace-nowrap bg-indigo-600 hover:bg-indigo-700 text-white shadow-xs">
                <PlayCircle className="h-4 w-4 shrink-0" />
                <span>Khóa học</span>
              </Button>
            </Link>
          )}

          {isAuthenticated && user ? (
            <div className="flex items-center gap-2 pl-2.5 border-l border-slate-200 shrink-0">
              <Link
                href="/profile"
                className="flex items-center gap-2 hover:opacity-85 transition-opacity shrink-0"
              >
                <UserAvatar name={user.fullName} role={user.role} avatarUrl={user.avatarUrl} size="md" />
                {/* Name/role text: shown from 2xl (1536px) up only -- at
                    1440px it would be the one thing left over budget once
                    the 5 nav links + both logo lines are guaranteed
                    nowrap, so it degrades gracefully to icon-only first,
                    not the nav links. Still shows at 1920px. R-22: a full
                    name has no length limit, so the block is capped at
                    12rem (truncated, full text in the tooltip) and shown
                    from 1840px, where the widest measured row plus that cap
                    still fits. */}
                <div className="hidden min-[1840px]:flex flex-col text-left max-w-[12rem]" title={user.fullName}>
                  <span className="text-sm font-semibold text-slate-800 leading-tight whitespace-nowrap truncate">
                    {user.fullName}
                  </span>
                  <span className="text-xs text-indigo-600 capitalize whitespace-nowrap">
                    {user.role}
                  </span>
                </div>
              </Link>
              <Button
                variant="ghost"
                size="iconSm"
                onClick={logout}
                title="Đăng xuất"
                aria-label="Đăng xuất"
                className="text-slate-400 hover:text-red-600 shrink-0"
              >
                <LogOut className="h-4 w-4" />
              </Button>
            </div>
          ) : (
            <div className="flex items-center gap-2 shrink-0">
              <Link href="/login">
                <Button variant="ghost" size="sm" className="whitespace-nowrap">Đăng nhập</Button>
              </Link>
              <Link href="/register">
                <Button size="sm" className="whitespace-nowrap">Đăng ký</Button>
              </Link>
            </div>
          )}
        </div>

        {/* Mobile/tablet menu toggle -- shown below the desktop-nav cutover (desktopNavHide, R-22), matching
            the nav strip's own cutover above (was sm:hidden/640px, which
            left a real gap from 640-1360px with neither this button nor
            the full desktop nav visible). The standalone "Khóa học" quick
            button that used to live here was dropped: at this widened
            range it would now sit right next to the account group's own
            "Khóa học" button (visible from sm/640px), which the nav-link
            breakpoint change didn't touch -- "Khóa học" is still one tap
            away either via that button or the first item in this menu. */}
        <div className={`flex items-center gap-2 ${desktopNavHide}`}>
          <button
            type="button"
            onClick={() => setMobileMenuOpen(!mobileMenuOpen)}
            aria-label={mobileMenuOpen ? "Đóng menu" : "Mở menu"}
            aria-expanded={mobileMenuOpen}
            aria-controls="tlearn-mobile-menu"
            className="rounded-lg p-2 text-slate-500 hover:bg-slate-100 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500"
          >
            {mobileMenuOpen ? <X className="h-5 w-5" /> : <Menu className="h-5 w-5" />}
          </button>
        </div>
      </div>

      {/* Mobile Menu Dropdown */}
      {mobileMenuOpen && (
        <div id="tlearn-mobile-menu" className={`${desktopNavHide} border-b border-slate-200 bg-white px-4 pt-2 pb-4 space-y-3`}>
          <nav aria-label="Điều hướng chính" className="flex flex-col space-y-1">
            {navLinks.map((item, i) => (
              <Link
                key={item.label}
                href={item.href}
                onClick={() => setMobileMenuOpen(false)}
                aria-current={i === activeIndex ? "page" : undefined}
                className={`flex items-center gap-3 rounded-md px-3 py-2 text-sm font-semibold focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500 ${
                  i === activeIndex ? "bg-indigo-50 text-indigo-700 shadow-[inset_3px_0_0_0_currentColor]" : "text-slate-700 hover:bg-slate-50"
                }`}
              >
                <item.icon className={`h-4 w-4 ${i === activeIndex ? "text-indigo-600" : "text-slate-500"}`} />
                {item.label}
              </Link>
            ))}
            <Link
              href="/profile"
              onClick={() => setMobileMenuOpen(false)}
              className="flex items-center gap-3 rounded-md px-3 py-2 text-sm font-semibold text-slate-700 hover:bg-slate-50"
            >
              <UserIcon className="h-4 w-4 text-slate-500" />
              Hồ sơ cá nhân
            </Link>
          </nav>
          {/* R-03: below sm (640px) the account group on the right of the bar is hidden, so the menu carries the
              same account actions -- signed in: who is signed in + "Đăng xuất" (the same logout as the bar's
              button); signed out: "Đăng nhập" / "Đăng ký". From sm up the bar shows them, so this block hides. */}
          <div className="sm:hidden border-t border-slate-200 pt-3">
            {isAuthenticated && user ? (
              <div className="flex items-center justify-between gap-3 px-3">
                <div className="flex min-w-0 items-center gap-2.5">
                  <UserAvatar name={user.fullName} role={user.role} avatarUrl={user.avatarUrl} size="sm" decorative />
                  <div className="flex min-w-0 flex-col">
                    <span className="truncate text-sm font-semibold text-slate-800">{user.fullName}</span>
                    <span className="text-xs capitalize text-indigo-600">{user.role}</span>
                  </div>
                </div>
                <Button
                  variant="outline"
                  size="sm"
                  onClick={() => {
                    setMobileMenuOpen(false);
                    logout();
                  }}
                  className="shrink-0 gap-1.5 text-slate-700 hover:text-red-600"
                >
                  <LogOut className="h-4 w-4" />
                  Đăng xuất
                </Button>
              </div>
            ) : (
              <div className="grid grid-cols-2 gap-2 px-3">
                <Link href="/login" onClick={() => setMobileMenuOpen(false)}>
                  <Button variant="outline" size="sm" className="w-full">Đăng nhập</Button>
                </Link>
                <Link href="/register" onClick={() => setMobileMenuOpen(false)}>
                  <Button size="sm" className="w-full">Đăng ký</Button>
                </Link>
              </div>
            )}
          </div>
        </div>
      )}
    </header>
  );
}

