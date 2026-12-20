// Types for the real Speaking API (backend: api/v1/speaking.py,
// schemas/speaking.py) — deliberately separate from types/assignment.ts,
// whose Submission/GradingResult shapes do not match this API (2-state
// status vs 3-state here, free-text rubric category vs the fixed 4
// categories here). Field names mirror the backend's CamelModel output
// exactly (snake_case in Python -> camelCase over the wire).

export type SpeakingSubmissionStatus = "processing" | "completed" | "failed";

export type SpeakingRubricCategory = "content" | "grammar" | "vocabulary" | "fluency";

export interface SpeakingRubricItem {
  category: SpeakingRubricCategory;
  score: number;
  maxScore: number;
  feedback: string;
}

// Deliberately no pronunciation/accent/intonation/phoneme field anywhere in
// this file — the backend evaluates transcript text only and never
// produces this data (see speaking_evaluation_service.py's own docstring).
// Scoring version `exact_match_v2` (Exact Word Matching 50 + AI rubric 50). Present ONLY on evaluations produced by that version; every earlier evaluation has
// `scoring` null/undefined and keeps its stored 100-point rubric score (never recomputed, never shown with the new split).
export interface ScoringToken {
  text: string;
  matched: boolean;
}

export interface WordMatchScore {
  applicable: boolean;
  reason: string | null;
  referenceText: string;
  referenceWordCount: number;
  transcriptWordCount: number;
  matchedWords: number;
  score: number;
  maxScore: number;
  referenceTokens: ScoringToken[];
  transcriptTokens: ScoringToken[];
  note: string;
}

export interface RubricContribution {
  category: SpeakingRubricCategory;
  rawScore: number;
  rawMax: number;
  contribution: number;
  contributionMax: number;
}

export interface ScoringBreakdown {
  version: string;
  basis: string;
  finalScore: number;
  maxScore: number;
  wordMatch: WordMatchScore;
  rubric: { score: number; maxScore: number; items: RubricContribution[] };
}

export interface SpeakingEvaluation {
  overallScore: number;
  maxScore: number;
  rubricBreakdown: SpeakingRubricItem[];
  overallFeedback: string;
  grammarNotes: string[];
  vocabularyNotes: string[];
  fluencyNotes: string[];
  correctedVersion: string;
  strengths: string[];
  suggestions: string[];
  scoring?: ScoringBreakdown | null;
  /** exact_match_v2 when `scoring` is present, otherwise legacy (also for every result stored before v2). */
  scoringVersion?: string;
}

export interface TranscriptWord {
  word: string;
  start: number;
  end: number;
  confidence: number;
}

export interface Transcript {
  text: string;
  words: TranscriptWord[] | null;
  durationSeconds: number;
  language: string;
}

// Transcript-vs-reference TEXT comparison only — never a pronunciation
// accuracy measure. Mirrors backend schemas/speaking.py's TextComparisonOut
// and its fixed TEXT_COMPARISON_NOTE constant exactly.
export interface TextComparison {
  transcript: string;
  referenceText: string;
  textSimilarity: number;
  wordsMissing: string[];
  wordsDifferent: string[];
  note: string;
}

export interface SpeakingSubmission {
  id: string;
  userId: string;
  lessonId: string | null;
  topic: string;
  topicId: string | null;
  referenceSentenceId: string | null;
  referenceQuestionId: string | null;
  status: SpeakingSubmissionStatus;
  submittedAt: string;
  transcript: Transcript | null;
  evaluation: SpeakingEvaluation | null;
  textComparison: TextComparison | null;
  processingError: string | null;
}

export interface SpeakingSubmissionStatusOnly {
  submissionId: string;
  status: SpeakingSubmissionStatus;
}

export interface SpeakingSubmissionHistoryItem {
  id: string;
  topic: string;
  topicId: string | null;
  referenceSentenceId: string | null;
  referenceQuestionId: string | null;
  status: SpeakingSubmissionStatus;
  submittedAt: string;
  overallScore: number | null;
  /** exact_match_v2 | legacy | null (no evaluation yet): never compare scores of different versions silently. */
  scoringVersion?: string | null;
  /** Teacher / Admin review stage; null for a submission made before reviews existed. */
  reviewStatus?: import("./speaking-review").ReviewStatus | null;
}

export interface PageInfo {
  page: number;
  pageSize: number;
  totalItems: number;
  totalPages: number;
}

export interface SpeakingSubmissionHistoryPage {
  items: SpeakingSubmissionHistoryItem[];
  pageInfo: PageInfo;
}

// --- Pronunciation scoring (LOCAL-PRONUNCIATION-PROTOTYPE) -----------------
// EXPERIMENTAL, feature-flagged — every numeric field here is UNVALIDATED
// against human judgment (see SPEAKING_STAGE1_FEASIBILITY_REPORT.md and
// SPEAKING_PRONUNCIATION_DEMO_REPORT.md). Always branch on `status`; never
// assume `alignment`/`phoneme`/`prosody` are populated.

export type PronunciationStatus =
  | "ok"
  | "insufficient_data"
  | "dependencies_unavailable"
  | "error"
  | "disabled"
  | "not_available";

export interface PronunciationWord {
  word: string;
  startFrame: number;
  endFrame: number;
  alignScore: number;
}

export interface PronunciationAlignment {
  words: PronunciationWord[];
  meanAlignScore: number;
  emissionFrames: number;
}

export interface PronunciationPhoneme {
  decodedPhonemes: string;
  rawLogitFrames: number;
}

export interface PronunciationProsody {
  meanPitchHz: number | null;
  voicedFrameRatio: number;
  rmsEnergy: number;
}

export interface PronunciationResult {
  status: PronunciationStatus;
  referenceText: string | null;
  reason: string | null;
  note: string | null;
  alignment: PronunciationAlignment | null;
  phoneme: PronunciationPhoneme | null;
  prosody: PronunciationProsody | null;
}

// --- Speaking content catalog (SpeakUp import) -----------------------------

export interface SpeakingCategory {
  id: string;
  code: string;
  name: string;
  description: string | null;
  topicCount: number;
}

export interface SpeakingTopicSummary {
  id: string;
  categoryId: string;
  externalCode: string;
  title: string;
  vocabularyCount: number;
  sentenceCount: number;
  questionCount: number;
}

export interface SpeakingTopicDetail {
  id: string;
  categoryId: string;
  categoryCode: string;
  externalCode: string;
  title: string;
  vocabularyCount: number;
  sentenceCount: number;
  questionCount: number;
}

export interface SpeakingVocabularyItem {
  id: string;
  englishWord: string;
  vietnameseMeaning: string | null;
  ipa: string | null;
  exampleSentence: string | null;
  exampleTranslation: string | null;
  imageLink: string | null;
  difficultyTier: string | null;
  cefrLevel: string | null;
}

export interface SpeakingReferenceSentence {
  id: string;
  sentenceText: string;
  ipa: string | null;
  vietnameseTranslation: string | null;
  sourcePage: string | null;
  difficultyTier: string | null;
  cefrLevel: string | null;
  imageLink: string | null;
}

export interface SpeakingQuestion {
  id: string;
  questionText: string;
  sourceType: string | null;
  sourcePage: string | null;
  difficultyTier: string | null;
  cefrLevel: string | null;
}

export interface SpeakingVocabularyPage {
  items: SpeakingVocabularyItem[];
  pageInfo: PageInfo;
}

export interface SpeakingReferenceSentencePage {
  items: SpeakingReferenceSentence[];
  pageInfo: PageInfo;
}

export interface SpeakingQuestionPage {
  items: SpeakingQuestion[];
  pageInfo: PageInfo;
}
