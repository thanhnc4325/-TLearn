// Run: node --test tests/auth-guard.test.mjs   (Node >= 22.18 strips TypeScript types natively; no extra dependency)
import test from "node:test";
import assert from "node:assert/strict";
import { guardDecision, homeFor } from "../src/lib/auth-guard.ts";

const active = (role) => ({ role, accountStatus: "active" });
const pending = (role) => ({ role, accountStatus: "pending_activation" });

test("anonymous visitor: public pages render, protected pages redirect to login with next", () => {
  assert.deepEqual(guardDecision("/login", null, false, false), { redirect: null, wait: false });
  assert.deepEqual(guardDecision("/", null, false, false), { redirect: null, wait: false });
  assert.deepEqual(guardDecision("/speaking", null, false, false), { redirect: "/login?next=%2Fspeaking", wait: true });
  assert.equal(guardDecision("/admin/users", null, false, false).redirect, "/login?next=%2Fadmin%2Fusers");
});
test("token present but identity not confirmed: wait, never render protected content, never redirect to login", () => {
  assert.deepEqual(guardDecision("/dashboard", null, true, true), { redirect: null, wait: true });
  assert.deepEqual(guardDecision("/dashboard", null, true, false), { redirect: null, wait: true });
});
test("pending student/teacher may only use speaking, profile and the pending page", () => {
  for (const role of ["student", "teacher"]) {
    assert.equal(guardDecision("/speaking/history", pending(role), true, false).redirect, null);
    assert.equal(guardDecision("/profile", pending(role), true, false).redirect, null);
    assert.equal(guardDecision("/courses", pending(role), true, false).redirect, "/pending-activation");
    assert.equal(guardDecision("/teacher/speaking", pending(role), true, false).redirect, "/pending-activation");
  }
  assert.equal(guardDecision("/speakingx", pending("student"), true, false).redirect, "/pending-activation"); // prefix must not leak
});
test("role guard: admin area only for admin, teacher area only for teacher", () => {
  assert.equal(guardDecision("/admin/ai", active("admin"), true, false).redirect, null);
  assert.equal(guardDecision("/admin/ai", active("student"), true, false).redirect, "/dashboard");
  assert.equal(guardDecision("/admin", active("teacher"), true, false).redirect, "/courses");
  assert.equal(guardDecision("/teacher/speaking", active("teacher"), true, false).redirect, null);
  assert.equal(guardDecision("/teacher/speaking", active("student"), true, false).redirect, "/dashboard");
  assert.equal(guardDecision("/teacher/speaking", active("admin"), true, false).redirect, "/admin");
  assert.equal(guardDecision("/administrator", active("student"), true, false).redirect, null); // not under /admin
});
test("course management is shared: admin may open /teacher/courses, other teacher pages stay teacher-only", () => {
  for (const p of ["/teacher/courses", "/teacher/courses/abc-123"]) {
    assert.deepEqual(guardDecision(p, active("admin"), true, false), { redirect: null, wait: false });
    assert.deepEqual(guardDecision(p, active("teacher"), true, false), { redirect: null, wait: false });
    assert.equal(guardDecision(p, active("student"), true, false).redirect, "/dashboard");
    assert.equal(guardDecision(p, pending("teacher"), true, false).redirect, "/pending-activation");
    assert.equal(guardDecision(p, null, false, false).redirect, `/login?next=${encodeURIComponent(p)}`);
  }
  for (const p of ["/teacher", "/teacher/speaking", "/teacher/training-data", "/teacher/synthetic-gold", "/teacher/assignments", "/teacher/coursesx"]) {
    assert.equal(guardDecision(p, active("admin"), true, false).redirect, "/admin", p);
  }
});
test("activated users reach ordinary pages; homeFor maps each role", () => {
  assert.equal(guardDecision("/dashboard", active("student"), true, false).redirect, null);
  assert.equal(homeFor(active("admin")), "/admin");
  assert.equal(homeFor(active("teacher")), "/courses");
  assert.equal(homeFor(active("student")), "/dashboard");
  assert.equal(homeFor(pending("teacher")), "/pending-activation");
});
