// Run with: node --test src/lib/sample-pronunciation.test.mts   (Node >= 22.18 strips the types itself)
import assert from "node:assert/strict";
import { test } from "node:test";
// @ts-expect-error TS5097: Node's test runner needs the explicit extension; the app build never imports this file.
import { pickEnglishVoice, speakableText, SAMPLE_PRONUNCIATION_MESSAGES } from "./sample-pronunciation.ts";

const v = (name: string, lang: string, localService: boolean, isDefault = false) => ({ name, lang, localService, default: isDefault });

test("no English voice -> null (the screen says so; nothing else is played)", () => {
  assert.equal(pickEnglishVoice([]), null);
  assert.equal(pickEnglishVoice([v("An", "vi-VN", true), v("Hortense", "fr-FR", true)]), null);
  // "eng" or "ens" are not English language tags
  assert.equal(pickEnglishVoice([v("X", "ens", true)]), null);
});

test("a voice on the device is preferred over a network voice, US/UK over other English", () => {
  const zira = v("Microsoft Zira", "en-US", true);
  const google = v("Google US English", "en-US", false);
  const india = v("Heera", "en-IN", true);
  assert.equal(pickEnglishVoice([google, india, zira]), zira);
  assert.equal(pickEnglishVoice([google, india]), india);
  assert.equal(pickEnglishVoice([google]), google);
  assert.equal(pickEnglishVoice([v("Daniel", "en_GB", true)])?.name, "Daniel");
  assert.equal(pickEnglishVoice([v("Plain", "en", true)])?.name, "Plain");
});

test("among equal voices the system default wins", () => {
  const a = v("A", "en-US", true);
  const b = v("B", "en-US", true, true);
  assert.equal(pickEnglishVoice([a, b]), b);
});

test("the spoken text is exactly the reference sentence (only whitespace collapsed)", () => {
  assert.equal(speakableText("  I'd like a cup of\n coffee,   please. "), "I'd like a cup of coffee, please.");
  assert.equal(speakableText(""), "");
  assert.equal(speakableText(null), "");
  assert.equal(speakableText(undefined), "");
});

test("messages are clear and never claim audio exists when it does not", () => {
  assert.match(SAMPLE_PRONUNCIATION_MESSAGES.unavailable, /chưa có giọng đọc tiếng Anh/);
  assert.match(SAMPLE_PRONUNCIATION_MESSAGES.error, /thử lại/i);
});
