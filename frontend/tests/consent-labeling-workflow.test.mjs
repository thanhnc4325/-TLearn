// Run: node --test tests/consent-labeling-workflow.test.mjs
// Consent & labeling workflow (2026-12-14): source-level guarantees of the UI contract. The behaviour itself is proven against a real PostgreSQL by
// backend/tests/integration/test_consent_labeling_workflow_pg.py; these tests pin the wording, the absence of dark patterns and the backend-only authority.
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

const read = (p) => fs.readFileSync(path.resolve(import.meta.dirname, "..", p), "utf8");
const modal = read("src/features/training-data/SpeakingEntryConsentModal.tsx");
const gate = read("src/features/training-data/SpeakingEntryGate.tsx");
const speakingLayout = read("src/app/speaking/layout.tsx");
const rootLayout = read("src/app/layout.tsx");
const manage = read("src/app/speaking/training-consent/page.tsx");
const queue = read("src/app/teacher/training-data/student/page.tsx");
const admin = read("src/app/admin/ai/training-data/consent-status/page.tsx");
const svc = read("src/services/training-data.service.ts");

test("Student dialog: the owner's title, the two owner answers, the success message", () => {
  assert.match(modal, /PROGRAM_TITLE = "Tham gia chương trình cải thiện AI TLearn"/);
  assert.match(modal, />\s*Tôi không tham gia lúc này\s*</);
  assert.match(modal, /"Đang lưu\.\.\." : "Tôi đồng ý tham gia"/);
  assert.match(modal, /JOINED_MESSAGE = "Bạn đã đăng ký tham gia chương trình cải thiện AI TLearn\."/);
  assert.match(gate, /\{JOINED_MESSAGE\}/);
});

test("Student dialog: no pre-ticked box, no default answer, both answers look the same, focus on the dialog", () => {
  assert.doesNotMatch(modal, /type="checkbox"|defaultChecked|checked=\{true\}/);
  const buttons = modal.match(/<Button[^>]*>/g) ?? [];
  assert.equal(buttons.length, 2);
  for (const b of buttons) assert.match(b, /variant="outline"/);
  assert.match(modal, /dialog\.current\?\.focus\(\)/);
  assert.doesNotMatch(modal, /autoFocus/);
});

test("Student dialog: the backend decides when it is due and stores the decision; nothing is remembered in the browser", () => {
  assert.match(modal, /st\.show_speaking_entry_prompt/);
  assert.match(modal, /trainingParticipation\.grant\(st\.policy\.version as string, st\.policy\.sha256 as string, "student_speaking_entry"\)/);
  assert.match(modal, /trainingParticipation\.decline\("student_speaking_entry"\)/);
  for (const src of [modal, gate]) assert.doesNotMatch(src, /localStorage|sessionStorage|document\.cookie/);
});

test("Student dialog: mounted on Speaking entry only (not globally, not on the management page or the public share page)", () => {
  assert.match(speakingLayout, /<SpeakingEntryGate \/>/);
  assert.doesNotMatch(rootLayout, /ParticipationOnboarding|SpeakingEntryGate/);
  assert.match(gate, /"\/speaking\/training-consent", "\/speaking\/share"/);
});

test("Student dialog and management page never claim an automatic hand-over that is not active", () => {
  assert.match(modal, /st\.auto_submission_active\s*\?/);
  assert.match(manage, /p\.auto_submission_active\s*\?/);
  assert.doesNotMatch(manage, /tự động được gửi cho giáo viên review \(ẩn danh\)\. Bạn có thể rút/);
});

test("Management area: the five states and backend-driven actions; a closed programme is explained", () => {
  for (const s of ["NOT_DECIDED", "GRANTED", "DECLINED", "WITHDRAWN", "RECONSENT_REQUIRED"]) assert.match(manage, new RegExp(`${s}: "`));
  assert.match(manage, /p\.actions\.can_join/);
  assert.match(manage, /p\.actions\.can_withdraw/);
  assert.match(manage, /data-testid="program-closed"/);
  assert.match(manage, />Chương trình cải thiện AI</);
});

test("Speaking practice page: the programme button is gone, the other links and the management route stay (owner decision 2026-12-17)", () => {
  const speaking = read("src/app/speaking/page.tsx");
  assert.doesNotMatch(speaking, /Chương trình cải thiện AI|training-consent/);
  for (const href of ["/speaking/ai-partner", "/speaking/practice", "/speaking/history"]) assert.ok(speaking.includes(`href="${href}"`), href);
  assert.match(manage, /export default function TrainingConsentPage/);
  assert.match(manage, /<ParticipationPanel /);
  assert.match(read("src/app/profile/page.tsx"), /<ConsentSettings \/>/);   // the account-level AI-training consent stays in the profile
});

test("Teacher queue: participation status and a distinct message for every empty-queue reason", () => {
  const reasons = ["SCHEMA_NOT_READY", "NOT_PARTICIPATING", "RECONSENT_REQUIRED", "NO_PENDING_SAMPLES", "ALL_PENDING_CLAIMED", "NOTHING_ASSIGNABLE_TO_YOU"];
  const msgs = reasons.map((r) => (queue.match(new RegExp(`${r}: "([^"]+)"`)) ?? [])[1]);
  msgs.forEach((m, i) => assert.ok(m, reasons[i]));
  assert.equal(new Set(msgs).size, reasons.length);
  assert.match(queue, /data-testid="participation-status"/);
  for (const h of ["Bản ghi tôi đang nhận", "Hàng đợi chờ review", "Lịch sử review của tôi"]) assert.ok(queue.includes(h) || read("src/app/teacher/training-data/student/page.tsx").includes(h), h);
});

test("Admin page is read-only and the service calls match the backend routes", () => {
  assert.doesNotMatch(admin, /method: "(PUT|POST|DELETE)"|\.grant\(|\.withdraw\(|\.decline\(/);
  assert.match(svc, /`\$\{A\}\/consent-status\/summary`/);
  assert.match(svc, /`\$\{A\}\/consent-status\/users\/\$\{encodeURIComponent\(userId\)\}`/);
  assert.match(svc, /`\$\{A\}\/diagnostics\/labeling-pipeline`/);
  assert.match(svc, /`\$\{A\}\/diagnostics\/submissions\/\$\{encodeURIComponent\(submissionId\)\}\/eligibility`/);
  assert.match(svc, /queueOverview: \(\) => apiClient<TeacherQueueOverview>\(`\$\{T\}\/queue-overview`\)/);
});
