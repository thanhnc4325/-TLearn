"use client";

import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";
import { AlertCircle, Loader2, RotateCcw, Square, Volume2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  pickEnglishVoice,
  speakableText,
  SAMPLE_PRONUNCIATION_MESSAGES,
  type SamplePronunciationState,
} from "@/lib/sample-pronunciation";

const VOICE_WAIT_MS = 3000;      // some browsers list their voices only after a "voiceschanged" event
const START_WAIT_MS = 8000;      // speak() that never starts (busy or broken engine) becomes an error the user can retry

function getSynth(): SpeechSynthesis | null {
  if (typeof window === "undefined") return null;
  const synth = (window as { speechSynthesis?: SpeechSynthesis | null }).speechSynthesis;
  // the property can exist with no engine behind it (undefined/null): that is "no speech synthesis", not a crash later
  if (!synth || typeof synth.speak !== "function" || typeof window.SpeechSynthesisUtterance !== "function") return null;
  return synth;
}

const noSubscription = () => () => {};

function waitForVoices(synth: SpeechSynthesis): Promise<SpeechSynthesisVoice[]> {
  const now = synth.getVoices();
  if (now.length > 0) return Promise.resolve(now);
  return new Promise((resolve) => {
    const done = () => {
      synth.removeEventListener("voiceschanged", done);
      clearTimeout(timer);
      resolve(synth.getVoices());
    };
    const timer = setTimeout(done, VOICE_WAIT_MS);
    synth.addEventListener("voiceschanged", done);
  });
}

/** "Nghe phát âm mẫu": reads the reference sentence with the device's English voice. Can be replayed any number of times. */
export function SamplePronunciationButton({ text }: { text: string }) {
  // server render and first client render agree ("supported"); the real answer comes from the browser right after hydration
  const supported = useSyncExternalStore(noSubscription, () => getSynth() !== null, () => true);
  const [state, setState] = useState<SamplePronunciationState>("idle");
  const startTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const active = useRef<SpeechSynthesisUtterance | null>(null);

  const clearStartTimer = () => {
    if (startTimer.current) clearTimeout(startTimer.current);
    startTimer.current = null;
  };

  useEffect(
    () => () => {
      clearStartTimer();
      if (active.current) getSynth()?.cancel();      // leaving the page stops the sample
    },
    [],
  );

  const play = useCallback(async () => {
    const synth = getSynth();
    const sentence = speakableText(text);
    if (!synth || !sentence) {
      setState("unavailable");
      return;
    }
    setState("loading");
    synth.cancel();                                   // a replay starts from the beginning
    const voice = pickEnglishVoice(await waitForVoices(synth));
    if (!voice) {
      setState("unavailable");
      return;
    }
    const utterance = new SpeechSynthesisUtterance(sentence);
    utterance.voice = voice;
    utterance.lang = voice.lang;
    utterance.rate = 0.9;                             // a little slower than conversation speed, for practice
    utterance.onstart = () => {
      clearStartTimer();
      setState("playing");
    };
    utterance.onend = () => {
      if (active.current !== utterance) return;
      active.current = null;
      clearStartTimer();
      setState("idle");
    };
    utterance.onerror = (event) => {
      if (active.current !== utterance) return;
      active.current = null;
      clearStartTimer();
      // "interrupted"/"canceled" = the user pressed stop or replay: not an error
      setState(event.error === "interrupted" || event.error === "canceled" ? "idle" : "error");
    };
    active.current = utterance;
    clearStartTimer();
    startTimer.current = setTimeout(() => {
      if (active.current !== utterance) return;
      active.current = null;
      synth.cancel();
      setState("error");
    }, START_WAIT_MS);
    synth.speak(utterance);
  }, [text]);

  const stop = useCallback(() => {
    clearStartTimer();
    active.current = null;
    getSynth()?.cancel();
    setState("idle");
  }, []);

  if (!supported || state === "unavailable") {
    return (
      <p role="status" className="flex items-start gap-2 rounded-lg border border-amber-200 bg-amber-50 p-3 text-sm text-amber-800">
        <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
        <span>{SAMPLE_PRONUNCIATION_MESSAGES.unavailable}</span>
      </p>
    );
  }

  return (
    <div className="space-y-2">
      {state === "playing" ? (
        <Button type="button" variant="outline" onClick={stop} className="min-h-[44px] w-full gap-2 border-indigo-300 bg-white text-indigo-700 sm:w-auto">
          <Square className="h-4 w-4 fill-current" aria-hidden="true" />
          <span>Dừng phát âm mẫu</span>
        </Button>
      ) : (
        <Button
          type="button"
          variant="outline"
          onClick={play}
          disabled={state === "loading"}
          aria-busy={state === "loading"}
          className="min-h-[44px] w-full gap-2 border-indigo-300 bg-white text-indigo-700 hover:bg-indigo-100 sm:w-auto"
        >
          {state === "loading" ? (
            <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
          ) : state === "error" ? (
            <RotateCcw className="h-4 w-4" aria-hidden="true" />
          ) : (
            <Volume2 className="h-4 w-4" aria-hidden="true" />
          )}
          <span>{state === "loading" ? "Đang chuẩn bị âm mẫu..." : state === "error" ? "Thử lại phát âm mẫu" : "Nghe phát âm mẫu"}</span>
        </Button>
      )}
      <div aria-live="polite" className="text-sm">
        {state === "playing" && <span className="text-indigo-700">Đang phát âm mẫu...</span>}
        {state === "error" && (
          <span className="flex items-start gap-1.5 text-rose-700">
            <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
            {SAMPLE_PRONUNCIATION_MESSAGES.error}
          </span>
        )}
      </div>
    </div>
  );
}
