import { API_BASE, WEEK_PATH, isTeacherKey } from '../core/constants.ts'
import { defaultHttpMessage, extractErrorMessage } from '../core/errors.ts'
import type {
  ConfirmRequestBody,
  OperationResult,
  SaveRequestBody,
  SessionInfo,
  Snapshot,
  TeacherKey,
  Week,
} from '../core/types.ts'
import type { ApiError, ApiResult, WebApi } from '../core/web-api.ts'

type FetchLike = (input: string, init?: RequestInit) => Promise<Response>

export interface HttpWebApiOptions {
  baseUrl?: string
  fetchImpl?: FetchLike
  timeoutMs?: number
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}

function isWeekShape(value: unknown): value is Week {
  if (!isRecord(value)) return false
  if (typeof value.version !== 'number' || !Number.isFinite(value.version)) return false
  if (!isRecord(value.content)) return false
  if (!Array.isArray(value.content.days) || value.content.days.length !== 5) return false
  if (!isRecord(value.content.games)) return false
  if (!Array.isArray(value.confirmations)) return false
  if (typeof value.class_name !== 'string' || typeof value.term_name !== 'string') return false
  if (typeof value.class_id !== 'string' || typeof value.term_id !== 'string') return false
  if (typeof value.week_start !== 'string') return false
  for (const day of value.content.days) {
    if (!isRecord(day)) return false
    if (typeof day.date !== 'string') return false
    if (typeof day.morning_talk_topic !== 'string') return false
    if (typeof day.group_activity_theme !== 'string') return false
  }
  for (const key of ['collective_1', 'collective_2', 'free_choice_1', 'focus_area']) {
    const entry = (value.content.games as Record<string, unknown>)[key]
    if (entry === null || entry === undefined) continue
    if (!isRecord(entry)) return false
    if (typeof entry.name !== 'string') return false
    if (!(typeof entry.date === 'string' || entry.date === null)) return false
  }
  return true
}

function isSnapshotShape(value: unknown): value is Snapshot {
  if (!isRecord(value)) return false
  if (typeof value.confirmation_id !== 'string' || value.confirmation_id === '') return false
  if (typeof value.confirmation_version !== 'number') return false
  if (typeof value.version !== 'number') return false
  if (typeof value.confirmed_by !== 'string') return false
  if (typeof value.confirmed_at !== 'string') return false
  if (!isRecord(value.content)) return false
  if (!Array.isArray(value.content.days) || !isRecord(value.content.games)) return false
  return true
}

function isSessionShape(value: unknown): value is SessionInfo {
  if (!isRecord(value)) return false
  if (typeof value.token !== 'string' || value.token === '') return false
  if (!isTeacherKey(value.teacher)) return false
  if (typeof value.name !== 'string' || typeof value.school !== 'string' || typeof value.class_name !== 'string') {
    return false
  }
  return true
}

function parseJsonSafe(text: string): unknown {
  if (text === '') return undefined
  try {
    return JSON.parse(text)
  } catch {
    return undefined
  }
}

interface RequestOptions {
  method: 'GET' | 'POST' | 'DELETE'
  path: string
  token?: string
  body?: unknown
  validate: (data: unknown) => boolean
  allowEmpty?: boolean
}

