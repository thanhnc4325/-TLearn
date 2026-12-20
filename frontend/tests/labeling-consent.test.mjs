// Run: node --test tests/labeling-consent.test.mjs
// E2E (2026-12-09): the Teacher participation consent for the AI data-labelling programme. Source-level guarantees of the UI contract
// (the behaviour itself is proven against a real backend by backend/tests/integration/test_student_teacher_admin_e2e_pg.py and the browser run).
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

const read = (p) => fs.readFileSync(path.resolve(import.meta.dirname, "..", p), "utf8");
const gate = read("src/features/training-data/LabelingConsentGate.tsx");
const svc = read("src/services/training-data.service.ts");
const hub = read("src/app/teacher/training-data/page.tsx");
const queue = read("src/app/teacher/training-data/student/page.tsx");

test("the consent is never stored in or read from the browser: the backend is the only authority", () => {
  for (const src of [gate, hub, queue]) {
    assert.doesNotMatch(src, /localStorage|sessionStorage|document\.cookie/);
  }
  assert.match(gate, /trainingDataTeacher\.labelingConsent\(\)/);
});

test("the modal offers exactly the two owner choices and sends back the server's version + exact text hash", () => {
  // 2026-12-14 (consent & labeling directive): the two answers are worded "Tôi đồng ý tham gia" / "Tôi không tham gia lúc này" and look the same
  assert.match(gate, />\{busy \? "Đang lưu\.\.\." : "Tôi đồng ý tham gia"\}</);
  assert.match(gate, />Tôi không tham gia lúc này</);
  assert.doesNotMatch(gate, /<Button ref=\{first\}|<Button disabled=\{busy\} onClick=\{onAgree\}/);
  assert.match(gate, /labelingGrant\(s\.document\.version, s\.document\.sha256\)/);
  assert.match(gate, /role="dialog" aria-modal="true"/);
  // the title and body come from the server document (never hard-coded in the page)
  assert.match(gate, /\{d\.title\}/);
  assert.match(gate, /\{d\.body\}/);
});

test("the modal is shown only when the server asks for it (should_prompt) - no re-prompt on refresh or a new sign-in", () => {
  assert.match(gate, /\(s\.should_prompt \|\| reopen\) && !s\.consent_effective/);
});

test("student data is mounted only behind the gate (queue page and hub counts)", () => {
  assert.match(queue, /<LabelingConsentGate>\{\(\) => <StudentReviewQueue \/>\}<\/LabelingConsentGate>/);
  assert.match(hub, /<LabelingConsentGate>\{\(\) => <StudentReviewCounts \/>\}<\/LabelingConsentGate>/);
  // the hub no longer loads the claims list outside the gate
  const outside = hub.split("function StudentReviewCounts")[0] + hub.split("export default function")[1];
  assert.doesNotMatch(outside.split("<LabelingConsentGate>")[0], /trainingDataTeacher\.claims/);
});

test("service calls match the backend contract", () => {
  assert.match(svc, /labelingConsent: \(\) => apiClient<LabelingConsentStatus>\(`\$\{T\}\/labeling-consent`\)/);
  assert.match(svc, /method: "PUT", body: JSON\.stringify\(\{ acknowledged: true, version, sha256 \}\)/);
  assert.match(svc, /post<LabelingConsentStatus>\(`\$\{T\}\/labeling-consent\/decline`\)/);
  assert.match(svc, /apiClient<LabelingConsentStatus>\(`\$\{T\}\/labeling-consent`, \{ method: "DELETE" \}\)/);
});
