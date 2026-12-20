// Run: node --test tests/speaking-no-challenge.test.mjs
// Owner decision 2026-12-18: the Student is no longer asked to read four random verification words before answering. The recording is uploaded as one
// file through POST /speaking/submissions; no server-timed capture session is opened, so no verification words exist that could reach the AI grader.
// Old recordings keep their history: the review screen still says which words were left out of a recording that was scored with them.
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

const root = path.resolve(import.meta.dirname, "..");
const read = (p) => fs.readFileSync(path.resolve(root, p), "utf8");
const hook = read("src/features/speaking/useSpeakingPractice.ts");
const screens = ["src/app/speaking/page.tsx", "src/features/speaking/TopicPracticeRecorder.tsx"].map(read);

test("no verification-word box, no capture-check message on the Student recording screens", () => {
  for (const s of screens) {
    assert.doesNotMatch(s, /CaptureChallenge|CaptureOutcome|captureWords|captureProof|Từ xác nhận|từ xác nhận/);
  }
  assert.equal(fs.existsSync(path.resolve(root, "src/features/speaking/CaptureChallenge.tsx")), false);
});

test("the recording is submitted as one file; no capture session is opened", () => {
  assert.doesNotMatch(hook, /captureService|capture\/sessions|capture\.service/);
  assert.match(hook, /speakingService\.createSubmission\(trimmedTopic, blob, filename,/);
  assert.equal(fs.existsSync(path.resolve(root, "src/services/capture.service.ts")), false);
  // stays under the backend's audio_max_duration_seconds = 300
  const max = Number((hook.match(/const MAX_RECORDING_SECONDS = (\d+);/) ?? [])[1]);
  assert.ok(max > 0 && max < 300, String(max));
});

test("recording controls stay: start, timer, stop, submit", () => {
  for (const s of screens) {
    assert.match(s, /Bắt đầu ghi âm/);
    assert.match(s, /recordingSeconds/);
    assert.match(s, /stopRecording/);
    assert.match(s, /submit/);
  }
});

test("old recordings keep their history: the review screen still names words that were left out of the AI input", () => {
  assert.match(read("src/features/speaking-review/ReviewParts.tsx"), /AI không chấm phần đọc từ xác nhận phiên thu âm/);
});

test("no Student-facing text asks for verification words any more", () => {
  assert.doesNotMatch(read("src/features/training-data/TrainingConsentCard.tsx"), /bốn từ xác nhận/);
});