export function createHttpWebApi(options: HttpWebApiOptions = {}): WebApi {
  const baseUrl = (options.baseUrl ?? API_BASE).replace(/\/+$/, '')
  const timeoutMs = options.timeoutMs ?? 15000
  const fetchImpl: FetchLike =
    options.fetchImpl ??
    ((input, init) => {
      if (typeof globalThis.fetch !== 'function') {
        return Promise.reject(new Error('fetch unavailable'))
      }
      return globalThis.fetch(input, init)
    })

  async function request<T>(opts: RequestOptions): Promise<ApiResult<T>> {
    const headers: Record<string, string> = { Accept: 'application/json' }
    if (opts.body !== undefined) headers['Content-Type'] = 'application/json; charset=utf-8'
    if (opts.token !== undefined) headers.Authorization = `Bearer ${opts.token}`

    const controller = new AbortController()
    let timedOut = false
    let timer: ReturnType<typeof setTimeout> | null = null
    let timeoutPromise: Promise<never> | null = null
    if (timeoutMs > 0) {
      timeoutPromise = new Promise<never>((_, reject) => {
        timer = setTimeout(() => {
          timedOut = true
          controller.abort()
          reject(new Error('timeout'))
        }, timeoutMs)
      })
      // 计时器可能先于响应体读取触发，提前挂接 catch，避免未处理拒绝告警。
      timeoutPromise.catch(() => {})
    }

    let response: Response
    try {
      response = await fetchImpl(`${baseUrl}${opts.path}`, {
        method: opts.method,
        headers,
        body: opts.body === undefined ? undefined : JSON.stringify(opts.body),
        cache: 'no-store',
        credentials: 'omit',
        signal: controller.signal,
      })
    } catch {
      if (timer !== null) clearTimeout(timer)
      if (timedOut) {
        return {
          ok: false,
          error: { kind: 'unknown', reason: 'timeout', message: '请求超时，未收到服务响应。' },
        }
      }
      return {
        ok: false,
        error: { kind: 'unknown', reason: 'network', message: '网络连接失败或已中断，未收到服务响应。' },
      }
    }
    let text = ''
    try {
      // 超时计时器覆盖响应头与响应体读取全过程：既 abort 读取，也与计时器 Promise 竞速，
      // 即使响应体流不响应 abort 也能按时返回 unknown/timeout，让调用方保留原编号去查回执。
      const bodyPromise = response.text()
      text = timeoutPromise ? await Promise.race([bodyPromise, timeoutPromise]) : await bodyPromise
    } catch {
      if (timer !== null) clearTimeout(timer)
      if (!response.ok && response.status < 500) {
        return {
          ok: false,
          error: {
            kind: 'http',
            status: response.status,
            message: defaultHttpMessage(response.status),
          },
        }
      }
      if (timedOut) {
        return {
          ok: false,
          error: { kind: 'unknown', reason: 'timeout', message: '读取响应超时，结果未知。' },
        }
      }
      return {
        ok: false,
        error: { kind: 'unknown', reason: 'network', message: '读取响应时连接中断，结果未知。' },
      }
    }
    if (timer !== null) clearTimeout(timer)
    const payload = parseJsonSafe(text)

    if (!response.ok) {
      const fallback = defaultHttpMessage(response.status)
      const message = extractErrorMessage(payload, fallback)
      if (response.status >= 500) {
        return {
          ok: false,
          error: { kind: 'unknown', reason: 'server', message },
        }
      }
      return {
        ok: false,
        error: { kind: 'http', status: response.status, message },
      }
    }

    if (opts.allowEmpty && (text === '' || payload === undefined) && opts.method === 'DELETE') {
      return { ok: true, data: undefined as T }
    }
    if (payload === undefined || !opts.validate(payload)) {
      return {
        ok: false,
        error: { kind: 'unknown', reason: 'malformed', message: '服务返回的内容无法识别，结果未知。' },
      }
    }
    return { ok: true, data: payload as T }
  }

  return {
    createSession(teacher: TeacherKey) {
      return request<SessionInfo>({
        method: 'POST',
        path: '/session',
        body: { teacher },
        validate: isSessionShape,
      })
    },
    deleteSession(token: string) {
      return request<void>({
        method: 'DELETE',
        path: '/session',
        token,
        validate: () => true,
        allowEmpty: true,
      })
    },
    getWeek(token: string) {
      return request<Week>({
        method: 'GET',
        path: WEEK_PATH,
        token,
        validate: isWeekShape,
      })
    },
    saveWeek(token: string, body: SaveRequestBody) {
      return request<Week>({
        method: 'POST',
        path: `${WEEK_PATH}/save`,
        token,
        body: {
          request_id: body.request_id,
          expected_version: body.expected_version,
          content: body.content,
        },
        validate: isWeekShape,
      })
    },
    confirmWeek(token: string, body: ConfirmRequestBody) {
      return request<Snapshot>({
        method: 'POST',
        path: `${WEEK_PATH}/confirm`,
        token,
        body: {
          request_id: body.request_id,
          expected_version: body.expected_version,
        },
        validate: isSnapshotShape,
      })
    },
    getConfirmation(token: string, confirmationId: string) {
      return request<Snapshot>({
        method: 'GET',
        path: `${WEEK_PATH}/confirmations/${encodeURIComponent(confirmationId)}`,
        token,
        validate: isSnapshotShape,
      })
    },
    getOperation(token: string, requestId: string) {
      return request<OperationResult>({
        method: 'GET',
        path: `${WEEK_PATH}/operations/${encodeURIComponent(requestId)}`,
        token,
        validate: (data) => {
          if (!isRecord(data)) return false
          if (data.kind === 'save') return isWeekShape(data.result)
          if (data.kind === 'confirm') return isSnapshotShape(data.result)
          return false
        },
      })
    },
  }
}

export type { ApiError }
