/**
 * Central API Client for TLearn Frontend.
 *
 * NOTE FOR CLAUDE CODE (BACKEND INTEGRATION):
 * Configure `API_BASE_URL` in `.env.local` as `NEXT_PUBLIC_API_BASE_URL=http://localhost:8000/api/v1`.
 * This client provides standard fetch wrappers with Bearer Token injection and SSE stream handling.
 */

export const API_BASE_URL = process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000/api/v1";

// Carries the HTTP status code alongside the message so callers can branch
// on specific statuses (e.g. 403 "not enrolled") without string-matching.
export class ApiError extends Error {
  status: number;
  // Optional machine-readable code (e.g. "feature_disabled", "not_active") when the backend sends a
  // structured detail; undefined for every pre-existing error shape.
  code?: string;
  // FastAPI's own `detail` string when the body has one (its default routing 404 is {"detail":"Not Found"});
  // application errors use `message` instead, so this is undefined for them. Additive: `message` is unchanged.
  detail?: string;
  // The endpoint that was called (path + query, without the API base), so callers can tell WHICH feature failed.
  endpoint?: string;
  // Structured body (e.g. {code:'consent_required', missing, documents}) when the backend sent an object instead of a string.
  data?: Record<string, unknown>;
  constructor(message: string, status: number, code?: string, extra?: { detail?: string; endpoint?: string; data?: Record<string, unknown> }) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.detail = extra?.detail;
    this.endpoint = extra?.endpoint;
    this.data = extra?.data;
  }
}

// `message` is normally a string; the model-selection endpoints send {code, message}.
function readErrorBody(body: { message?: unknown }, fallback: string): { message: string; code?: string } {
  const m = body.message;
  if (m && typeof m === "object") {
    const o = m as { message?: unknown; code?: unknown };
    return {
      message: typeof o.message === "string" && o.message ? o.message : fallback,
      code: typeof o.code === "string" ? o.code : undefined,
    };
  }
  return { message: typeof m === "string" && m ? m : fallback };
}

const TOKEN_KEY = "tlearn_token";

// These endpoints never trigger the session-expired redirect, regardless of
// whether a (possibly stale, unrelated) token happens to be sitting in
// localStorage -- apiClient attaches whatever token exists to EVERY
// request, including these, but a 401 from them is never "your session
// expired": /auth/login's 401 means "wrong email/password" (a user who
// still has an old token from a previous session and mistypes their new
// password must see a plain login error, not get bounced through a
// session-expired redirect), and the other three don't require auth at
// all server-side, so a 401 from them would never be auth-related in the
// first place. Matched by prefix so e.g. "/auth/login" still matches
// regardless of future query params.
const PUBLIC_AUTH_ENDPOINT_PREFIXES = [
  "/auth/login",
  "/auth/register",
  "/auth/forgot-password",
  "/auth/reset-password",
];

// Fired only for a GENUINE mid-session expiry (see the exact conditions in
// apiClient below) — SessionExpiredHandler.tsx is the one listener, mounted
// once at the root layout, that turns this into an actual redirect.
// Deliberately a plain DOM CustomEvent, not a Zustand action/React context
// call, because apiClient is a plain async function with no component tree
// access of its own.
export const SESSION_EXPIRED_EVENT = "tlearn:session-expired";

interface ApiClientConfig {
  /** Set true ONLY for the one call site (auth.service.ts's
   * getCurrentUser(), used by useAuthStore.hydrate()) where a 401 is a
   * ROUTINE "am I logged in?" check that fires on every single page load
   * (Navbar calls hydrate() unconditionally, on every route, including
   * fully public ones) -- NOT a "user was actively using the app and their
   * session just expired" event. hydrate() already handles that 401
   * gracefully on its own (clears the token, sets logged-out state); this
   * flag only stops it from ALSO firing a global redirect that would yank
   * an anonymous visitor on the public landing page to /login just because
   * a stale token happened to be sitting in localStorage. */
  suppressSessionExpiredEvent?: boolean;
}

// The refresh token lives in an httpOnly cookie scoped to /api/v1/auth (backend auth.py). The browser only
// stores and sends it on these calls when they are made with credentials (the frontend and the API are on
// different ports). Round 16 R16-D01: the frontend never used it, so every access-token expiry (60 min)
// forced a new login, and logout never revoked the refresh token on the server.
const COOKIE_AUTH_ENDPOINT_PREFIXES = ["/auth/login", "/auth/register", "/auth/refresh", "/auth/logout"];

