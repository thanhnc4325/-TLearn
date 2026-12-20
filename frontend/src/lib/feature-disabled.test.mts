// Run with: node --test src/lib/feature-disabled.test.mts   (Node >= 22.18 strips the types itself)
import assert from "node:assert/strict";
import { test } from "node:test";
// @ts-expect-error TS5097: Node's test runner needs the explicit extension; the app build never imports this file.
import { isTrainingDataEndpoint, isTrainingFeatureDisabled } from "./feature-disabled.ts";

const off = (endpoint: string) => ({ status: 404, detail: "Not Found", endpoint, message: "API Error: 404 Not Found" });

test("FastAPI route-not-found body on every Training-Data endpoint family means 'feature disabled'", () => {
  for (const ep of [
    "/admin/training-data/overview",
    "/admin/training-data/samples?page=1&page_size=20",
    "/teacher/training-data/tasks",
    "/teacher/training-data/student-queue?limit=20&offset=0",
    "/speaking/training-consents",
    "/speaking/submissions/3f2c1d9e-0000-4000-8000-000000000000/training-consent",
    "/speaking/submissions/3f2c1d9e-0000-4000-8000-000000000000/training-consent/history",
  ]) assert.equal(isTrainingFeatureDisabled(off(ep)), true, ep);
});

test("a 404 for a missing resource (application error with a 'message', no 'detail') is NOT 'feature disabled'", () => {
  const e = { status: 404, message: "Không tìm thấy mẫu.", detail: undefined, endpoint: "/admin/training-data/samples/abc" };
  assert.equal(isTrainingFeatureDisabled(e), false);
});

test("'Not Found' on a NON-Training endpoint (wrong URL elsewhere) is NOT 'feature disabled'", () => {
  assert.equal(isTrainingFeatureDisabled(off("/lessons/abc")), false);
  assert.equal(isTrainingFeatureDisabled(off("/admin/ai/center/overview")), false);
  assert.equal(isTrainingFeatureDisabled(off("/admin/training-datax/overview")), false); // prefix look-alike
  assert.equal(isTrainingFeatureDisabled(off("/speaking/submissions/abc/other")), false);
});

test("another 404 detail text is not the route-not-found body", () => {
  assert.equal(isTrainingFeatureDisabled({ status: 404, detail: "Task missing", endpoint: "/admin/training-data/teacher-tasks/x" }), false);
});

test("401, 403 and 5xx never mean 'feature disabled', even with the same body text", () => {
  for (const status of [401, 403, 409, 422, 500, 502, 503]) {
    assert.equal(isTrainingFeatureDisabled({ ...off("/admin/training-data/overview"), status }), false, String(status));
  }
});

test("an unparsable / empty error body (no detail) keeps its real error", () => {
  assert.equal(isTrainingFeatureDisabled({ status: 404, message: "API Error: 404 Not Found", endpoint: "/admin/training-data/overview" }), false);
  assert.equal(isTrainingFeatureDisabled({ status: 404, detail: undefined, endpoint: undefined }), false);
});

test("non-error values are handled", () => {
  for (const v of [null, undefined, "Not Found", 404, {}, new Error("Not Found")]) assert.equal(isTrainingFeatureDisabled(v), false);
});

test("endpoint classifier", () => {
  assert.equal(isTrainingDataEndpoint("/admin/training-data"), true);
  assert.equal(isTrainingDataEndpoint(undefined), false);
  assert.equal(isTrainingDataEndpoint(""), false);
});
