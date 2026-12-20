// Run: node --test tests/nav-active.test.mjs
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { activeNavIndex } from "../src/lib/nav-active.ts";
import { ADMIN_PRIMARY_NAV } from "../src/lib/admin-nav.ts";

// Mirrors the Navbar lists (hrefs and order are what matter for the rule).
const student = [
  { href: "/courses", label: "Khóa học" },
  { href: "/dashboard", label: "Bảng điều khiển" },
  { href: "/assignments", label: "Bài tập & Chấm điểm" },
  { href: "/speaking", label: "Luyện Nói" },
  { href: "/analytics", label: "Phân tích AI" },
];
// Teacher nav after owner option A (2026-12-09): 4 items, no "Chế độ học tập".
const teacher = [
  { href: "/courses", label: "Khóa học" },
  { href: "/assignments", label: "Bài tập & Chấm điểm" },
  { href: "/speaking", label: "Luyện Nói" },
  { href: "/teacher/courses", label: "Quản lý khóa học" },
];
const active = (path, items) => {
  const i = activeNavIndex(path, items);
  return i === -1 ? null : items[i].label;
};

test("Navbar source: Teacher has no 'Chế độ học tập' entry; Student keeps 'Bảng điều khiển' -> /dashboard", () => {
  const src = fs.readFileSync(path.resolve(import.meta.dirname, "../src/components/layout/Navbar.tsx"), "utf8");
  assert.ok(!src.includes('label: "Chế độ học tập"'), "no Chế độ học tập nav item");
  assert.match(src, /isTeacher \? null : \{ href: "\/dashboard", label: "Bảng điều khiển"/);
});

test("equal hrefs still yield one active item (tie -> first)", () => {
  const dup = [{ href: "/courses", label: "A" }, { href: "/courses", label: "B" }];
  assert.equal(active("/courses", dup), "A");
});

test("Teacher: exactly one item is active", () => {
  for (const p of ["/courses", "/courses/abc", "/courses/abc/learn/l1"]) assert.equal(active(p, teacher), "Khóa học", p);
  assert.equal(active("/teacher/courses", teacher), "Quản lý khóa học");
  assert.equal(active("/teacher/courses/c1", teacher), "Quản lý khóa học");
  assert.equal(active("/speaking/history", teacher), "Luyện Nói");
  assert.equal(active("/profile", teacher), null);
  for (const p of ["/courses", "/teacher/courses", "/assignments"]) {
    const n = teacher.filter((_, i) => i === activeNavIndex(p, teacher)).length;
    assert.equal(n, 1, `exactly one active on ${p}`);
  }
});

test("Student: catalog and learning space (dashboard) are distinct and each active on its own route", () => {
  assert.equal(active("/courses", student), "Khóa học");
  assert.equal(active("/courses/abc", student), "Khóa học");
  assert.equal(active("/dashboard", student), "Bảng điều khiển");
  assert.equal(active("/analytics", student), "Phân tích AI");
  assert.equal(active("/coursesx", student), null); // prefix must be a whole segment
});

test("Admin: exact rules still apply through the same function", () => {
  const admin = ADMIN_PRIMARY_NAV;
  assert.equal(active("/admin", admin), "Tổng quan");
  assert.equal(active("/admin/users", admin), "Người dùng");
  assert.equal(active("/admin/ai/limits", admin), "Model AI");
  assert.equal(active("/teacher/courses/c1", admin), "Quản lý khóa học");
});

test("most specific href wins when several match", () => {
  const items = [{ href: "/a" }, { href: "/a/b" }];
  assert.equal(activeNavIndex("/a/b/c", items), 1);
  assert.equal(activeNavIndex("/a/x", items), 0);
  assert.equal(activeNavIndex("/z", items), -1);
});
