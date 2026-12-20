/**
 * Round 17: incremental Server-Sent-Events frame reader (used by chatService.streamMessage).
 * Feed it decoded text as it arrives; it returns every COMPLETE event ([event, parsed JSON data]) and keeps an
 * incomplete tail for the next chunk, so a frame split across network chunks is never lost or parsed half.
 */
export type SseEvent = [event: string, data: unknown];

/** Parses one SSE block ("event: x\ndata: {...}") into [event, data]; null for comments/keep-alives/invalid JSON. */
export function parseSseBlock(block: string): SseEvent | null {
  let event = "message";
  const data: string[] = [];
  for (const raw of block.split("\n")) {
    const line = raw.endsWith("\r") ? raw.slice(0, -1) : raw;
    if (line.startsWith("event:")) event = line.slice(6).trim();
    else if (line.startsWith("data:")) data.push(line.slice(5).replace(/^ /, ""));
  }
  if (data.length === 0) return null;
  try {
    return [event, JSON.parse(data.join("\n"))];
  } catch {
    return null;
  }
}

export class SseFrameReader {
  private buffer = "";

  push(text: string): SseEvent[] {
    this.buffer += text;
    const out: SseEvent[] = [];
    let m: RegExpExecArray | null;
    while ((m = /\r?\n\r?\n/.exec(this.buffer))) {
      const block = this.buffer.slice(0, m.index);
      this.buffer = this.buffer.slice(m.index + m[0].length);
      const parsed = parseSseBlock(block);
      if (parsed) out.push(parsed);
    }
    return out;
  }
}
