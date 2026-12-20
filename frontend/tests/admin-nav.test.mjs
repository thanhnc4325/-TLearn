// Run: node --test tests/admin-nav.test.mjs
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { ADMIN_PRIMARY_NAV, MODEL_AI_NAV, isModelAiPath } from "../src/lib/admin-nav.ts";
import { guardDecision } from "../src/lib/auth-guard.ts";

const APP = path.resolve(import.meta.dirname, "../src/app");
const activePrimary = (p) => ADMIN_PRIMARY_NAV.filter((n) => n.match(p)).map((n) => n.label);
const activeAi = (p) => MODEL_AI_NAV.filter((n) => n.match(p)).map((n) => n.label);
const admin = { role: "admin", accountStatus: "active" };

test("primary Admin navigation: four items in order, Model AI beside Quản lý khóa học", () => {
  assert.deepEqual(ADMIN_PRIMARY_NAV.map((n) => [n.label, n.href]), [
    ["Tổng quan", "/admin"],
    ["Người dùng", "/admin/users"],
    ["Quản lý khóa học", "/teacher/courses"],
    ["Model AI", "/admin/ai"],
  ]);
});

test("exactly one primary item is active on each admin destination", () => {
  const cases = {
    "/admin": "Tổng quan",
    "/admin/users": "Người dùng",
    "/teacher/courses": "Quản lý khóa học",
    "/teacher/courses/c1": "Quản lý khóa học",
    "/admin/ai": "Model AI",
    "/admin/ai/documents": "Model AI",
    "/admin/ai/center/training/j1": "Model AI",
    "/admin/ai/training": "Model AI",
    "/admin/ai/training-data/external/i1": "Model AI",
    "/admin/ai/limits": "Model AI",
  };
  for (const [p, label] of Object.entries(cases)) assert.deepEqual(activePrimary(p), [label], p);
});

test("Model AI secondary navigation: five modules, existing routes, AI Center is the landing page", () => {
  assert.deepEqual(MODEL_AI_NAV.map((n) => n.label), ["AI Center", "AI Lifecycle", "AI Training", "Dữ liệu huấn luyện", "Giới hạn AI"]);
  assert.equal(MODEL_AI_NAV[0].href, "/admin/ai");
  for (const n of MODEL_AI_NAV) assert.ok(fs.existsSync(path.join(APP, n.href, "page.tsx")), `route exists: ${n.href}`);
});

test("exactly one Model AI item is active on every page of the section (incl. nested and look-alike paths)", () => {
  const cases = {
    "/admin/ai": "AI Center",
    "/admin/ai/documents": "AI Center",
    "/admin/ai/rag-eval": "AI Center",
    "/admin/ai/center": "AI Lifecycle",
    "/admin/ai/center/models/v1": "AI Lifecycle",
    "/admin/ai/center/training": "AI Lifecycle", // lifecycle training jobs, not the AI Training module
    "/admin/ai/training": "AI Training",
    "/admin/ai/training-data": "Dữ liệu huấn luyện", // must not also light up "AI Training"
    "/admin/ai/training-data/consent-policy": "Dữ liệu huấn luyện",
    "/admin/ai/limits": "Giới hạn AI",
  };
  for (const [p, label] of Object.entries(cases)) assert.deepEqual(activeAi(p), [label], p);
});

test("the AI secondary navigation belongs to the Model AI section only", () => {
  for (const p of ["/admin", "/admin/users", "/teacher/courses", "/teacher/courses/c1", "/admin/aix"]) assert.equal(isModelAiPath(p), false, p);
  for (const n of MODEL_AI_NAV) assert.equal(isModelAiPath(n.href), true, n.href);
  // Rendered by one layout, not by the shared AdminShell used on Tổng quan / Người dùng / Quản lý khóa học.
  const layout = fs.readFileSync(path.join(APP, "admin/ai/layout.tsx"), "utf8");
  assert.match(layout, /<ModelAiNav \/>/);
  const shell = fs.readFileSync(path.resolve(APP, "../components/dashboard/AdminShell.tsx"), "utf8");
  for (const markup of ["<nav", "<Link", "href=", "usePathname"]) assert.ok(!shell.includes(markup), `AdminShell must not render navigation (${markup})`);
});

test("navigation is not a permission change: every admin destination is still guarded as before", () => {
  for (const n of [...ADMIN_PRIMARY_NAV, ...MODEL_AI_NAV]) {
    assert.equal(guardDecision(n.href, admin, true, false).redirect, null, `admin may open ${n.href}`);
    const student = guardDecision(n.href, { role: "student", accountStatus: "active" }, true, false).redirect;
    assert.equal(student, "/dashboard", `student blocked from ${n.href}`);
  }
  for (const n of MODEL_AI_NAV) assert.equal(guardDecision(n.href, { role: "teacher", accountStatus: "active" }, true, false).redirect, "/courses", n.href);
  assert.equal(guardDecision("/teacher/courses", { role: "teacher", accountStatus: "active" }, true, false).redirect, null);
});
