// Run: node --test tests/speaking-reference-ux.test.mjs
// Owner approval 2026-12-20 "SPEAKING REFERENCE UX IMPROVEMENT": read-aloud sentences get the label "Câu mẫu luyện nói", a large sentence, a sample-pronunciation
// button that uses only the device's English voice (no AI model, no server, no paid service) and three short steps. Question practice and the free-topic page keep
// their original wording; the submission workflow is unchanged.
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

const root = path.resolve(import.meta.dirname, "..");
const read = (p) => fs.readFileSync(path.resolve(root, p), "utf8");
const recorder = read("src/features/speaking/TopicPracticeRecorder.tsx");
const button = read("src/features/speaking/SamplePronunciationButton.tsx");
const lib = read("src/lib/sample-pronunciation.ts");

test("read-aloud sentence: new label, large wrapping sentence, sample button and the three steps", () => {
  assert.match(recorder, /const isReadAloud = Boolean\(sentenceId\) && !questionId;/);
  assert.match(recorder, /Câu mẫu luyện nói/);
  assert.match(recorder, /lang="en" className="text-xl sm:text-2xl[^"]*break-words/);
  assert.match(recorder, /<SamplePronunciationButton text=\{referenceText\} \/>/);
  assert.match(recorder, /Hãy nhấn nút nghe để tham khảo cách phát âm\. Sau đó luyện đọc câu mẫu và nhấn Bắt đầu ghi âm để lưu\s+giọng nói của bạn\./);
  for (const step of ["Nghe câu mẫu", "Luyện đọc theo phát âm", "Ghi âm giọng nói của bạn"]) assert.ok(recorder.includes(`"${step}"`), step);
});

test("question practice keeps the original reference box; the free-topic page is untouched", () => {
  assert.match(recorder, /referenceText && showRecorder && !isReadAloud && \(\s*<div[^>]*>\s*<span[^>]*>\s*Nội dung tham chiếu/);
  const free = read("src/app/speaking/page.tsx");
  assert.doesNotMatch(free, /SamplePronunciationButton|Câu mẫu luyện nói/);
});

test("the sentence shown and spoken is the backend text as it is", () => {
  assert.match(recorder, /\{referenceText\}\s*<\/p>/);
  assert.match(lib, /replace\(\/\\s\+\/g, " "\)\.trim\(\)/);
});

test("sample pronunciation uses only the browser's speech synthesis: no server, no AI model, no key", () => {
  assert.match(button, /\)\.speechSynthesis;/);
  assert.match(button, /if \(!synth \|\| typeof synth\.speak !== "function"/);
  assert.match(button, /new SpeechSynthesisUtterance\(sentence\)/);
  for (const s of [button, lib]) {
    assert.doesNotMatch(s, /fetch\(|apiClient|axios|XMLHttpRequest|qwen|ollama|openai|gemini|api[_-]?key|new Audio\(/i);
  }
});

test("loading, playing, error-with-retry and unavailable states exist; touch targets are at least 44px", () => {
  for (const s of ["Đang chuẩn bị âm mẫu...", "Dừng phát âm mẫu", "Thử lại phát âm mẫu", "Nghe phát âm mẫu"]) assert.ok(button.includes(s), s);
  assert.match(button, /SAMPLE_PRONUNCIATION_MESSAGES\.unavailable/);
  assert.equal((button.match(/min-h-\[44px\]/g) ?? []).length, 2);
  assert.match(recorder, /onClick=\{startRecording\}[\s\S]{0,120}min-h-\[44px\]/);
  assert.match(recorder, /onClick=\{stopRecording\} variant="destructive" className="min-h-\[44px\]/);
});

test("the recording and submission workflow is unchanged", () => {
  assert.match(recorder, /useSpeakingPractice\(\{ initialTopic: topic, sentenceId, questionId \}\)/);
  assert.doesNotMatch(recorder, /CaptureChallenge|captureWords|capture\/sessions/);
  assert.match(recorder, /onClick=\{submit\}/);
});
