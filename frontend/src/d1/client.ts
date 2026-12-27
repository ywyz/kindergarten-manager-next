/**
 * D1 typed API client: same-origin fetch with the per-launch app session
 * header (module memory only — never in the URL, storage or logs), typed
 * error envelope ({error:{code,message,details?}}), and a request helper
 * that keeps `details` for callers (config version conflicts, export acks).
 */

export const SESSION_HEADER = 'X-App-Session'

let sessionToken: string | null = null
let sessionEpoch = 0

export function setSessionToken(token: string | null): void {
  // Only a real value change starts a new session generation. Repeated
  // bootstrap/refresh calls with the same token must not invalidate work that
  // is already in flight for this launch.
  if (token === sessionToken) return
  sessionToken = token
  sessionEpoch += 1
}

/** Monotonic in-memory session generation; never exposes the token itself. */
export function getSessionEpoch(): number {
  return sessionEpoch
}

export function hasSessionToken(): boolean {
  return sessionToken !== null
}

/** Session header for the raw-binary export request (token stays in memory). */
export function sessionHeaders(): Record<string, string> {
  return sessionToken !== null ? { [SESSION_HEADER]: sessionToken } : {}
}

export interface ApiErrorBody {
  error?: { code?: string; message?: string; details?: Record<string, unknown> }
}

export class ApiError extends Error {
  status: number
  code?: string
  details?: Record<string, unknown>

  constructor(
    status: number,
    message: string,
    code?: string,
    details?: Record<string, unknown>,
  ) {
    super(message)
    this.status = status
    this.code = code
    this.details = details
  }
}

/** Sentinel for a body that could not be read/parsed (never returned). */
const UNREADABLE = Symbol('unreadable')

/** Code of ApiError thrown when a response arrives after the session epoch moved. */
export const STALE_SESSION_EPOCH = 'STALE_SESSION_EPOCH'

function staleSessionError(): ApiError {
  return new ApiError(0, '应用会话已换代，旧请求结果已丢弃', STALE_SESSION_EPOCH)
}

export function isStaleSessionError(err: unknown): boolean {
  return err instanceof ApiError && err.code === STALE_SESSION_EPOCH
}

function toError(status: number, body: unknown): ApiError {
  const error = (body as ApiErrorBody)?.error
  const code = error?.code
  const message = error?.message || `请求失败（HTTP ${status}）`
  return new ApiError(status, message, code, error?.details)
}

async function requestWithStatusRaw<T>(
  method: string,
  path: string,
  body?: unknown,
): Promise<{ status: number; data: T }> {
  const headers: Record<string, string> = { 'cache-control': 'no-store' }
  if (sessionToken !== null) headers[SESSION_HEADER] = sessionToken
  let response: Response
  try {
    response = await fetch(path, {
      method,
      headers:
        body === undefined
          ? headers
          : { ...headers, 'content-type': 'application/json' },
      mode: 'same-origin',
      body: body === undefined ? undefined : JSON.stringify(body),
    })
  } catch (err) {
    // Transport-level failure: no HTTP status (may or may not have reached
    // the server — callers must treat saves as indeterminate).
    throw new ApiError(0, `网络请求异常：${String(err)}`)
  }
  const payload = await response.json().catch(() => UNREADABLE)
  if (!response.ok) {
    throw toError(response.status, payload === UNREADABLE ? null : payload)
  }
  if (payload === UNREADABLE || payload === null) {
    // A 2xx whose body could not be read/parsed (truncated / invalid JSON) is
    // NOT a successful empty result: the server may already have applied the
    // operation. Report an indeterminate outcome (status 0) so callers keep
    // their original request and reconcile through the receipt, instead of
    // returning null and polluting business state.
    throw new ApiError(
      0,
      `响应无法解析：结果未知（HTTP ${response.status}）`,
    )
  }
  return { status: response.status, data: payload as T }
}

/**
 * P2a: every response belongs to the session epoch it was issued under.  If
 * the token changed (login switch / logout / new launch) while the request
 * was in flight, the late answer is discarded instead of being applied to the
 * new context.
 */
