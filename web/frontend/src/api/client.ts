import { API_BASE } from '../core/constants.ts'
import { defaultHttpMessage, extractErrorMessage } from '../core/errors.ts'
import {
  parseContext,
  parseOperationResult,
  parseSnapshot,
  parseWeek,
} from '../core/parse.ts'
import type { Context, WeekTarget } from '../core/types.ts'
import type { ApiResult, WebApi } from '../core/web-api.ts'

type FetchLike = (input: string, init?: RequestInit) => Promise<Response>

export interface HttpWebApiOptions {
  baseUrl?: string
  fetchImpl?: FetchLike
  timeoutMs?: number
}

function parseJsonSafe(text: string): unknown {
  if (text === '') return undefined
  try {
    return JSON.parse(text)
  } catch {
    return undefined
  }
}

function weekPath(target: WeekTarget, suffix = ''): string {
  const base =
    `/classes/${encodeURIComponent(target.class_id)}` +
    `/weekly/${encodeURIComponent(target.term_id)}` +
    `/${encodeURIComponent(target.week_start)}`
  return `${base}${suffix}`
}

interface RequestOptions<T> {
  method: 'GET' | 'POST' | 'PUT' | 'DELETE'
  path: string
  csrf?: string
  body?: unknown
  parse: (data: unknown) => T | null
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

  async function request<T>(opts: RequestOptions<T>): Promise<ApiResult<T>> {
    const headers: Record<string, string> = { Accept: 'application/json' }
    if (opts.body !== undefined) headers['Content-Type'] = 'application/json; charset=utf-8'
    if (opts.csrf !== undefined) headers['X-CSRF-Token'] = opts.csrf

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
        credentials: 'same-origin',
        redirect: 'error',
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

    if (opts.allowEmpty && (text === '' || payload === undefined)) {
      return { ok: true, data: undefined as T }
    }
    if (payload === undefined) {
      return {
        ok: false,
        error: { kind: 'unknown', reason: 'malformed', message: '服务返回的内容无法识别，结果未知。' },
      }
    }
    const parsed = opts.parse(payload)
    if (parsed === null || parsed === undefined) {
      return {
        ok: false,
        error: { kind: 'unknown', reason: 'malformed', message: '服务返回的内容无法识别，结果未知。' },
      }
    }
    return { ok: true, data: parsed }
  }

  return {
    login(code: string) {
      return request<Context>({
        method: 'POST',
        path: '/session',
        body: { code },
        parse: parseContext,
      })
    },
    getSession() {
      return request<Context>({
        method: 'GET',
        path: '/session',
        parse: parseContext,
      })
    },
    logout(csrf: string) {
      return request<void>({
        method: 'DELETE',
        path: '/session',
        csrf,
        parse: () => undefined as void,
        allowEmpty: true,
      })
    },
    selectClass(csrf: string, classId: string) {
      return request<Context>({
        method: 'PUT',
        path: '/me/class',
        csrf,
        body: { class_id: classId },
        parse: (data) => {
          const context = parseContext(data)
          if (!context || context.class_id !== classId) return null
          return context
        },
      })
    },
    getWeek(csrf: string, target: WeekTarget) {
      return request({
        method: 'GET',
        path: weekPath(target),
        csrf,
        parse: (data) => parseWeek(data, target),
      })
    },
    saveWeek(csrf: string, target: WeekTarget, body) {
      return request({
        method: 'POST',
        path: weekPath(target, '/save'),
        csrf,
        body: {
          request_id: body.request_id,
          expected_version: body.expected_version,
          content: body.content,
        },
        parse: (data) => parseWeek(data, target),
      })
    },
    confirmWeek(csrf: string, target: WeekTarget, body) {
      return request({
        method: 'POST',
        path: weekPath(target, '/confirm'),
        csrf,
        body: {
          request_id: body.request_id,
          expected_version: body.expected_version,
        },
        parse: (data) => parseSnapshot(data, target),
      })
    },
    getConfirmation(csrf: string, target: WeekTarget, confirmationId: string) {
      return request({
        method: 'GET',
        path: weekPath(target, `/confirmations/${encodeURIComponent(confirmationId)}`),
        csrf,
        parse: (data) => parseSnapshot(data, target),
      })
    },
    getOperation(csrf: string, target: WeekTarget, requestId: string) {
      return request({
        method: 'GET',
        path: weekPath(target, `/operations/${encodeURIComponent(requestId)}`),
        csrf,
        parse: (data) => parseOperationResult(data, target),
      })
    },
  }
}

export type { ApiError } from '../core/web-api.ts'
