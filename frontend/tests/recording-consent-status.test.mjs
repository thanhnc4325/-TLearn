// Run: node --test tests/recording-consent-status.test.mjs
// The student sees two SEPARATE facts about a recording: what they decided (consent) and where the recording is (labeling). These tests RENDER the real components
// (TypeScript transpiled in memory, API and data loading replaced by fixtures) and read the text a student would see. No server, no browser, no real data.
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const ts = require("typescript");
const React = require("react");
const { renderToStaticMarkup } = require("react-dom/server");
const SRC = path.resolve(import.meta.dirname, "..", "src");

let fixture = {};
const services = {
  trainingConsent: { list: () => fixture.rows, get: async () => fixture.card, history: () => [] },
  trainingParticipation: { get: async () => fixture.participation },
};
const common = {
  useLoad: (fn) => {
    if (fn === services.trainingParticipation.get) return { data: fixture.participation, loading: false, error: null, reload() {} };
    const r = fn();
    return { data: r instanceof Promise ? { c: fixture.card, p: fixture.participation } : r, loading: false, error: null, reload() {} };
  },
  Gate: ({ state, children }) => children(state.data),
  Notice: ({ children }) => React.createElement("div", null, children),
  errMsg: String,
  fmtDate: () => "01/12/2026",
};
const stubs = {
  "@/services/training-data.service": services,
  "@/components/training-data/common": common,
  "@/components/layout/Footer": { Footer: () => null },
  "next/link": { __esModule: true, default: ({ href, children }) => React.createElement("a", { href }, children) },
};
const cache = new Map();
function load(id) {
  if (stubs[id]) return stubs[id];
  if (!id.startsWith("@/")) return require(id);
  if (cache.has(id)) return cache.get(id).exports;
  const file = [".tsx", ".ts"].map((e) => path.join(SRC, id.slice(2) + e)).find((f) => fs.existsSync(f));
  const js = ts.transpileModule(fs.readFileSync(file, "utf8"), { compilerOptions: { module: "CommonJS", target: "ES2022", jsx: "react-jsx", esModuleInterop: true } }).outputText;
  const mod = { exports: {} };
  cache.set(id, mod);
  new Function("require", "module", "exports", js)(load, mod, mod.exports);
  return mod.exports;
}
const { TrainingConsentCard } = load("@/features/training-data/TrainingConsentCard");
const Page = load("@/app/speaking/training-consent/page").default;

const CLOSED = ["policy_not_approved", "adult_not_verified", "capture_time_untrusted"];
const base = { consent: "none", effective: false, reconfirm: false, processing: "not_shared", reasons: [], open: true, state: "NOT_DECIDED" };

const text = (html) => html.replace(/<[^>]+>/g, " ").replace(/\s+/g, " ").trim();
const badge = (html, id) => text((html.match(new RegExp(`<div[^>]*data-testid="${id}"[^>]*>(.*?)</div>`)) ?? [])[1] ?? "(missing)");

/** Renders the same situation on both screens. */
function screens(over) {
  const o = { ...base, ...over };
  const policy = { version: o.open ? "v-test" : null, title: "T", text: "T", sha256: o.open ? "0".repeat(64) : null };
  const shared = { submission_id: "s1", eligible: true, consent: o.consent, consent_at: null, consent_effective: o.effective, needs_reconfirmation: o.reconfirm, processing: { state: o.processing, in_released_datasets: 0 } };
  fixture = {
    rows: [{ ...shared, topic: "Chủ đề", recorded_at: "2026-12-01T00:00:00Z", can_consent: o.reasons.length === 0, reasons: o.reasons }],
    card: { ...shared, eligibility: { can_consent: o.reasons.length === 0, reasons: o.reasons }, policy },
    participation: {
      state: o.state, program_open: o.open, actions: { can_join: false, can_decline: false, can_withdraw: false, can_view_text: true },
      auto_submission_active: false, effective: false, adult_status: "adult", can_participate: false, decision_at: null, policy,
    },
  };
  const out = { page: renderToStaticMarkup(React.createElement(Page)), card: renderToStaticMarkup(React.createElement(TrainingConsentCard, { submissionId: "s1" })) };
  return Object.entries(out).map(([name, html]) => ({ name, html, text: text(html), consent: badge(html, "recording-consent"), labeling: badge(html, "submission-status") }));
}
function expectBoth(over, consent, labeling) {
  const all = screens(over);
  for (const s of all) {
    assert.equal(s.consent, consent, `${s.name}: consent`);
    assert.equal(s.labeling, labeling, `${s.name}: labeling`);
    assert.doesNotMatch(s.text, /Không tham gia \/ chưa gửi/, s.name);
  }
  return all;
}
const REFUSAL = /đã chọn không gửi|đã từ chối|Không đồng ý|Không tham gia \//;

test("programme CLOSED + undecided, management page: the owner's exact wording, nothing that reads as a refusal, nothing to do", () => {
  const [page] = screens({ open: false, reasons: CLOSED });
  assert.equal(page.consent, "Chưa cần quyết định");
  assert.equal(page.labeling, "Chưa gửi: chương trình chưa mở");
  assert.ok(page.text.includes("Bạn chưa từ chối và không cần làm gì. Bản ghi này chưa được gửi để gán nhãn huấn luyện và không được dùng để huấn luyện AI."));
  assert.doesNotMatch(page.text, REFUSAL);
  assert.doesNotMatch(page.text, /Không tham gia \/ chưa gửi|Hãy ghi âm lại|chưa được xác nhận là người trưởng thành/);
  assert.doesNotMatch(page.html, /type="checkbox"|data-testid="per-recording-(submit|decline)"/);
  assert.equal(badge(page.html, "participation-state"), "Chưa cần quyết định");
});

