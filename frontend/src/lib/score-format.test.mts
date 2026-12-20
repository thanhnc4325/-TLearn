// Run with: node --test src/lib/score-format.test.mts   (Node >= 22.18 strips the types itself)
import assert from "node:assert/strict";
import { test } from "node:test";
// @ts-expect-error TS5097: Node's test runner needs the explicit extension; the app build never imports this file.
import { formatScore } from "./score-format.ts";

test("shows at most two decimals and no trailing zeros", () => {
  assert.equal(formatScore(31.25), "31.25");
  assert.equal(formatScore(12.5), "12.5");
  assert.equal(formatScore(81), "81");
  assert.equal(formatScore(81.250000001), "81.25");
  assert.equal(formatScore(16.666666), "16.67");
  assert.equal(formatScore(0), "0");
  assert.equal(formatScore(100), "100");
});

test("a non-finite number never reaches the screen as NaN", () => {
  assert.equal(formatScore(Number.NaN), "-");
  assert.equal(formatScore(Number.POSITIVE_INFINITY), "-");
});
