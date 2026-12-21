import test from 'node:test'
import assert from 'node:assert/strict'
import { createHttpWebApi } from '../../frontend/src/api/client.ts'
import { WEEK_PATH } from '../../frontend/src/core/constants.ts'
import { makeInitialContent, makeInitialWeek, makeIdGenerator } from './fake-api.mjs'

function response(status, body) {
  return {
    ok: status >= 200 && status < 300,
    status,
    text: async () => (body === undefined ? '' : typeof body === 'string' ? body : JSON.stringify(body)),
  }
}

function snapshot() {
  return {
    confirmation_id: 'conf-1',
    confirmation_version: 1,
    version: 2,
    confirmed_by: '林老师',
    confirmed_at: '2026-12-21T08:00:00+08:00',
    content: makeInitialContent(),
  }
}

function session() {
  return { token: 'secret-token', teacher: 'a', name: '林老师', school: '向日葵幼儿园', class_name: '中一班' }
}

function capture(responseValue) {
  const calls = []
  const fetchImpl = async (url, init) => {
    calls.push({ url, init })
    if (typeof responseValue === 'function') return responseValue(url, init)
    return responseValue
  }
  return { calls, fetchImpl }
}

test('createSession：POST /api/web/session，无令牌，精确请求体', async () => {
  const { calls, fetchImpl } = capture(response(200, session()))
  const api = createHttpWebApi({ fetchImpl })
  const res = await api.createSession('a')
  assert.equal(res.ok, true)
  assert.equal(res.data.name, '林老师')
  assert.equal(calls.length, 1)
  assert.equal(calls[0].url, '/api/web/session')
  assert.equal(calls[0].init.method, 'POST')
  assert.equal(calls[0].init.body, '{"teacher":"a"}')
  assert.equal(calls[0].init.cache, 'no-store')
  assert.equal(calls[0].init.credentials, 'omit')
  assert.equal('Authorization' in calls[0].init.headers, false)
  assert.equal(calls[0].init.headers['Content-Type'], 'application/json; charset=utf-8')
})

test('saveWeek：Bearer 仅放请求头，正文与地址不含令牌，请求体只含三个字段', async () => {
  const week = makeInitialWeek()
  const { calls, fetchImpl } = capture(response(200, week))
  const api = createHttpWebApi({ fetchImpl })
  const id = makeIdGenerator()()
  const body = { request_id: id, expected_version: 1, content: makeInitialContent(), extra: '不应发送' }
  const res = await api.saveWeek('secret-token', body)
  assert.equal(res.ok, true)
  assert.equal(calls[0].url, `/api/web${WEEK_PATH}/save`)
  assert.equal(calls[0].url.includes('secret-token'), false)
  assert.equal(calls[0].init.headers.Authorization, 'Bearer secret-token')
  assert.equal(calls[0].init.method, 'POST')
  assert.deepEqual(Object.keys(JSON.parse(calls[0].init.body)), ['request_id', 'expected_version', 'content'])
  assert.equal(calls[0].init.body.includes('extra'), false)
  assert.equal(calls[0].init.cache, 'no-store')
  assert.equal(calls[0].init.credentials, 'omit')
})

test('confirmWeek：只发送 request_id 与 expected_version，解析 Snapshot', async () => {
  const { calls, fetchImpl } = capture(response(200, snapshot()))
  const api = createHttpWebApi({ fetchImpl })
  const id = makeIdGenerator(5)()
  const body = { request_id: id, expected_version: 2, extra: true }
  const res = await api.confirmWeek('secret-token', body)
  assert.equal(res.ok, true)
  assert.equal(res.data.confirmation_id, 'conf-1')
  assert.equal(calls[0].url, `/api/web${WEEK_PATH}/confirm`)
  assert.deepEqual(JSON.parse(calls[0].init.body), { request_id: id, expected_version: 2 })
  assert.equal(calls[0].init.headers.Authorization, 'Bearer secret-token')
})

