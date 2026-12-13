const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export const USE_MOCKS = process.env.NEXT_PUBLIC_USE_MOCKS === "true";

export class ApiError extends Error {
  readonly status: number;
  readonly details?: unknown;

  constructor(message: string, status: number, details?: unknown) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.details = details;
  }
}

const AUTH_STORAGE_KEY = "securerag-auth";
const UI_STORAGE_KEY = "securerag-ui";

/**
 * Access token kept in memory only (never localStorage). It is populated from
 * the login/me response and sent as `Authorization: Bearer …`, so the API also
 * works when third-party cookies are blocked. The HttpOnly cookie remains the
 * persistence mechanism; a reload re-hydrates the token via `/auth/me`.
 */
let accessToken: string | null = null;
let refreshPromise: Promise<boolean> | null = null;

export function setAccessToken(token: string | null): void {
  accessToken = token || null;
}

async function tryRefreshSession(): Promise<boolean> {
  if (typeof window === "undefined") return false;
  if (refreshPromise) return refreshPromise;
  refreshPromise = (async () => {
    try {
      const res = await fetch(`${API_URL}/auth/refresh`, {
        method: "POST",
        credentials: "include",
      });
      if (!res.ok) return false;
      const body = (await res.json()) as { accessToken?: string };
      if (body.accessToken) {
        accessToken = body.accessToken;
      }
      return true;
    } catch {
      return false;
    } finally {
      refreshPromise = null;
    }
  })();
  return refreshPromise;
}

function bearerHeaders(): Record<string, string> {
  return accessToken ? { Authorization: `Bearer ${accessToken}` } : {};
}

/**
 * The active organization is persisted by the UI store. Sending it as a
 * tenant hint lets the backend derive the correct membership (it still
 * verifies the user belongs to that tenant) when a user belongs to more than
 * one organization.
 *
 * The hint is only sent when it matches an organization already present in the
 * persisted auth session. That prevents a stale/demo value (or an organization
 * removed from the account) from being sent to the backend, which correctly
 * rejects unknown tenant hints with 403.
 */
function activeTenantHeaders(): Record<string, string> {
  if (typeof window === "undefined") return {};
  try {
    const raw = window.localStorage.getItem(UI_STORAGE_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw) as {
      state?: { activeOrganizationId?: unknown };
    };
    const id = parsed.state?.activeOrganizationId;
    if (typeof id !== "string" || id.length === 0) return {};

    const authRaw = window.localStorage.getItem(AUTH_STORAGE_KEY);
    if (!authRaw) return {};
    const auth = JSON.parse(authRaw) as {
      state?: { organizations?: unknown };
    };
    const organizations = Array.isArray(auth.state?.organizations)
      ? auth.state.organizations
      : [];
    const known = organizations.some(
      (org) =>
        typeof org === "object" &&
        org !== null &&
        (org as { id?: unknown }).id === id,
    );
    return known ? { "X-Tenant-Id": id } : {};
  } catch {
    return {};
  }
}


/**
 * Session expiry: a 401 from any non-auth endpoint means the backend no longer
 * recognises the session cookie. Drop the locally persisted session and send
 * the user back to /login so the app never keeps showing authenticated UI
 * against an expired server session.
 */
function handleUnauthorized(path: string): void {
  if (typeof window === "undefined") return;
  if (path.startsWith("/auth/")) return; // credential errors are not expiry
  accessToken = null;
  try {
    window.localStorage.removeItem(AUTH_STORAGE_KEY);
  } catch {
    // storage unavailable — the redirect below is still enough
  }
  if (!window.location.pathname.startsWith("/login")) {
    window.location.replace("/login");
  }
}

function messageFromDetails(details: unknown, status: number): string {
  if (typeof details === "object" && details !== null && "detail" in details) {
    return String((details as { detail: unknown }).detail);
  }
  return `Request failed with status ${status}`;
}

export interface RequestOptions {
  method?: "GET" | "POST" | "PATCH" | "PUT" | "DELETE";
  body?: unknown;
  signal?: AbortSignal;
  headers?: Record<string, string>;
  /** Set false for session bootstrap, where a stale hint must not win. */
  tenantHint?: boolean;
}

