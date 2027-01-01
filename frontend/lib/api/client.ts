const PREVIEW = process.env.NEXT_PUBLIC_NORTH_PREVIEW === "true";
const PRIMARY_API_URL = PREVIEW ? "/api/v1" : process.env.NEXT_PUBLIC_API_URL?.trim() || "";

function getCandidateApiUrls(): string[] {
  if (typeof window === "undefined") {
    return [PRIMARY_API_URL || "http://127.0.0.1:8000/api/v1"];
  }

  const originApi = `${window.location.origin}/api/v1`;
  const isLocalHost =
    window.location.hostname === "localhost" ||
    window.location.hostname === "127.0.0.1";

  const urls: string[] = [];
  if (PRIMARY_API_URL) {
    // Never attempt localhost URLs from a non-localhost production browser origin
    const isPrimaryLocal =
      PRIMARY_API_URL.includes("localhost") || PRIMARY_API_URL.includes("127.0.0.1");
    if (!isPrimaryLocal || isLocalHost) {
      // Never replay credentials or mutations to another host after a network failure.
      return [PRIMARY_API_URL];
    }
  }
  urls.push(originApi);
  urls.push("/api/v1");

  if (isLocalHost) {
    urls.push("http://127.0.0.1:8000/api/v1");
    urls.push("http://localhost:8000/api/v1");
  }

  return Array.from(new Set(urls));
}

/**
 * Resolves a single best API base URL using the same environment-aware
 * priority order as the full candidate-fallback client below: an explicit
 * NEXT_PUBLIC_API_URL first (when usable from the current origin), then
 * same-origin "/api/v1", with the existing localhost dev fallbacks preserved
 * only when actually running on localhost. No trailing slash.
 *
 * For modules that issue a single fetch() per call (rather than retrying
 * across candidates), this is the one value to build request URLs from --
 * it never hardcodes a production hostname and never silently falls back to
 * http://localhost:8000 outside of an actual local-dev context.
 */
export function getApiBaseUrl(): string {
  const [primary] = getCandidateApiUrls();
  return (primary || "/api/v1").replace(/\/$/, "");
}

/**
 * A drop-in replacement for the global fetch() that adds the existing
 * Authorization: Bearer <token> header (same localStorage token key as the
 * main api client) when one is present. Takes a full URL, same as fetch()
 * itself -- build it with getApiBaseUrl() + the resource path.
 */
export async function authFetch(input: string, init: RequestInit = {}): Promise<Response> {
  const token = !PREVIEW && typeof window !== "undefined" ? localStorage.getItem("uzaii_token") : null;
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    ...(init.headers as Record<string, string> ?? {}),
  };
  if (token) {
    headers["Authorization"] = `Bearer ${token}`;
  }
  return fetch(input, { ...init, headers });
}

export interface ApiRequestOptions extends RequestInit {
  params?: Record<string, any>;
}

export interface ApiClientFunction {
  <T>(path: string, options?: ApiRequestOptions): Promise<T>;
  get<T>(path: string, options?: ApiRequestOptions): Promise<T>;
  post<T>(path: string, body?: any, options?: ApiRequestOptions): Promise<T>;
  put<T>(path: string, body?: any, options?: ApiRequestOptions): Promise<T>;
  patch<T>(path: string, body?: any, options?: ApiRequestOptions): Promise<T>;
  delete<T>(path: string, options?: ApiRequestOptions): Promise<T>;
}

async function baseApi<T>(path: string, options: ApiRequestOptions = {}): Promise<T> {
  const token = !PREVIEW && typeof window !== "undefined" ? localStorage.getItem("uzaii_token") : null;
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    ...(options.headers as Record<string, string> ?? {}),
  };

  if (token) {
    headers["Authorization"] = `Bearer ${token}`;
  }

  let finalPath = path;
  if (options.params) {
    const query = new URLSearchParams();
    Object.entries(options.params).forEach(([k, v]) => {
      if (v !== undefined && v !== null) {
        query.append(k, String(v));
      }
    });
    const queryString = query.toString();
    if (queryString) {
      finalPath += (finalPath.includes('?') ? '&' : '?') + queryString;
    }
  }

  // Build environment-safe candidate URLs (no localhost fallbacks in production)
  const candidateUrls = getCandidateApiUrls();

  let lastError: any = null;

  for (const baseUrl of candidateUrls) {
    const targetUrl = `${baseUrl.replace(/\/$/, '')}${finalPath}`;
    try {
      const response = await fetch(targetUrl, {
        ...options,
        headers,
      });

      const data = await response.json().catch(() => ({}));

      if (!response.ok) {
        const errorMsg = data?.error?.message ?? `API request failed with status ${response.status}`;
        const error = new Error(errorMsg);
        (error as any).status = response.status;
        (error as any).code = data?.error?.code ?? `HTTP_${response.status}`;
        throw error;
      }

      return data as T;
    } catch (err: any) {
      lastError = err;
      // If it's an HTTP error returned by server (e.g. 400, 401, 403, 404, 500), don't retry on other ports
      if (err?.status && err?.status >= 400) {
        throw err;
      }
      // Continue to next candidate URL on network connection failure
    }
  }

  // Network connection failed across all candidates
  const fallbackError = new Error(
    lastError?.message && lastError?.message !== "Failed to fetch"
      ? lastError.message
      : "Unable to connect to the backend server. Please verify the API service is reachable."
  );
  (fallbackError as any).status = 503;
  (fallbackError as any).code = "NETWORK_ERROR";
  throw fallbackError;
}

export const api: ApiClientFunction = Object.assign(
  <T>(path: string, options?: ApiRequestOptions) => baseApi<T>(path, options),
  {
    get: <T>(path: string, options?: ApiRequestOptions) =>
      baseApi<T>(path, { ...options, method: 'GET' }),
    post: <T>(path: string, body?: any, options?: ApiRequestOptions) =>
      baseApi<T>(path, {
        ...options,
        method: 'POST',
        body: body !== undefined ? (typeof body === 'string' ? body : JSON.stringify(body)) : undefined,
      }),
    put: <T>(path: string, body?: any, options?: ApiRequestOptions) =>
      baseApi<T>(path, {
        ...options,
        method: 'PUT',
        body: body !== undefined ? (typeof body === 'string' ? body : JSON.stringify(body)) : undefined,
      }),
    patch: <T>(path: string, body?: any, options?: ApiRequestOptions) =>
      baseApi<T>(path, {
        ...options,
        method: 'PATCH',
        body: body !== undefined ? (typeof body === 'string' ? body : JSON.stringify(body)) : undefined,
      }),
    delete: <T>(path: string, options?: ApiRequestOptions) =>
      baseApi<T>(path, { ...options, method: 'DELETE' }),
  }
);
