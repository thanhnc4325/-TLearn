export interface SlidePage {
  id: string;
  slideDeckId: string;
  pageNumber: number;
  title: string;
  extractedText: string;
  imagePlaceholder?: string;
  bulletPoints?: string[];
  keyVocabulary?: { word: string; phonetics: string; definition: string; example: string }[];
  dialogueExample?: { speaker: string; text: string; translation: string }[];
  grammarFocus?: { rule: string; explanation: string; examples: string[] };
}

export interface TeacherNote {
  id: string;
  slidePageId: string;
  pageNumber: number;
  content: string;
  updatedAt: string;
}

export interface StudentNote {
  id: string;
  slidePageId: string;
  pageNumber: number;
  content: string;
  updatedAt: string;
}

export interface LessonSection {
  id: string;
  title: string;
  startPage: number;
  endPage: number;
  isCompleted?: boolean;
}

/** Lightweight shape for course lesson lists — matches backend LessonSummaryOut. */
export interface LessonSummary {
  id: string;
  courseId: string;
  title: string;
  orderIndex: number;
  description: string;
  durationMinutes: number;
  totalSlides: number;
  status: "not_started" | "in_progress" | "completed";
}

export interface Lesson {
  id: string;
  courseId: string;
  title: string;
  orderIndex: number;
  description: string;
  durationMinutes: number;
  totalSlides: number;
  status: "not_started" | "in_progress" | "completed";
  sections: LessonSection[];
  slides: SlidePage[];
  teacherNotes: Record<number, TeacherNote>;
  studentNotes: Record<number, StudentNote>;
}

