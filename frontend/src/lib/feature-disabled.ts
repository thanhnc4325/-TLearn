/**
 * "Is this Training-Data endpoint absent because the server feature is switched OFF?"
 *
 * With `TRAINING_DATA_API_ENABLED=false` the backend does not register the routes at all, so FastAPI answers its
 * default routing 404: `{"detail":"Not Found"}` (key `detail`). Every error the application raises itself uses
 * `{"message": ..., "code": ...}` instead (Vietnamese text for a missing sample, task, lesson ...), so a real
 * "resource not found" can never be mistaken for it.
 *
 * Deliberately NARROW — it is true only when ALL of these hold:
 *   1. HTTP 404;
 *   2. the response body was FastAPI's `detail: "Not Found"` (apiClient exposes it as `error.detail`);
 *   3. the request went to a Training-Data endpoint (the feature context), not to any other API.
 * Any other 404 (missing resource, wrong URL elsewhere), 401/403, 5xx or an unparsable body is NOT "feature disabled"
 * and must keep showing its real error.
 */

export type ApiErrorLike = { status?: number; detail?: string; endpoint?: string } | null | undefined;

const TRAINING_PREFIXES = ["/admin/training-data", "/teacher/training-data", "/speaking/training-consents"];

/** Endpoints that belong to the Training-Data feature (admin, teacher, and the student consent routes). */
export function isTrainingDataEndpoint(endpoint: string | undefined): boolean {
  if (!endpoint) return false;
  const path = endpoint.split("?")[0];
  if (TRAINING_PREFIXES.some((p) => path === p || path.startsWith(p + "/"))) return true;
  return /^\/speaking\/submissions\/[^/]+\/training-consent(\/|$)/.test(path);
}

export function isTrainingFeatureDisabled(error: unknown): boolean {
  const e = error as ApiErrorLike;
  return !!e && e.status === 404 && e.detail === "Not Found" && isTrainingDataEndpoint(e.endpoint);
}
