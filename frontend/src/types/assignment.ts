export type AssignmentType = "writing" | "speaking" | "quiz";

export interface QuizOption {
  id: string;
  text: string;
  isCorrect?: boolean;
}

export interface QuizQuestion {
  id: string;
  question: string;
  options: QuizOption[];
  explanation: string;
  correctOptionId: string;
}

export interface Assignment {
  id: string;
  lessonId: string;
  courseId: string;
  type: AssignmentType;
  title: string;
  instructions: string;
  maxScore: number;
  wordCountMin?: number;
  timeLimitMinutes?: number;
  quizQuestions?: QuizQuestion[];
  dueNotice?: string;
}

/** Payload for Teacher/Admin's POST /assignments — matches backend
 * AssignmentCreate. `quizQuestions` is only read/sent for type "quiz". */
export interface CreateAssignmentPayload {
  lessonId: string;
  type: AssignmentType;
  title: string;
  instructions: string;
  maxScore: number;
  wordCountMin?: number;
  timeLimitMinutes?: number;
  quizQuestions?: QuizQuestion[];
  dueNotice?: string;
}

export interface RubricItem {
  category: string;
  score: number;
  maxScore: number;
  feedback: string;
}

export interface ErrorAnnotation {
  originalText: string;
  correctedText: string;
  errorType: "grammar" | "vocabulary" | "spelling" | "punctuation" | "pronunciation";
  explanation: string;
  offset?: number;
}

export interface GradingResult {
  id: string;
  submissionId: string;
  assignmentId: string;
  overallScore: number;
  maxScore: number;
  summaryFeedback: string;
  rubricBreakdown: RubricItem[];
  errorAnnotations: ErrorAnnotation[];
  strengths: string[];
  areasForImprovement: string[];
  teacherOverrideScore?: number;
  teacherComment?: string;
  gradedAt: string;
}

export interface Submission {
  id: string;
  assignmentId: string;
  userId: string;
  type: AssignmentType;
  contentText?: string;
  audioBlobUrl?: string;
  quizAnswers?: Record<string, string>;
  submittedAt: string;
  status: "pending" | "graded";
  result?: GradingResult;
}

/** Lean, list-view shape for Teacher/Admin's "submissions for this
 * assignment" view — matches backend TeacherSubmissionListItemOut. */
export interface TeacherSubmissionListItem {
  id: string;
  userId: string;
  studentName: string;
  studentEmail: string | null; // null = archived login identity
  type: AssignmentType;
  status: string;
  submittedAt: string;
  overallScore?: number;
  maxScore?: number;
  teacherOverrideScore?: number;
}