async function requestWithStatus<T>(
  method: string,
  path: string,
  body?: unknown,
): Promise<{ status: number; data: T }> {
  const epochAtRequest = sessionEpoch
  let result: { status: number; data: T }
  try {
    result = await requestWithStatusRaw<T>(method, path, body)
  } catch (err) {
    if (epochAtRequest !== sessionEpoch) throw staleSessionError()
    throw err
  }
  if (epochAtRequest !== sessionEpoch) throw staleSessionError()
  return result
}

async function request<T>(
  method: string,
  path: string,
  body?: unknown,
): Promise<T> {
  return (await requestWithStatus<T>(method, path, body)).data
}

export function apiGet<T>(path: string): Promise<T> {
  return request<T>('GET', path)
}

export function apiPost<T>(path: string, body?: unknown): Promise<T> {
  return request<T>('POST', path, body ?? {})
}

/** POST that keeps the real HTTP status for callers that must distinguish
 * create (201) from an existing same-day record (200). */
export function apiPostWithStatus<T>(
  path: string,
  body?: unknown,
): Promise<{ status: number; data: T }> {
  return requestWithStatus<T>('POST', path, body ?? {})
}

export function apiPatch<T>(path: string, body: unknown): Promise<T> {
  return request<T>('PATCH', path, body)
}

export function apiPut<T>(path: string, body: unknown): Promise<T> {
  return request<T>('PUT', path, body)
}

export function apiDelete<T>(path: string, body: unknown): Promise<T> {
  return request<T>('DELETE', path, body)
}

/** Multipart upload (the browser sets the boundary; never set content-type). */
async function apiUploadRaw<T>(path: string, form: FormData): Promise<T> {
  const headers: Record<string, string> = { 'cache-control': 'no-store' }
  if (sessionToken !== null) headers[SESSION_HEADER] = sessionToken
  let response: Response
  try {
    response = await fetch(path, {
      method: 'POST',
      headers,
      mode: 'same-origin',
      body: form,
    })
  } catch (err) {
    throw new ApiError(0, `网络请求异常：${String(err)}`)
  }
  const payload = await response.json().catch(() => UNREADABLE)
  if (!response.ok) {
    throw toError(response.status, payload === UNREADABLE ? null : payload)
  }
  if (payload === UNREADABLE || payload === null) {
    throw new ApiError(0, `响应无法解析：结果未知（HTTP ${response.status}）`)
  }
  return payload as T
}

export async function apiUpload<T>(path: string, form: FormData): Promise<T> {
  const epochAtRequest = sessionEpoch
  let result: T
  try {
    result = await apiUploadRaw<T>(path, form)
  } catch (err) {
    if (epochAtRequest !== sessionEpoch) throw staleSessionError()
    throw err
  }
  if (epochAtRequest !== sessionEpoch) throw staleSessionError()
  return result
}

/**
 * Authenticated binary read (observation photos). The session header is
 * required even for images; callers receive a Blob and own its object URL.
 */
async function apiGetBlobRaw(
  path: string,
  signal?: AbortSignal,
): Promise<Blob> {
  const headers: Record<string, string> = { 'cache-control': 'no-store' }
  if (sessionToken !== null) headers[SESSION_HEADER] = sessionToken
  let response: Response
  try {
    response = await fetch(path, {
      method: 'GET',
      headers,
      mode: 'same-origin',
      signal,
    })
  } catch (err) {
    throw new ApiError(0, `网络请求异常：${String(err)}`)
  }
  if (!response.ok) {
    const payload = await response.json().catch(() => UNREADABLE)
    throw toError(response.status, payload === UNREADABLE ? null : payload)
  }
  try {
    return await response.blob()
  } catch (err) {
    throw new ApiError(0, `图片读取失败：${String(err)}`)
  }
}

export async function apiGetBlob(
  path: string,
  signal?: AbortSignal,
): Promise<Blob> {
  const epochAtRequest = sessionEpoch
  let result: Blob
  try {
    result = await apiGetBlobRaw(path, signal)
  } catch (err) {
    if (epochAtRequest !== sessionEpoch) throw staleSessionError()
    throw err
  }
  if (epochAtRequest !== sessionEpoch) throw staleSessionError()
  return result
}

/** Percent-encode one path segment (term/plan/request ids are opaque). */
export function pathSegment(value: string): string {
  return encodeURIComponent(value)
}
