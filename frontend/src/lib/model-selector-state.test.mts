// Run with: node --test src/lib/model-selector-state.test.mts   (Node >= 22.18 strips the types itself)
import assert from "node:assert/strict";
import { test } from "node:test";
// @ts-expect-error TS5097: Node's test runner needs the explicit extension; the app build never imports this file.
import { autoSelection, selectorStatus, submitBlocked } from "./model-selector-state.ts";

const base = { optionId: "opt_base", label: "Qwen3:8B (Khuyến nghị)", selectable: true, recommended: true };
const cand = { optionId: "opt_cand", label: "Candidate", selectable: true, recommended: false };

test("loading, error and off take precedence", () => {
  assert.equal(selectorStatus({ loading: true, error: false, payload: null }), "loading");
  assert.equal(selectorStatus({ loading: false, error: true, payload: null }), "error");
  assert.equal(selectorStatus({ loading: false, error: false, payload: null }), "off");
});

test("the recommended deployed model alone: ready and pre-selected", () => {
  const p = { options: [base], recommendedAvailable: true };
  assert.equal(selectorStatus({ loading: false, error: false, payload: p }), "ready");
  assert.equal(autoSelection(p), "opt_base");
});

test("no options at all is the empty state (retry offered, submit blocked, nothing selected)", () => {
  const p = { options: [], recommendedAvailable: false };
  assert.equal(selectorStatus({ loading: false, error: false, payload: p }), "empty");
  assert.equal(autoSelection(p), null);
  assert.equal(submitBlocked("empty", null), true);
});

test("baseline unavailable but a candidate is eligible: NEVER auto-select it; the user must choose", () => {
  const p = { options: [cand], recommendedAvailable: false };
  assert.equal(selectorStatus({ loading: false, error: false, payload: p }), "choose");
  assert.equal(autoSelection(p), null);
  assert.equal(submitBlocked("choose", null), true);
  assert.equal(submitBlocked("choose", "opt_cand"), false);
});

test("a candidate listed first is not selected over the recommended model", () => {
  const p = { options: [cand, base], recommendedAvailable: true };
  assert.equal(autoSelection(p), "opt_base");
});

test("a non-selectable recommended flag is ignored", () => {
  assert.equal(autoSelection({ options: [{ ...base, selectable: false }], recommendedAvailable: true }), null);
});

test("submit blocking per state", () => {
  assert.equal(submitBlocked("loading", null), true);
  assert.equal(submitBlocked("error", null), true);
  assert.equal(submitBlocked("ready", "opt_base"), false);
  assert.equal(submitBlocked("off", null), false);
});
