// Run: node --test tests/speaking-review.test.mjs
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { REVIEW_STATUS, GROUPS, RUBRIC, STAGES, finishedSteps, gpuText, isFinal, isWaiting, reviewProblem, signed, statusOf, toggleLabel } from "../src/features/speaking-review/status.ts";
import { CHECK_LABEL, REASON_LABEL, blockedReason } from "../src/features/training-data/eligibility-labels.ts";
import { guardDecision } from "../src/lib/auth-guard.ts";

const SRC = path.resolve(import.meta.dirname, "../src");
const read = (p) => fs.readFileSync(path.join(SRC, p), "utf8");
const MIGRATION = path.resolve(import.meta.dirname, "../../backend/alembic/versions/o5f8h0j2l4n6_unified_speaking_review.py");

test("every backend status has exactly one label; an unknown one is never shown as a success", { skip: !fs.existsSync(MIGRATION) }, () => {
  const block = fs.readFileSync(MIGRATION, "utf8").match(/^STATUSES = \(([\s\S]*?)^\)/m)[1];
  assert.deepEqual(Object.keys(REVIEW_STATUS).sort(), [...block.matchAll(/"([A-Z_]+)"/g)].map((m) => m[1]).sort());
  assert.equal(new Set(Object.values(REVIEW_STATUS).map((s) => s.label)).size, Object.keys(REVIEW_STATUS).length);
  assert.deepEqual(statusOf("SOMETHING_NEW"), { label: "Chưa xác định", tone: "secondary" });
});

test("the Student tracker moves forward along the workflow and a failure is not a finished step", () => {
  const order = ["SUBMITTED", "AI_PROCESSING", "AI_EVALUATED", "WAITING_FOR_TEACHER", "TEACHER_REVIEWING", "TEACHER_REVIEW_COMPLETED", "WAITING_FOR_ADMIN", "ADMIN_REVIEWING", "ADMIN_APPROVED"];
  const steps = order.map(finishedSteps);
  assert.deepEqual(steps, [...steps].sort((a, b) => a - b));
  assert.equal(finishedSteps("AI_FAILED"), 1);
  assert.equal(finishedSteps("ADMIN_REJECTED"), 4);
});

test("pages keep polling while somebody else has to act, and stop at a final state or a failure that waits for the Student", () => {
  for (const s of ["ADMIN_APPROVED", "ADMIN_REJECTED"]) assert.ok(isFinal(s) && !isWaiting(s));
  assert.equal(isWaiting("AI_FAILED"), false);
  for (const s of ["SUBMITTED", "AI_PROCESSING", "WAITING_FOR_TEACHER", "ADMIN_REVIEWING", "TEACHER_ASSIGNMENT_FAILED"]) assert.ok(isWaiting(s), s);
});

test("rubric: 40/25/20/15 = 100", () => {
  assert.deepEqual(RUBRIC.map((r) => r.max), [40, 25, 20, 15]);
  assert.equal(RUBRIC.reduce((s, r) => s + r.max, 0), 100);
});

test("review form: empty, out-of-range and non-numeric scores are refused; a decimal comma is accepted", () => {
  const ok = { content: "30", grammar: "17,5", vocabulary: "14", fluency: "0" };
  const call = (over = {}, labels = ["off_topic"], e = "giải thích đủ dài", f = "nhận xét đủ dài") => reviewProblem({ ...ok, ...over }, labels, e, f);
  assert.equal(call(), null);
  for (const bad of ["", " ", "41", "-1", "abc", "NaN", "Infinity"]) assert.match(call({ content: bad }), /Nội dung/, JSON.stringify(bad));
  assert.match(call({}, []), /nhãn/);
  assert.match(call({}, ["off_topic"], "ngắn"), /Giải thích/);
  assert.match(call({}, ["off_topic"], undefined, "   "), /Nhận xét/);
});

test("contradicting labels replace each other", () => {
  assert.deepEqual(toggleLabel(["ai_score_agree", "audio_clear"], "ai_score_too_low"), ["audio_clear", "ai_score_too_low"]);
  assert.deepEqual(toggleLabel(["off_topic"], "off_topic"), []);
  assert.deepEqual([signed(2), signed(-1.5), signed(0)], ["+2", "-1.5", "0"]);
});

const exists = (p) => fs.existsSync(path.join(SRC, p));
const walk = (d) => fs.readdirSync(d, { withFileTypes: true }).flatMap((e) => (e.isDirectory() ? walk(path.join(d, e.name)) : [path.join(d, e.name)]));