async function authorizedFetch(
  path: string,
  options: RequestOptions = {},
): Promise<Response> {
  const { method = "GET", body, signal, headers = {}, tenantHint = true } = options;

  const send = (withBearer: boolean) =>
    fetch(`${API_URL}${path}`, {
      method,
      signal,
      headers: {
        "Content-Type": "application/json",
        ...(withBearer ? bearerHeaders() : {}),
        ...(tenantHint ? activeTenantHeaders() : {}),
        ...headers,
      },
      body: body === undefined ? undefined : JSON.stringify(body),
      credentials: "include",
    });

  const hadBearer = accessToken !== null;
  let response = await send(true);
  // A stale in-memory token must not shadow a valid HttpOnly cookie.
  if (response.status === 401 && hadBearer && (path === "/auth/me" || !path.startsWith("/auth/"))) {
    response = await send(false);
  }
  // If still 401 on a protected endpoint, attempt silent single-flight refresh.
  if (response.status === 401 && !path.startsWith("/auth/")) {
    const refreshed = await tryRefreshSession();
    if (refreshed) {
      response = await send(true);
    }
  }

  if (!response.ok) {
    let details: unknown;
    try {
      details = await response.json();
    } catch {
      details = await response.text();
    }
    if (response.status === 401) handleUnauthorized(path);
    throw new ApiError(messageFromDetails(details, response.status), response.status, details);
  }

  return response;
}

/**
 * Thin fetch wrapper. The browser sends the ambient session cookie and, when
 * available, the in-memory access token. The frontend never transmits tenant
 * or role information of its own accord beyond a membership-validated hint;
 * the backend derives the effective tenant from the authenticated principal.
 */
export async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const response = await authorizedFetch(path, options);

  if (response.status === 204) {
    return undefined as T;
  }

  return (await response.json()) as T;
}

/** Open an authenticated Server-Sent Events stream with full 401 refresh support. */
export async function streamRequest(
  path: string,
  options: RequestOptions = {},
): Promise<Response> {
  return authorizedFetch(path, {
    ...options,
    headers: {
      Accept: "text/event-stream",
      ...(options.headers ?? {}),
    },
  });
}

export interface UploadRequestOptions {
  onProgress?: (fraction: number) => void;
  signal?: AbortSignal;
}

/**
 * Authenticated binary download (document bytes, exports). Uses the same
 * ambient credentials and tenant hint as the JSON request wrapper.
 */
export async function requestBlob(
  path: string,
  options: { signal?: AbortSignal } = {},
): Promise<Blob> {
  const send = (withBearer: boolean) =>
    fetch(`${API_URL}${path}`, {
      signal: options.signal,
      headers: {
        ...(withBearer ? bearerHeaders() : {}),
        ...activeTenantHeaders(),
      },
      credentials: "include",
    });

  const hadBearer = accessToken !== null;
  let response = await send(true);
  if (response.status === 401 && hadBearer) {
    response = await send(false);
  }
  if (response.status === 401 && !path.startsWith("/auth/")) {
    const refreshed = await tryRefreshSession();
    if (refreshed) {
      response = await send(true);
    }
  }

  if (!response.ok) {
    let details: unknown;
    try {
      details = await response.json();
    } catch {
      details = await response.text();
    }
    if (response.status === 401) handleUnauthorized(path);
    throw new ApiError(messageFromDetails(details, response.status), response.status, details);
  }

  return response.blob();
}

/**
 * Multipart upload with real byte progress (XHR — `fetch` cannot report upload
 * progress). Sends the ambient session cookie exactly like `request`, surfaces
 * the backend's `detail` message on failure, and honours AbortSignal for
 * per-file cancel.
 */
export function uploadRequest<T>(
  path: string,
  formData: FormData,
  options: UploadRequestOptions = {},
): Promise<T> {
  const { onProgress, signal } = options;

  return new Promise<T>((resolve, reject) => {
    if (signal?.aborted) {
      reject(new DOMException("Aborted", "AbortError"));
      return;
    }

    const xhr = new XMLHttpRequest();
    const onAbort = () => xhr.abort();

    const settleAbort = () => {
      signal?.removeEventListener("abort", onAbort);
      reject(new DOMException("Aborted", "AbortError"));
    };

    xhr.open("POST", `${API_URL}${path}`, true);
    xhr.withCredentials = true;
    const token = bearerHeaders().Authorization;
    if (token) xhr.setRequestHeader("Authorization", token);
    const tenant = activeTenantHeaders()["X-Tenant-Id"];
    if (tenant) xhr.setRequestHeader("X-Tenant-Id", tenant);

    xhr.upload.onprogress = (event) => {
      if (onProgress && event.lengthComputable && event.total > 0) {
        onProgress(event.loaded / event.total);
      }
    };

    xhr.onload = () => {
      signal?.removeEventListener("abort", onAbort);
      let details: unknown;
      try {
        details = JSON.parse(xhr.responseText);
      } catch {
        details = xhr.responseText;
      }
      if (xhr.status >= 200 && xhr.status < 300) {
        resolve(details as T);
        return;
      }
      if (xhr.status === 401) handleUnauthorized(path);
      reject(new ApiError(messageFromDetails(details, xhr.status), xhr.status, details));
    };

    xhr.onerror = () => {
      signal?.removeEventListener("abort", onAbort);
      reject(new ApiError("The upload could not reach the server.", 0));
    };

    xhr.onabort = settleAbort;

    signal?.addEventListener("abort", onAbort);
    xhr.send(formData);
  });
}
