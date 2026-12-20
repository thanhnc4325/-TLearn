// Types for the AI Speaking Partner conversation API (backend:
// api/v1/speaking_sessions.py, schemas/speaking_session.py) — deliberately
// a NEW, separate file from types/speaking.ts (the existing single-shot
// submission flow, untouched by this feature). Field names mirror the
// backend's CamelModel output exactly.

import type { CourseLevel } from "./course";
import type { PageInfo } from "./speaking";

export type SpeakingSessionStatus = "active" | "ended";

// Matches models/enums.py's SpeakingSubmissionStatus, reused here for one
// turn's own processing lifecycle (see models/speaking.py::
// SpeakingSessionTurn's docstring).
export type SpeakingTurnStatus = "processing" | "completed" | "failed";

export type SpeakingTurnRole = "user" | "assistant";

export interface ScenarioStage {
  name: string;
  goal: string;
  samplePrompts: string[];
}

export interface Scenario {
  aiRole: string;
  learnerRole: string;
  scenarioDescription: string;
  learningObjectives: string[];
  stages: ScenarioStage[];
  openingUtterance: string;
  helpStrategy: string;
  completionCriteria: string;
}

export interface SpeakingSessionTurn {
  id: string;
  turnIndex: number;
  role: SpeakingTurnRole;
  status: SpeakingTurnStatus;
  content: string | null;
  processingError: string | null;
  createdAt: string;
  hasAudio: boolean;
}

export interface SessionRubricItem {
  category: string;
  score: number;
  maxScore: number;
  feedback: string;
}

export interface SpeakingSessionEvaluation {
  overallScore: number;
  maxScore: number;
  rubricBreakdown: SessionRubricItem[];
  objectivesMet: string[];
  objectivesNotMet: string[];
  suggestions: string[];
  naturalPhrasingExamples: string[];
  overallSummary: string;
}

export interface SpeakingSession {
  id: string;
  topic: string;
  level: CourseLevel;
  scenario: Scenario;
  currentStageIndex: number;
  status: SpeakingSessionStatus;
  endReason: string | null;
  startedAt: string;
  endedAt: string | null;
  turns: SpeakingSessionTurn[];
  // Phase 5 — both null means "not evaluated yet" (active, or ended with
  // zero completed learner turns); evaluationError alone set means
  // "evaluation attempted and failed" (see backend
  // conversation_service.py::_run_evaluation_and_update()).
  evaluation: SpeakingSessionEvaluation | null;
  evaluationError: string | null;
}

export interface CreateSpeakingTurnResponse {
  turnId: string;
  status: SpeakingTurnStatus;
}

/** Lean, list-view shape for "my past AI Partner conversations" (backend:
 * SpeakingSessionHistoryItemOut) — no nested scenario/turns; open
 * GET /speaking/sessions/{id} (SpeakingSession above) for full detail. */
export interface SpeakingSessionHistoryItem {
  id: string;
  topic: string;
  level: CourseLevel;
  status: SpeakingSessionStatus;
  startedAt: string;
  endedAt: string | null;
  turnCount: number;
  overallScore: number | null;
  maxScore: number | null;
}

export interface SpeakingSessionHistoryPage {
  items: SpeakingSessionHistoryItem[];
  pageInfo: PageInfo;
}
