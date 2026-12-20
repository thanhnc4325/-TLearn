export interface SkillScore {
  skill: "Listening" | "Speaking" | "Reading" | "Writing";
  score: number; // 0 - 100
  benchmark: number;
}

export interface WeeklyStudyHours {
  day: string;
  hours: number;
}

export interface MistakeFrequency {
  id: string;
  category: "grammar" | "vocabulary";
  topic: string;
  errorCount: number;
  lastEncountered: string;
  example: string;
  suggestion: string;
}

export interface LearningRecommendation {
  id: string;
  title: string;
  type: "lesson" | "practice" | "review";
  reason: string;
  linkUrl: string;
  priority: "high" | "medium" | "low";
}

/** Teacher/Admin class-level view — matches backend CourseAnalyticsOut. */
export interface CourseAnalytics {
  courseId: string;
  totalStudents: number;
  averageProgressPercent: number;
  completedLessonsTotal: number;
  overallScore: number;
  totalQuestionsAskedToAi: number;
  skillBreakdown: SkillScore[];
  grammarWeaknesses: MistakeFrequency[];
  vocabularyWeaknesses: MistakeFrequency[];
}

export interface StudentAnalytics {
  userId: string;
  overallScore: number;
  totalStudyHours: number;
  completedLessonsCount: number;
  totalQuestionsAskedToAi: number;
  skillBreakdown: SkillScore[];
  weeklyHours: WeeklyStudyHours[];
  grammarWeaknesses: MistakeFrequency[];
  vocabularyWeaknesses: MistakeFrequency[];
  recommendations: LearningRecommendation[];
}

