/**
 * Round 17: persistent PERSONAL slide annotations (Student only; backend/app/api/v1/lessons.py,
 * backend/app/services/annotation_service.py). Coordinates are normalised to the slide box (0..1).
 * The client generates each annotation id, so a retried save is idempotent (200 with the stored row).
 */
import { apiClient } from "./api-client";

export type AnnotationKind = "pen" | "highlighter" | "text";

export interface SavedAnnotation {
  id: string;
  pageNumber: number;
  kind: AnnotationKind;
  color: string;
  size: number;
  points: { x: number; y: number }[];
  text: string | null;
  createdAt: string | null;
  updatedAt: string | null;
}

export interface CreateAnnotationPayload {
  id: string;
  pageNumber: number;
  kind: AnnotationKind;
  color: string;
  size: number;
  points: { x: number; y: number }[];
  text?: string | null;
}

export const annotationsService = {
  list(lessonId: string): Promise<{ lessonId: string; items: SavedAnnotation[] }> {
    return apiClient(`/lessons/${lessonId}/annotations`);
  },
  create(lessonId: string, payload: CreateAnnotationPayload): Promise<SavedAnnotation> {
    return apiClient(`/lessons/${lessonId}/annotations`, { method: "POST", body: JSON.stringify(payload) });
  },
  update(
    annotationId: string,
    patch: { color?: string; size?: number; points?: { x: number; y: number }[]; text?: string }
  ): Promise<SavedAnnotation> {
    return apiClient(`/annotations/${annotationId}`, { method: "PATCH", body: JSON.stringify(patch) });
  },
  remove(annotationId: string): Promise<void> {
    return apiClient(`/annotations/${annotationId}`, { method: "DELETE" });
  },
  clearPage(lessonId: string, pageNumber: number): Promise<{ removed: number }> {
    return apiClient(`/lessons/${lessonId}/annotations/clear`, {
      method: "POST",
      body: JSON.stringify({ pageNumber }),
    });
  },
};
