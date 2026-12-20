// Run with: node --test src/lib/sse.test.mts   (Node >= 22.18 strips the types itself)
import { test } from "node:test";
import assert from "node:assert/strict";
// @ts-expect-error TS5097: Node's test runner needs the explicit extension; the app build never imports this file.
import { parseSseBlock, SseFrameReader } from "./sse.ts";

const STREAM =
  'event: meta\ndata: {"questionId":"q","sessionId":"s","replayed":false}\n\n' +
  'event: delta\ndata: {"field":"answer","text":"Xin chào "}\n\n' +
  'event: delta\ndata: {"field":"answer","text":"thế giới 😀"}\n\n' +
  'event: final\ndata: {"id":"a","content":"Xin chào thế giới 😀"}\n\n';

test("whole stream in one chunk yields every event in order", () => {
  const ev = new SseFrameReader().push(STREAM);
  assert.deepEqual(ev.map((e) => e[0]), ["meta", "delta", "delta", "final"]);
});

test("any chunking (down to 1 character) yields exactly the same events", () => {
  const whole = new SseFrameReader().push(STREAM);
  for (const size of [1, 2, 3, 7, 13]) {
    const r = new SseFrameReader();
    const got = [];
    for (let i = 0; i < STREAM.length; i += size) got.push(...r.push(STREAM.slice(i, i + size)));
    assert.deepEqual(got, whole, `chunk size ${size}`);
  }
});

test("an incomplete trailing frame is held back, not parsed half", () => {
  const r = new SseFrameReader();
  assert.deepEqual(r.push('event: delta\ndata: {"field":"answer","te'), []);
  assert.deepEqual(r.push('xt":"x"}\n\n'), [["delta", { field: "answer", text: "x" }]]);
});

test("CRLF line endings, comments and invalid JSON", () => {
  assert.deepEqual(new SseFrameReader().push('event: final\r\ndata: {"a":1}\r\n\r\n'), [["final", { a: 1 }]]);
  assert.equal(parseSseBlock(": keep-alive"), null);
  assert.equal(parseSseBlock("event: delta\ndata: {not json"), null);
  assert.deepEqual(parseSseBlock('data: {"a":2}'), ["message", { a: 2 }]);
});