test('getWeek / getConfirmation / getOperation / deleteSession 路径与鉴权', async () => {
  const week = makeInitialWeek()
  const { calls, fetchImpl } = capture((url) => {
    if (url.endsWith('/session')) return response(204, undefined)
    if (url.includes('/confirmations/')) return response(200, snapshot())
    if (url.includes('/operations/')) {
      if (url.includes('missing')) return response(404, { detail: '没有记录' })
      return response(200, { kind: 'save', result: week })
    }
    return response(200, week)
  })
  const api = createHttpWebApi({ fetchImpl })
  const w = await api.getWeek('t1')
  assert.equal(w.ok, true)
  const s = await api.getConfirmation('t1', 'conf/1')
  assert.equal(s.ok, true)
  const op = await api.getOperation('t1', 'req-1')
  assert.equal(op.ok, true)
  assert.equal(op.data.kind, 'save')
  const missing = await api.getOperation('t1', 'missing')
  assert.equal(missing.ok, false)
  assert.equal(missing.error.kind, 'http')
  assert.equal(missing.error.status, 404)
  const del = await api.deleteSession('t1')
  assert.equal(del.ok, true)

  assert.equal(calls[0].url, `/api/web${WEEK_PATH}`)
  assert.equal(calls[0].init.method, 'GET')
  assert.equal(calls[0].init.headers.Authorization, 'Bearer t1')
  assert.equal(calls[1].url, `/api/web${WEEK_PATH}/confirmations/conf%2F1`)
  assert.equal(calls[2].url, `/api/web${WEEK_PATH}/operations/req-1`)
  assert.equal(calls[4].url, '/api/web/session')
  assert.equal(calls[4].init.method, 'DELETE')
  assert.equal(calls[4].init.headers.Authorization, 'Bearer t1')
  assert.equal(calls[4].init.body, undefined)
})

test('HTTP 错误解析：detail 字符串与验证数组；4xx 为确定失败', async () => {
  const api409 = createHttpWebApi({ fetchImpl: async () => response(409, { detail: '版本冲突：线上内容已更新' }) })
  const r409 = await api409.saveWeek('t', { request_id: makeIdGenerator()(), expected_version: 1, content: makeInitialContent() })
  assert.equal(r409.ok, false)
  assert.deepEqual(r409.error, { kind: 'http', status: 409, message: '版本冲突：线上内容已更新' })

  const api422 = createHttpWebApi({
    fetchImpl: async () => response(422, { detail: [{ loc: ['body', 'content'], msg: '字段无效' }] }),
  })
  const r422 = await api422.confirmWeek('t', { request_id: makeIdGenerator()(), expected_version: 1 })
  assert.equal(r422.ok, false)
  assert.equal(r422.error.kind, 'http')
  assert.equal(r422.error.status, 422)
  assert.equal(r422.error.message, 'body.content：字段无效')

  const api401 = createHttpWebApi({ fetchImpl: async () => response(401, { detail: '会话无效' }) })
  const r401 = await api401.getWeek('bad')
  assert.equal(r401.ok, false)
  assert.equal(r401.error.status, 401)
  assert.equal(r401.error.message, '会话无效')

  const api403 = createHttpWebApi({ fetchImpl: async () => response(403, {}) })
  const r403 = await api403.getWeek('c')
  assert.equal(r403.ok, false)
  assert.equal(r403.error.kind, 'http')
  assert.equal(r403.error.status, 403)
  assert.match(r403.error.message, /权限/)
})

test('网络断开 → unknown/network，5xx → unknown/server', async () => {
  const apiNet = createHttpWebApi({
    fetchImpl: async () => {
      throw new TypeError('Failed to fetch')
    },
  })
  const rNet = await apiNet.saveWeek('t', { request_id: makeIdGenerator()(), expected_version: 1, content: makeInitialContent() })
  assert.equal(rNet.ok, false)
  assert.equal(rNet.error.kind, 'unknown')
  assert.equal(rNet.error.reason, 'network')

  const api500 = createHttpWebApi({ fetchImpl: async () => response(500, { detail: '内部错误' }) })
  const r500 = await api500.confirmWeek('t', { request_id: makeIdGenerator()(), expected_version: 1 })
  assert.equal(r500.ok, false)
  assert.equal(r500.error.kind, 'unknown')
  assert.equal(r500.error.reason, 'server')
  assert.equal(r500.error.message, '内部错误')
})

test('请求超时 → abort 并返回 unknown/timeout', async () => {
  const api = createHttpWebApi({
    timeoutMs: 10,
    fetchImpl: (url, init) =>
      new Promise((resolve, reject) => {
        init.signal.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')))
      }),
  })
  const res = await api.getWeek('t')
  assert.equal(res.ok, false)
  assert.equal(res.error.kind, 'unknown')
  assert.equal(res.error.reason, 'timeout')
})

