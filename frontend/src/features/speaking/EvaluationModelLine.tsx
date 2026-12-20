"use client";

import { useEffect, useState } from "react";
import { speakingAiService } from "@/services/speaking-ai.service";
import type { EvaluationModel } from "@/types/speaking-ai";

/**
 * "Mô hình đã chấm": the model, version and digest that REALLY scored this submission, read from the persisted run on the server (Master 4.2, M-G4).
 * Nothing is inferred from today's serving model. Renders nothing while loading, for legacy-scored submissions (no persisted run) and when the feature is off.
 */
export function EvaluationModelLine({ submissionId, tone = "light" }: { submissionId: string; tone?: "light" | "dark" }) {
  const [model, setModel] = useState<EvaluationModel | null>(null);
  useEffect(() => {
    let alive = true;
    speakingAiService
      .evaluationModel(submissionId)
      .then((m) => alive && setModel(m))
      .catch(() => alive && setModel(null));
    return () => {
      alive = false;
    };
  }, [submissionId]);
  if (!model) return null;
  return (
    <p data-testid="evaluation-model" className={tone === "dark" ? "text-xs text-indigo-200" : "text-xs text-slate-600"}>
      <span className="font-semibold">Mô hình đã chấm: </span>
      {model.label}
      {model.digestShort ? <span className="ml-1 font-mono opacity-70">· digest {model.digestShort}</span> : null}
    </p>
  );
}
