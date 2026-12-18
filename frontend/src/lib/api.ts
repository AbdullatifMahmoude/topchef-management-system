export interface ApiErrorPayload {
  detail?: unknown;
  error_code?: string;
  request_id?: string;
}

export class ApiError extends Error {
  readonly status: number;
  readonly errorCode: string;
  readonly detail: unknown;
  readonly requestId?: string;
  readonly isNetworkError: boolean;
  readonly isTimeout: boolean;

  constructor(params: {
    message: string;
    status: number;
    errorCode?: string;
    detail?: unknown;
    requestId?: string;
    isNetworkError?: boolean;
    isTimeout?: boolean;
  }) {
    super(params.message);
    this.name = "ApiError";
    this.status = params.status;
    this.errorCode = params.errorCode ?? "HTTP_ERROR";
    this.detail = params.detail;
    this.requestId = params.requestId;
    this.isNetworkError = Boolean(params.isNetworkError);
    this.isTimeout = Boolean(params.isTimeout);
  }
}

export interface ApiRequestOptions extends Omit<RequestInit, "body"> {
  body?: unknown;
  token?: string | null;
  timeoutMs?: number;
}

const DEFAULT_TIMEOUT_MS = 15_000;

export async function apiRequest<T>(path: string, options: ApiRequestOptions = {}): Promise<T> {
  const { body, token, timeoutMs = DEFAULT_TIMEOUT_MS, headers, ...rest } = options;
  const controller = new AbortController();
  const timeoutId = window.setTimeout(() => controller.abort(), timeoutMs);

  const requestHeaders = new Headers(headers);
  if (body !== undefined && !requestHeaders.has("Content-Type")) {
    requestHeaders.set("Content-Type", "application/json");
  }
  if (token) {
    requestHeaders.set("Authorization", `Bearer ${token}`);
  }

  try {
    const response = await fetch(path, {
      ...rest,
      headers: requestHeaders,
      body: body !== undefined ? JSON.stringify(body) : undefined,
      signal: controller.signal,
    });

    const contentType = response.headers.get("content-type") ?? "";
    const isJson = contentType.includes("application/json");
    const payload = isJson ? ((await response.json().catch(() => null)) as ApiErrorPayload | null) : null;

    if (!response.ok) {
      throw new ApiError({
        message: typeof payload?.detail === "string" ? payload.detail : `Request failed with ${response.status}`,
        status: response.status,
        errorCode: payload?.error_code,
        detail: payload?.detail,
        requestId: payload?.request_id ?? response.headers.get("x-request-id") ?? undefined,
      });
    }

    if (response.status === 204) {
      return undefined as T;
    }

    return payload as T;
  } catch (err) {
    if (err instanceof ApiError) {
      throw err;
    }
    if (err instanceof DOMException && err.name === "AbortError") {
      throw new ApiError({
        message: "Request timed out",
        status: 0,
        errorCode: "TIMEOUT",
        isTimeout: true,
      });
    }
    throw new ApiError({
      message: err instanceof Error ? err.message : "Network error",
      status: 0,
      errorCode: "NETWORK_ERROR",
      isNetworkError: true,
    });
  } finally {
    window.clearTimeout(timeoutId);
  }
}