// ONE refresh at a time for the whole page: concurrent 401s wait for the same attempt.
let refreshInFlight: Promise<string | null> | null = null;

/** Exchange the refresh cookie for a new access token. Resolves to the new token, or null when the session
 * cannot be renewed (no/expired/revoked cookie, consent required, network error). Never throws. */
export function refreshAccessToken(): Promise<string | null> {
  if (typeof window === "undefined") return Promise.resolve(null);
  if (refreshInFlight) return refreshInFlight;
  refreshInFlight = (async () => {
    try {
      const r = await fetch(`${API_BASE_URL}/auth/refresh`, {
        method: "POST",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: "{}",
      });
      if (!r.ok) return null;
      const body = (await r.json().catch(() => null)) as { token?: string } | null;
      if (!body?.token) return null;
      localStorage.setItem(TOKEN_KEY, body.token);
      return body.token;
    } catch {
      return null;
    } finally {
      // released on the next tick so callers that raced this attempt still share its result
      setTimeout(() => { refreshInFlight = null; }, 0);
    }
  })();
  return refreshInFlight;
}

export async function apiClient<T>(
  endpoint: string,
  options: RequestInit = {},
  config: ApiClientConfig = {},
  _retried = false
): Promise<T> {
  const token = typeof window !== "undefined" ? localStorage.getItem(TOKEN_KEY) : null;

  // When the body is FormData (e.g. Speaking's multipart audio upload), the
  // browser must set its own `Content-Type: multipart/form-data; boundary=...`
  // header -- setting "application/json" here would break the upload. Every
  // existing JSON caller is unaffected since none of them pass FormData.
  const isFormData = typeof FormData !== "undefined" && options.body instanceof FormData;

  const headers: Record<string, string> = {
    ...(isFormData ? {} : { "Content-Type": "application/json" }),
    ...(token ? { Authorization: `Bearer ${token}` } : {}),
    ...(options.headers as Record<string, string>),
  };

  const usesAuthCookie = COOKIE_AUTH_ENDPOINT_PREFIXES.some((p) => endpoint.startsWith(p));
  const response = await fetch(`${API_BASE_URL}${endpoint}`, {
    ...options,
    headers,
    ...(usesAuthCookie ? { credentials: "include" as RequestCredentials } : {}),
  });

  // An expired access token is renewed ONCE from the refresh cookie and the request is replayed once.
  // Public auth endpoints never trigger this (a 401 on /auth/login means a wrong password).
  if (
    response.status === 401 &&
    token &&
    !_retried &&
    !PUBLIC_AUTH_ENDPOINT_PREFIXES.some((p) => endpoint.startsWith(p)) &&
    !endpoint.startsWith("/auth/refresh") &&
    !endpoint.startsWith("/auth/logout")
  ) {
    // Another request already renewed the token while this one was in flight: replay with it. Starting a
    // second refresh here would present the already-rotated cookie, get 401 and wrongly end the session.
    const current = localStorage.getItem(TOKEN_KEY);
    if (current && current !== token) return apiClient<T>(endpoint, options, config, true);
    const renewed = await refreshAccessToken();
    if (renewed) return apiClient<T>(endpoint, options, config, true);
  }

  if (!response.ok) {
    await throwForResponse(response, endpoint, token, config);
  }

  // 204 No Content (e.g. DELETE /annotations/{id}) has no body to parse.
  if (response.status === 204) return undefined as T;
  return response.json();
}