test("programme CLOSED + undecided, result card: not shown at all (owner decision 2026-12-17)", () => {
  assert.equal(screens({ open: false, reasons: CLOSED })[1].html, "");
  fixture.participation = null;   // the participation status could not be read: still nothing to decide for this recording
  assert.equal(renderToStaticMarkup(React.createElement(TrainingConsentCard, { submissionId: "s1" })), "");
});

test("result card: comes back when the programme opens, a decision exists or the recording is already in the process", () => {
  const closed = { open: false, reasons: CLOSED };
  const shown = {
    "programme open": {},
    "recording: granted": { ...closed, consent: "granted" },
    "recording: declined": { ...closed, consent: "declined" },
    "recording: withdrawn": { ...closed, consent: "withdrawn", processing: "withdrawn_removed" },
    "programme: granted": { ...closed, state: "GRANTED" },
    "programme: declined": { ...closed, state: "DECLINED" },
    "programme: withdrawn": { ...closed, state: "WITHDRAWN" },
    "programme: reconsent": { ...closed, state: "RECONSENT_REQUIRED" },
    "already in the queue": { ...closed, processing: "awaiting_review" },
  };
  for (const [name, over] of Object.entries(shown)) {
    const card = screens(over)[1];
    assert.match(card.html, /data-testid="submission-status-card"/, name);
    assert.match(card.html, /href="\/speaking\/training-consent"/, name);   // the way to manage or withdraw a decision is always there
  }
});

test("programme open + undecided: not decided, not sent, and still not a refusal", () => {
  for (const s of expectBoth({}, "Chưa quyết định", "Chưa gửi")) assert.doesNotMatch(s.text, REFUSAL, s.name);
  const [page] = screens({});
  assert.equal(badge(page.html, "participation-state"), "Chưa quyết định");
});

test("granted: 'Đã đồng ý' only when the backend says the consent is effective", () => {
  expectBoth({ consent: "granted", effective: true }, "Đã đồng ý", "Chưa gửi");
  expectBoth({ consent: "granted", effective: false, reconfirm: false, reasons: ["adult_not_verified"] }, "Chưa xác định", "Chưa gửi");
});

test("declined: 'Bạn đã chọn không gửi' only for a recorded decline", () => {
  for (const s of expectBoth({ consent: "declined" }, "Bạn đã chọn không gửi", "Chưa gửi")) assert.doesNotMatch(s.text, /Bạn chưa từ chối/, s.name);
  for (const s of expectBoth({ consent: "declined", open: false, reasons: CLOSED }, "Bạn đã chọn không gửi", "Chưa gửi: chương trình chưa mở")) assert.doesNotMatch(s.text, /Bạn chưa từ chối/, s.name);
});

test("withdrawn: the decision and the removal are two separate lines", () => {
  expectBoth({ consent: "withdrawn", processing: "withdrawn_removed", reasons: ["already_withdrawn"] }, "Đã rút", "Đã gỡ khỏi quy trình");
  expectBoth({ consent: "withdrawn", processing: "withdrawn_pending_dataset_replacement", reasons: ["already_withdrawn"] }, "Đã rút", "Đã gỡ, đang thay tập dữ liệu");
});

test("reconfirmation required", () => {
  expectBoth({ consent: "granted", reconfirm: true, processing: "awaiting_review" }, "Cần xác nhận lại", "Chờ review");
});

test("blocked by another rule while the programme is open: the reason is shown, not a refusal", () => {
  for (const s of expectBoth({ reasons: ["recorded_before_policy_approval"] }, "Chưa quyết định", "Chưa gửi")) {
    assert.match(s.text, /trước khi chính sách hiện hành được phê duyệt/, s.name);
    assert.doesNotMatch(s.text, REFUSAL, s.name);
  }
});

test("in the queue: every backend state has its own labeling label", () => {
  const states = {
    awaiting_review: "Chờ review", under_teacher_review: "Đang review", teacher_reviewed: "Chờ Admin",
    approved_for_training: "Đã duyệt", not_used: "Không sử dụng", audio_deleted: "Đã xóa âm thanh",
  };
  for (const [processing, label] of Object.entries(states)) expectBoth({ consent: "granted", effective: true, processing }, "Đã đồng ý", label);
});

test("consent is never inferred from the labeling state, and unknown values are not guessed", () => {
  const labels = ["none", "granted", "declined", "withdrawn"].map((consent) => screens({ consent, effective: consent === "granted" })[0].consent);
  assert.deepEqual(labels, ["Chưa quyết định", "Đã đồng ý", "Bạn đã chọn không gửi", "Đã rút"]); // same not_shared, four different decisions
  expectBoth({ consent: "none", processing: "awaiting_review" }, "Chưa xác định", "Chờ review");
  expectBoth({ consent: "none", processing: "withdrawn_removed" }, "Chưa xác định", "Đã gỡ khỏi quy trình");
  expectBoth({ consent: "granted", effective: true, processing: "something_new" }, "Đã đồng ý", "Chưa xác định");
});