test('2xx 但响应格式异常 → unknown/malformed', async () => {
  const apiText = createHttpWebApi({ fetchImpl: async () => response(200, 'not json') })
  const r1 = await apiText.saveWeek('t', { request_id: makeIdGenerator()(), expected_version: 1, content: makeInitialContent() })
  assert.equal(r1.ok, false)
  assert.equal(r1.error.kind, 'unknown')
  assert.equal(r1.error.reason, 'malformed')

  const apiShape = createHttpWebApi({ fetchImpl: async () => response(200, { version: 'x' }) })
  const r2 = await apiShape.getWeek('t')
  assert.equal(r2.ok, false)
  assert.equal(r2.error.kind, 'unknown')
  assert.equal(r2.error.reason, 'malformed')

  const apiSession = createHttpWebApi({ fetchImpl: async () => response(200, { token: '', teacher: 'a', name: '林老师' }) })
  const r3 = await apiSession.createSession('a')
  assert.equal(r3.ok, false)
  assert.equal(r3.error.reason, 'malformed')
})

test('配置 baseUrl 可替换且去掉末尾斜杠', async () => {
  const { calls, fetchImpl } = capture(response(200, session()))
  const api = createHttpWebApi({ baseUrl: 'http://127.0.0.1:8018/api/web/', fetchImpl })
  await api.createSession('b')
  assert.equal(calls[0].url, 'http://127.0.0.1:8018/api/web/session')
  assert.equal(JSON.parse(calls[0].init.body).teacher, 'b')
})

test('已收到响应头但响应体挂起：超时覆盖响应体读取并返回 unknown/timeout', async () => {
  let aborted = false
  const api = createHttpWebApi({
    timeoutMs: 12,
    fetchImpl: (url, init) => {
      init.signal.addEventListener('abort', () => {
        aborted = true
      })
      return Promise.resolve({
        ok: true,
        status: 200,
        text: () =>
          new Promise((resolve, reject) => {
            init.signal.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')), {
              once: true,
            })
          }),
      })
    },
  })
  const res = await api.saveWeek('t', {
    request_id: makeIdGenerator()(),
    expected_version: 1,
    content: makeInitialContent(),
  })
  assert.equal(aborted, true)
  assert.equal(res.ok, false)
  assert.equal(res.error.kind, 'unknown')
  assert.equal(res.error.reason, 'timeout')
})

test('响应体挂起且不响应 abort 信号时，仍能按时返回 unknown/timeout', async () => {
  const api = createHttpWebApi({
    timeoutMs: 12,
    fetchImpl: async () => ({
      ok: true,
      status: 200,
      // 模拟忽略 abort 信号、永不 resolve 的响应体
      text: () => new Promise(() => {}),
    }),
  })
  const started = Date.now()
  const res = await api.confirmWeek('t', { request_id: makeIdGenerator()(), expected_version: 1 })
  assert.ok(Date.now() - started < 1000)
  assert.equal(res.ok, false)
  assert.equal(res.error.kind, 'unknown')
  assert.equal(res.error.reason, 'timeout')
})

test('响应体读取中断（未超时）返回 unknown/network；4xx 响应体读取失败仍为确定失败', async () => {
  const apiNet = createHttpWebApi({
    timeoutMs: 200,
    fetchImpl: async () => ({
      ok: true,
      status: 200,
      text: async () => {
        throw new TypeError('stream interrupted')
      },
    }),
  })
  const resNet = await apiNet.getWeek('t')
  assert.equal(resNet.ok, false)
  assert.equal(resNet.error.kind, 'unknown')
  assert.equal(resNet.error.reason, 'network')

  const api409 = createHttpWebApi({
    timeoutMs: 200,
    fetchImpl: async () => ({
      ok: false,
      status: 409,
      text: async () => {
        throw new Error('body unavailable')
      },
    }),
  })
  const res409 = await api409.saveWeek('t', {
    request_id: makeIdGenerator()(),
    expected_version: 1,
    content: makeInitialContent(),
  })
  assert.equal(res409.ok, false)
  assert.equal(res409.error.kind, 'http')
  assert.equal(res409.error.status, 409)
  assert.match(res409.error.message, /冲突/)
})
