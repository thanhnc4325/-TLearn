/**
 * Pure state rules of the AI-scoring model selector (Master 4.2, decisions M-D1 / M-G2 / M-G3).
 * The server decides which options exist (ineligible ones are never sent) and which one is recommended; this module only turns that answer into UI state.
 *   off      the feature is switched off server-side: render nothing, the legacy flow is unchanged
 *   loading  the list is being fetched
 *   error    the list could not be fetched: show the error and a retry button, keep the recording, block submit
 *   empty    the server returned no usable model: say so, offer retry, keep the recording, block submit
 *   choose   there are usable models but none is the recommended deployed one: NOTHING is pre-selected (never a candidate); the user must pick explicitly
 *   ready    the recommended deployed model is available and pre-selected
 */
export interface SelectorOption {
  optionId: string;
  label: string;
  selectable: boolean;
  recommended: boolean;
}

export interface SelectorPayload {
  options: SelectorOption[];
  recommendedAvailable: boolean;
}

export type SelectorStatus = "off" | "loading" | "error" | "empty" | "choose" | "ready";

export function selectorStatus(input: { loading: boolean; error: boolean; payload: SelectorPayload | null | undefined }): SelectorStatus {
  if (input.loading) return "loading";
  if (input.error) return "error";
  if (input.payload === null || input.payload === undefined) return "off";
  const usable = input.payload.options.filter((o) => o.selectable);
  if (usable.length === 0) return "empty";
  return input.payload.recommendedAvailable && usable.some((o) => o.recommended) ? "ready" : "choose";
}

/** Only the server-recommended, selectable option may be pre-selected. Never the first selectable one, never a training/candidate model. */
export function autoSelection(payload: SelectorPayload | null | undefined): string | null {
  const rec = payload?.options.find((o) => o.recommended && o.selectable);
  return rec ? rec.optionId : null;
}

/** Whether the submit button must stay disabled because of the selector (the recorded audio is never discarded). */
export function submitBlocked(status: SelectorStatus, value: string | null): boolean {
  if (status === "loading" || status === "error" || status === "empty") return true;
  if (status === "choose") return value === null;
  return false;
}
