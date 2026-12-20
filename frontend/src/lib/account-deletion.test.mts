// Run with: node --test src/lib/account-deletion.test.mts   (Node >= 22.18 strips the types itself)
import assert from "node:assert/strict";
import { test } from "node:test";
import {
  allowedCountRows,
  blockedCountRows,
  canChangeAccountState,
  canOfferDeletion,
  emailConfirmationMatches,
  isConfirmedDeletion,
  // @ts-expect-error TS5097: Node's test runner needs the explicit extension; the app build never imports this file.
} from "./account-deletion.ts";

test("e-mail confirmation is exact (only surrounding spaces ignored)", () => {
  assert.equal(emailConfirmationMatches("hv.a@example.com", "hv.a@example.com"), true);
  assert.equal(emailConfirmationMatches("  hv.a@example.com ", "hv.a@example.com"), true);
  assert.equal(emailConfirmationMatches("HV.A@example.com", "hv.a@example.com"), false);
  assert.equal(emailConfirmationMatches("hv.a@example.co", "hv.a@example.com"), false);
  assert.equal(emailConfirmationMatches("", "hv.a@example.com"), false);
  assert.equal(emailConfirmationMatches("", ""), false);
});

test("Xóa is offered only for non-admin, non-self rows while the feature is on", () => {
  const me = "admin-1";
  assert.equal(canOfferDeletion({ id: "u1", role: "student" }, me, true), true);
  assert.equal(canOfferDeletion({ id: "u2", role: "teacher" }, me, true), true);
  // owner policy 2026-12-07: another Admin may be offered (the database still refuses the last active Admin); the Primary Admin never
  assert.equal(canOfferDeletion({ id: "a2", role: "admin" }, me, true), true);
  assert.equal(canOfferDeletion({ id: "pa", role: "admin", primaryAdmin: true, deletionProtected: true }, me, true), false);
  assert.equal(canOfferDeletion({ id: "pa", role: "admin", primaryAdmin: true }, me, true), false);
  assert.equal(canOfferDeletion({ id: me, role: "admin" }, me, true), false);
  assert.equal(canOfferDeletion({ id: me, role: "student" }, me, true), false);
  assert.equal(canOfferDeletion({ id: "u1", role: "student" }, me, false), false);
  assert.equal(canOfferDeletion({ id: "u1", role: "student" }, undefined, true), false);
  assert.equal(canOfferDeletion({ id: "p1", role: "student", deletionProtected: true }, me, true), false);
  assert.equal(canOfferDeletion({ id: "p2", role: "teacher", deletionProtected: false }, me, true), true);
});

test("Khóa / Hạn chế / role change are never offered for the Primary Admin", () => {
  assert.equal(canChangeAccountState({ primaryAdmin: true }), false);
  assert.equal(canChangeAccountState({ primaryAdmin: false }), true);
  assert.equal(canChangeAccountState({}), true);
});

test("count rows keep the allowlist order and hide zeros; unknown blockers still get a label", () => {
  assert.deepEqual(
    allowedCountRows({ courses: 0, chat_messages: 3, enrollments: 1, progress: 0 }).map((r) => [r.key, r.count]),
    [["enrollments", 1], ["chat_messages", 3]],
  );
  const blocked = blockedCountRows({ CONSENT_RECORDS: 2, SOMETHING_NEW: 1, AUDIT_RECORDS: 0 });
  assert.deepEqual(blocked.map((r) => r.key), ["CONSENT_RECORDS", "SOMETHING_NEW"]);
  assert.equal(blocked[1].label, "Dữ liệu liên kết khác");
});

test("success is shown only for a confirmed committed deletion", () => {
  assert.equal(isConfirmedDeletion({ status: "deleted" }), true);
  assert.equal(isConfirmedDeletion({ status: "blocked" }), false);
  assert.equal(isConfirmedDeletion(undefined), false);
  assert.equal(isConfirmedDeletion(null), false);
});
