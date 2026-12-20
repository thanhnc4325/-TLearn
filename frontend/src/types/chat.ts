export interface Citation {
  pageNumber: number;
  snippet: string;
  sourceTitle?: string;
}

export interface SourceChunk {
  id: string;
  pageNumber: number;
  slideTitle: string;
  chunkText: string;
  similarityScore?: number;
}

export interface ChatMessage {
  id: string;
  sessionId: string;
  role: "user" | "assistant";
  content: string;
  citedPages?: number[];
  sources?: SourceChunk[];
  suggestedQuestions?: string[];
  rating?: "like" | "dislike" | null;
  createdAt: string;
  /** True while the answer is being streamed: `content` is then the model's live DRAFT (real SSE deltas, never
   * a completed answer split up client-side); it is replaced by the saved message when the stream ends. */
  isStreaming?: boolean;
  /** True for a locally-rendered error bubble (e.g. AI provider 503) — never
   * a real AI answer, always visually distinguished by the UI. */
  isError?: boolean;
  /** User messages only. Comes from the backend history (derived there) or is
   * set locally while a request is in flight / after it failed. */
  status?: "pending" | "failed" | "completed";
  /** Local-only: why the last attempt failed (shown next to the retry button). */
  errorText?: string;
}

export interface ChatSession {
  id: string;
  lessonId: string;
  userId: string;
  title: string;
  createdAt: string;
  updatedAt: string;
  messages: ChatMessage[];
}