/** Shared failure handling of apiClient / openAuthorizedStream: session expiry, consent redirect, ApiError. */
async function throwForResponse(
  response: Response,
  endpoint: string,
  token: string | null,
  config: ApiClientConfig
): Promise<never> {
  {
    const errorBody = await response.json().catch(() => ({}));

    // A genuine session-expiry signal, narrowly scoped:
    // - exactly 401 (never 403 -- 403 means "logged in but not allowed",
    //   not "not logged in at all"; conflating them would redirect a
    //   correctly-authenticated Student away from the app just for
    //   hitting a Teacher-only endpoint).
    // - a token WAS actually sent on this request -- a 401 with no token
    //   at all just means "this endpoint requires auth and you're
    //   anonymous", not "your session expired" (there was no session to
    //   expire).
    // - not a public auth endpoint (see PUBLIC_AUTH_ENDPOINT_PREFIXES doc
    //   above -- e.g. a stale unrelated token sitting in localStorage must
    //   never turn a plain "wrong password" 401 on /auth/login into a
    //   session-expired redirect).
    // - not suppressed (see ApiClientConfig doc above).
    const isPublicAuthEndpoint = PUBLIC_AUTH_ENDPOINT_PREFIXES.some((p) => endpoint.startsWith(p));
    if (
      response.status === 401 &&
      token &&
      !isPublicAuthEndpoint &&
      !config.suppressSessionExpiredEvent
    ) {
      localStorage.removeItem(TOKEN_KEY);
      if (typeof window !== "undefined") {
        window.dispatchEvent(new Event(SESSION_EXPIRED_EVENT));
      }
    }

    const parsed = readErrorBody(errorBody, `API Error: ${response.status} ${response.statusText}`);
    const rawDetail = (errorBody as { detail?: unknown }).detail;
    const rawMessage = (errorBody as { message?: unknown }).message;
    const data = rawMessage && typeof rawMessage === "object" ? (rawMessage as Record<string, unknown>) : undefined;
    // Plan A: the backend refuses a student without both consents on every protected endpoint -> back to login (consent is asked there).
    if (response.status === 403 && parsed.code === "consent_required" && !endpoint.startsWith("/auth/") && typeof window !== "undefined") {
      localStorage.removeItem(TOKEN_KEY);
      window.location.assign("/login?consent=1");
    }
    throw new ApiError(parsed.message, response.status, parsed.code, {
      detail: typeof rawDetail === "string" ? rawDetail : undefined,
      endpoint,
      data,
    });
  }
}

/**
 * Round 17: POST a JSON body to a Server-Sent-Events endpoint and return the OPEN response (status 2xx) so the
 * caller can read `response.body` as it arrives. Same Bearer token, single refresh-and-replay on 401 and the same
 * ApiError mapping as apiClient for a request refused before the stream starts. `signal` aborts the request
 * (the server sees the disconnect and stops generation).
 */
export async function openAuthorizedStream(
  endpoint: string,
  body: unknown,
  signal?: AbortSignal,
  _retried = false
): Promise<Response> {
  const token = typeof window !== "undefined" ? localStorage.getItem(TOKEN_KEY) : null;
  const response = await fetch(`${API_BASE_URL}${endpoint}`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Accept: "text/event-stream",
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    body: JSON.stringify(body),
    signal,
    cache: "no-store",
  });
  if (response.status === 401 && token && !_retried) {
    const current = localStorage.getItem(TOKEN_KEY);
    if (current && current !== token) return openAuthorizedStream(endpoint, body, signal, true);
    const renewed = await refreshAccessToken();
    if (renewed) return openAuthorizedStream(endpoint, body, signal, true);
  }
  if (!response.ok) {
    await throwForResponse(response, endpoint, token, {});
  }
  return response;
}

// For binary endpoints (e.g. slide page images) — an <img> tag can't send a
// Bearer header itself, so the caller fetches the bytes here (same auth as
// apiClient) and turns them into an object URL to use as the <img src>.
export async function fetchAuthorizedBlob(endpoint: string, _retried = false): Promise<Blob> {
  const token = typeof window !== "undefined" ? localStorage.getItem("tlearn_token") : null;

  const response = await fetch(`${API_BASE_URL}${endpoint}`, {
    headers: token ? { Authorization: `Bearer ${token}` } : {},
  });

  if (response.status === 401 && token && !_retried) {
    const current = localStorage.getItem("tlearn_token");
    if (current && current !== token) return fetchAuthorizedBlob(endpoint, true);
    const renewed = await refreshAccessToken();
    if (renewed) return fetchAuthorizedBlob(endpoint, true);
  }

  if (!response.ok) {
    const errorBody = await response.json().catch(() => ({}));
    throw new ApiError(
      errorBody.message || `API Error: ${response.status} ${response.statusText}`,
      response.status
    );
  }

  return response.blob();
}

