/**
 * Sample pronunciation for a Speaking reference sentence, using ONLY the English text-to-speech voices the browser/OS already has (Web Speech API).
 * No AI model, no server call, no paid service, no API key. When no English voice exists the caller must say so; it never plays a substitute.
 */

export interface VoiceLike {
  lang: string;
  name: string;
  localService: boolean;
  default?: boolean;
}

const ENGLISH = /^en([-_]|$)/i;

/** Best English voice: a voice on the device first (works offline, the sentence stays on the device), US/UK English first, then any English voice. null = none. */
export function pickEnglishVoice<V extends VoiceLike>(voices: readonly V[]): V | null {
  const english = voices.filter((v) => ENGLISH.test(v.lang));
  if (english.length === 0) return null;
  const rank = (v: V) => (v.localService ? 0 : 2) + (/^en[-_](US|GB)$/i.test(v.lang) ? 0 : 1);
  return [...english].sort((a, b) => rank(a) - rank(b) || Number(Boolean(b.default)) - Number(Boolean(a.default)))[0];
}

/** The text that is spoken: exactly the reference sentence, whitespace collapsed; empty -> nothing to play. */
export function speakableText(text: string | null | undefined): string {
  return (text ?? "").replace(/\s+/g, " ").trim();
}

export type SamplePronunciationState = "idle" | "loading" | "playing" | "error" | "unavailable";

export const SAMPLE_PRONUNCIATION_MESSAGES = {
  unavailable:
    "Trình duyệt hoặc thiết bị này chưa có giọng đọc tiếng Anh, nên không thể phát âm mẫu. Bạn vẫn có thể luyện đọc theo câu mẫu và ghi âm bình thường.",
  error: "Không phát được âm mẫu. Vui lòng thử lại.",
} as const;