test("there is no separate Demo module: no route, menu, label or API path", () => {
  for (const p of ["app/admin/demo", "app/teacher/demo-review", "app/speaking/demo", "features/demo", "services/demo.service.ts"]) assert.ok(!exists(p), p);
  for (const f of walk(SRC).filter((f) => /\.tsx?$/.test(f))) {
    const src = fs.readFileSync(f, "utf8");
    assert.doesNotMatch(src, /["'`(]\/(admin|speaking|teacher)?\/?demo(-review)?[/"'`?]/, f);
    assert.doesNotMatch(src, /Chế độ Demo|Chấm bài Demo|Trung tâm Demo|\(Demo\)/, f);
  }
});

test("the review stage lives in the existing pages and stays closed to other roles", () => {
  assert.match(read("app/speaking/history/page.tsx"), /<ReviewProgressCard submissionId=\{item\.id\} full/);
  assert.match(read("app/teacher/training-data/student/page.tsx"), /<SpeakingReviewQueue \/>\s*[\s\S]*<LabelingConsentGate>/); // routed work is not behind the labelling-programme consent
  assert.match(read("app/admin/ai/training-data/student/page.tsx"), /<SpeakingReviewInbox \/>[\s\S]*<SampleInbox source="student" \/>/);
  const u = (role) => ({ role, accountStatus: "active" });
  const ok = (p, role) => guardDecision(p, u(role), true, false).redirect === null;
  assert.ok(ok("/teacher/training-data/student/x", "teacher") && ok("/admin/ai/training-data/student", "admin") && ok("/speaking/history", "student"));
  assert.ok(!ok("/teacher/training-data/student/x", "student") && !ok("/admin/ai/training-data/student", "teacher") && !ok("/admin/ai/training-data/student", "student"));
});

test("Admin filters: every stage the Owner asked for, dataset eligibility apart from the Admin decision", () => {
  const keys = GROUPS.map((g) => g.key);
  for (const k of ["waiting_teacher", "teacher_reviewing", "teacher_completed", "waiting_admin", "approved", "rejected", "dataset_eligible", "dataset_blocked"]) assert.ok(keys.includes(k), k);
  assert.equal(new Set(GROUPS.map((g) => g.label)).size, GROUPS.length);
});

test("every reason a recording is kept out of a dataset has a plain explanation", () => {
  assert.match(blockedReason({ code: "NO_TRAINING_SAMPLE", source: "candidate" }), /học viên đồng ý/);
  const checks = [...fs.readFileSync(path.resolve(import.meta.dirname, "../../backend/app/services/training_data/ingestion_service.py"), "utf8").matchAll(/_chk\("([a-z_]+)"/g)].map((m) => m[1]);
  assert.ok(checks.length > 10);
  for (const c of checks) assert.ok(CHECK_LABEL[c], c);
  const codes = fs.readFileSync(path.resolve(import.meta.dirname, "../../backend/app/services/training_data/labeling_eligibility.py"), "utf8").match(/CATEGORY = \{([\s\S]*?)\n\}/)[1];
  for (const [, c] of codes.matchAll(/"([A-Z_]+)":/g)) assert.ok(REASON_LABEL[c], c);
});

test("AI-training consent is not asked, sent as required or enforced when signing in or registering", () => {
  for (const p of ["app/login/page.tsx", "app/register/page.tsx"]) assert.doesNotMatch(read(p), /consents\.aiTraining/, p);
  assert.match(read("components/consent/ConsentCheckboxes.tsx"), /filter\(\(d\) => d\.type === "service_processing"\)/);
});

test("withdrawing AI training keeps the session; only the service consent signs out", () => {
  const src = read("components/consent/ConsentSettings.tsx");
  const i = src.indexOf("if (!service) {");
  assert.ok(i > 0 && src.indexOf("return;", i) < src.indexOf("authService.logout()", i));
});

test("seven separate states, in order: Admin approval is not eligibility, ingestion or training", () => {
  assert.deepEqual(STAGES.map((s) => s.key), ["submitted", "aiScored", "teacherReviewed", "adminApproved", "datasetEligible", "ingested", "usedInTraining"]);
  assert.equal(new Set(STAGES.map((s) => s.label)).size, 7);
});

test("after a rejection the Student sees the Admin reason and the Teacher's written feedback, and no score, label or internal note", () => {
  const page = read("features/speaking-review/StudentReviewProgress.tsx");
  assert.match(page, /d\.adminDecision && <DecisionView/);
  assert.match(page, /d\.teacherFeedback && <TeacherFeedbackView feedback=\{d\.teacherFeedback\}/);
  const view = read("features/speaking-review/ReviewParts.tsx").match(/export function TeacherFeedbackView[\s\S]*?\n\}\n/)[0];
  assert.match(view, /feedback\.feedback/);
  for (const internal of ["scores", "labels", "explanation", "difference", "overall"]) assert.ok(!view.includes(internal), internal);
  assert.match(read("types/speaking-review.ts"), /teacherFeedback: \{ feedback: string; submittedAt: string \| null \} \| null;/);
});

test("GPU state: an unknown temperature is never shown as a value, the two limits are named", () => {
  const g = (temperatureC, state) => gpuText({ temperatureC, state, warnC: 80, stopC: 83 });
  assert.match(g(null, "unmonitored"), /không đọc được.*toàn bộ AI tạm dừng/);
  assert.equal(g(61, "ok"), "61°C");
  assert.match(g(81, "warning"), /81°C.*cảnh báo 80°C/);
  assert.match(g(84, "stopped"), /AI tạm dừng.*83°C/);
});
