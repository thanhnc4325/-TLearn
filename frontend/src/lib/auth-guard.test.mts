import test from "node:test";
import assert from "node:assert/strict";
// @ts-expect-error TS5097: Node's test runner needs the explicit extension; the app build never imports this file.
import { guardDecision } from "./auth-guard.ts";

test("the privacy page is public: an anonymous visitor is not redirected", () => {
  assert.deepEqual(guardDecision("/privacy", null, false, false), { redirect: null, wait: false });
});

test("a protected page without a token redirects to login", () => {
  assert.equal(guardDecision("/profile", null, false, false).redirect, "/login?next=%2Fprofile");
});

test("an admin may open course management but not other teacher pages", () => {
  const admin = { role: "admin", accountStatus: "active" } as const;
  assert.equal(guardDecision("/teacher/courses", admin, true, false).redirect, null);
  assert.equal(guardDecision("/teacher/courses/c1", admin, true, false).redirect, null);
  assert.equal(guardDecision("/teacher/training-data", admin, true, false).redirect, "/admin");
});

test("a pending student may open /profile (consent settings) but not /dashboard", () => {
  const u = { role: "student", accountStatus: "pending_activation" } as const;
  assert.equal(guardDecision("/profile", u, true, false).redirect, null);
  assert.equal(guardDecision("/dashboard", u, true, false).redirect, "/pending-activation");
});
