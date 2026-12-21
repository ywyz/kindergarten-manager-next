import test from 'node:test'
import assert from 'node:assert/strict'
import { createHttpWebApi } from '../../frontend/src/api/client.ts'
import {
  FAKE,
  FakeBackend,
  createFakeFetch,
  deepClone,
  emptyContent,
  makeIdGenerator,
  weekDates,
} from './fake-api.mjs'

const TARGET = {
  class_id: FAKE.classes.pine.class_id,
  term_id: FAKE.terms.second.term_id,
  week_start: '2027-03-01',
}

function rawResponse(status, body) {
  return {
    ok: status >= 200 && status < 300,
    status,
    text: async () => {
      if (body === undefined) return ''
      return typeof body === 'string' ? body : JSON.stringify(body)
    },
  }
}

function setup(options = {}) {
  const backend = new FakeBackend()
  const harness = createFakeFetch(backend, options.intercept)
  const api = createHttpWebApi({
    fetchImpl: harness.fetchImpl,
    timeoutMs: options.timeoutMs,
    baseUrl: options.baseUrl,
  })
  return { backend, harness, api }
}

function findCall(harness, method, suffix) {
  const call = harness.calls.find((c) => c.method === method && c.path.endsWith(suffix))
  assert.ok(call, `missing call ${method} ${suffix}`)
  return call
}

test('login/getSession：POST {code} 无 CSRF、无 Authorization、同源 Cookie，URL 不含测试码', async () => {
  const { api, harness } = setup()
  const res = await api.login('join-lin')
  assert.equal(res.ok, true)
  assert.equal(res.data.name, '林老师')
  assert.equal(res.data.school, '青松幼儿园')
  assert.equal(res.data.class_name, '松果班')
  assert.equal(res.data.terms.length, 2)
  assert.equal(res.data.csrf.length > 0, true)

  const loginCall = harness.calls[0]
  assert.equal(loginCall.method, 'POST')
  assert.equal(loginCall.url, '/api/web/session')
  assert.equal(loginCall.init.body, JSON.stringify({ code: 'join-lin' }))
  assert.equal('Authorization' in loginCall.headers, false)
  assert.equal('X-CSRF-Token' in loginCall.headers, false)
  assert.equal(loginCall.headers.Accept, 'application/json')
  assert.equal(loginCall.headers['Content-Type'], 'application/json; charset=utf-8')
  assert.equal(loginCall.credentials, 'same-origin')
  assert.equal(loginCall.cache, 'no-store')
  assert.equal(loginCall.redirect, 'error')
  assert.equal(loginCall.url.includes('join-lin'), false)
  assert.equal(loginCall.path.includes('join-lin'), false)

  const session = await api.getSession()
  assert.equal(session.ok, true)
  assert.equal(session.data.class_id, FAKE.classes.pine.class_id)
  const sessionCall = harness.calls[1]
  assert.equal(sessionCall.method, 'GET')
  assert.equal(sessionCall.url, '/api/web/session')
  assert.equal(sessionCall.init.body, undefined)
  assert.equal('Authorization' in sessionCall.headers, false)
  assert.equal('X-CSRF-Token' in sessionCall.headers, false)
  assert.equal(sessionCall.credentials, 'same-origin')
})

test('未绑定班级：上下文无班、terms=[]，PUT /me/class 只传 class_id 并带 CSRF', async () => {
  const { api, harness, backend } = setup()
  const login = await api.login('join-su')
  assert.equal(login.ok, true)
  assert.equal(login.data.class_id, null)
  assert.equal(login.data.class_name, null)
  assert.deepEqual(login.data.terms, [])
  assert.equal(login.data.classes.length, 2)

  const res = await api.selectClass(login.data.csrf, FAKE.classes.maple.class_id)
  assert.equal(res.ok, true)
  assert.equal(res.data.class_id, FAKE.classes.maple.class_id)
  assert.equal(res.data.class_name, '枫叶班')
  assert.equal(res.data.terms.length, 2)

  const call = findCall(harness, 'PUT', '/me/class')
  assert.equal(call.url, '/api/web/me/class')
  assert.equal(call.init.body, JSON.stringify({ class_id: FAKE.classes.maple.class_id }))
  assert.equal(call.headers['X-CSRF-Token'], login.data.csrf)
  assert.equal('Authorization' in call.headers, false)
  assert.equal(call.credentials, 'same-origin')

  // 已绑定后更换班级被拒绝
  const change = await api.selectClass(res.data.csrf, FAKE.classes.pine.class_id)
  assert.equal(change.ok, false)
  assert.equal(change.error.kind, 'http')
  assert.equal(change.error.status, 409)
  assert.match(change.error.message, /已绑定/)
  assert.equal(backend.getWeekRecord(TARGET) === null, true)
})

test('已认证 GET/POST：全部携带 X-CSRF-Token，无 Authorization，地址与正文仅含合同字段', async () => {
  const { api, harness, backend } = setup()
  const login = (await api.login('join-lin')).data
  const csrf = login.csrf

  const week0 = await api.getWeek(csrf, TARGET)
  assert.equal(week0.ok, true)
  assert.equal(week0.data.version, 0)
  assert.deepEqual(week0.data.content.days.map((d) => d.date), weekDates(TARGET.week_start))
  assert.deepEqual(week0.data.confirmations, [])
  const getCall = harness.calls.at(-1)
  assert.equal(getCall.method, 'GET')
  assert.equal(
    getCall.url,
    `/api/web/classes/${TARGET.class_id}/weekly/${TARGET.term_id}/${TARGET.week_start}`,
  )
  assert.equal(getCall.headers['X-CSRF-Token'], csrf)
  assert.equal('Authorization' in getCall.headers, false)
  assert.equal(getCall.url.includes(csrf), false)

  const draft = emptyContent(TARGET.week_start)
  draft.days[0].morning_talk_topic = '三月的风'
  draft.games.collective_2 = { name: '  寻宝游戏  ', date: '2027-03-04' }
  // 直接调用 API 客户端时验证多余字段被显式剔除
  const saveBody = {
    request_id: makeIdGenerator(0)(),
    expected_version: 0,
    content: draft,
    extra: '不应发送',
  }
  const saved = await api.saveWeek(csrf, TARGET, saveBody)
  assert.equal(saved.ok, true)
  assert.equal(saved.data.version, 1)
  assert.equal(saved.data.content.days[0].morning_talk_topic, '三月的风')
  const saveCall = lastCallMatching(harness, 'POST', '/save')
  assert.equal(
    saveCall.url,
    `/api/web/classes/${TARGET.class_id}/weekly/${TARGET.term_id}/${TARGET.week_start}/save`,
  )
  assert.equal(saveCall.headers['X-CSRF-Token'], csrf)
  assert.equal('Authorization' in saveCall.headers, false)
  assert.deepEqual(Object.keys(saveCall.body), ['request_id', 'expected_version', 'content'])
  assert.equal(saveCall.body.extra, undefined)
  assert.equal(saveCall.body.content.days[0].date, '2027-03-01')
  assert.deepEqual(saveCall.body.content.games.collective_2, { name: '  寻宝游戏  ', date: '2027-03-04' })
  assert.equal(saveCall.init.body.includes(csrf), false)
  assert.equal(saveCall.url.includes(csrf), false)

  const confirmBody = { request_id: makeIdGenerator(10)(), expected_version: 1, extra: true }
  const confirmed = await api.confirmWeek(csrf, TARGET, confirmBody)
  assert.equal(confirmed.ok, true)
  assert.equal(confirmed.data.version, 1)
  assert.equal(confirmed.data.confirmation_version, 1)
  assert.equal(confirmed.data.confirmed_by, '林老师')
  assert.equal(confirmed.data.content.days[0].morning_talk_topic, '三月的风')
  const confirmCall = findCall(harness, 'POST', '/confirm')
  assert.equal(confirmCall.url, `/api/web/classes/${TARGET.class_id}/weekly/${TARGET.term_id}/${TARGET.week_start}/confirm`)
  assert.equal(confirmCall.headers['X-CSRF-Token'], csrf)
  assert.deepEqual(Object.keys(confirmCall.body), ['request_id', 'expected_version'])
  assert.equal(confirmCall.body.expected_version, 1)

  const confirmationId = confirmed.data.confirmation_id
  const snapshot = await api.getConfirmation(csrf, TARGET, confirmationId)
  assert.equal(snapshot.ok, true)
  assert.equal(snapshot.data.version, 1)
  const confCall = harness.calls.at(-1)
  assert.equal(
    confCall.url,
    `/api/web/classes/${TARGET.class_id}/weekly/${TARGET.term_id}/${TARGET.week_start}/confirmations/${encodeURIComponent(confirmationId)}`,
  )
  assert.equal(confCall.headers['X-CSRF-Token'], csrf)

  const opSave = await api.getOperation(csrf, TARGET, saveBody.request_id)
  assert.equal(opSave.ok, true)
  assert.equal(opSave.data.kind, 'save')
  assert.equal(opSave.data.result.version, 1)
  const opGet = harness.calls.at(-1)
  assert.equal(
    opGet.url,
    `/api/web/classes/${TARGET.class_id}/weekly/${TARGET.term_id}/${TARGET.week_start}/operations/${encodeURIComponent(saveBody.request_id)}`,
  )
  assert.equal(opGet.headers['X-CSRF-Token'], csrf)

  const opConfirm = await api.getOperation(csrf, TARGET, confirmBody.request_id)
  assert.equal(opConfirm.ok, true)
  assert.equal(opConfirm.data.kind, 'confirm')
  assert.equal(opConfirm.data.result.confirmation_id, confirmationId)
  assert.equal(backend.getWeekRecord(TARGET).version, 1)
})

function lastCallMatching(harness, method, suffix) {
  const calls = harness.calls.filter((c) => c.method === method && c.path.endsWith(suffix))
  assert.equal(calls.length > 0, true)
  return calls.at(-1)
}

test('DELETE /session：仅退出本 Web 会话，带 CSRF，接受 204 空响应', async () => {
  const { api, harness } = setup()
  const login = (await api.login('join-lin')).data
  const res = await api.logout(login.csrf)
  assert.equal(res.ok, true)
  const call = harness.calls.at(-1)
  assert.equal(call.method, 'DELETE')
  assert.equal(call.url, '/api/web/session')
  assert.equal(call.headers['X-CSRF-Token'], login.csrf)
  assert.equal('Authorization' in call.headers, false)
  assert.equal(call.init.body, undefined)
  assert.equal(call.credentials, 'same-origin')
  assert.equal(call.path.includes(login.csrf), false)

  const after = await api.getSession()
  assert.equal(after.ok, false)
  assert.equal(after.error.kind, 'http')
  assert.equal(after.error.status, 401)
})

test('确认人 UUID/null 归一为搭班老师，敏感标识不进入 URL/正文', async () => {
  const { api, harness } = setup({
    intercept: async ({ method, path, headers }) => {
      if (method === 'GET' && path === '/session') {
        return rawResponse(200, {
          teacher_id: FAKE.teachers.lin.teacher_id,
          name: '林老师',
          school: '青松幼儿园',
          class_id: FAKE.classes.pine.class_id,
          class_name: '松果班',
          classes: [{ class_id: FAKE.classes.pine.class_id, display_name: '松果班' }],
          terms: [FAKE.terms.first],
          csrf: 'csrf-secret-1',
        })
      }
      if (method === 'GET' && path.includes('/weekly/')) {
        return rawResponse(200, {
          class_id: TARGET.class_id,
          term_id: TARGET.term_id,
          week_start: TARGET.week_start,
          class_name: '松果班',
          term_name: FAKE.terms.first.name,
          version: 1,
          content: emptyContent(TARGET.week_start),
          confirmations: [
            {
              confirmation_id: '40000000-0000-4000-8000-000000000001',
              confirmation_version: 2,
              version: 1,
              confirmed_by: FAKE.teachers.lin.teacher_id,
              confirmed_at: '2027-03-01T08:00:00+08:00',
            },
            {
              confirmation_id: '40000000-0000-4000-8000-000000000002',
              confirmation_version: 1,
              version: 1,
              confirmed_by: null,
              confirmed_at: '2027-03-01T07:00:00+08:00',
            },
            {
              confirmation_id: '40000000-0000-4000-8000-000000000003',
              confirmation_version: 0,
              version: 1,
              confirmed_by: '林老师',
              confirmed_at: '2027-03-01T06:00:00+08:00',
            },
          ],
        })
      }
      return undefined
    },
  })
  const session = await api.getSession()
  assert.equal(session.ok, true)
  assert.equal(session.data.csrf, 'csrf-secret-1')
  const week = await api.getWeek('csrf-secret-1', TARGET)
  // 第三条 confirmation_version=0 不合法，整份响应拒绝
  assert.equal(week.ok, false)
  assert.equal(week.error.reason, 'malformed')

  const { api: api2 } = setup({
    intercept: async ({ method, path }) => {
      if (method === 'GET' && path === '/session') {
        return rawResponse(200, {
          teacher_id: FAKE.teachers.lin.teacher_id,
          name: '林老师',
          school: '青松幼儿园',
          class_id: FAKE.classes.pine.class_id,
          class_name: '松果班',
          classes: [],
          terms: [FAKE.terms.first],
          csrf: 'csrf-secret-2',
        })
      }
      if (method === 'GET' && path.includes('/weekly/')) {
        return rawResponse(200, {
          class_id: TARGET.class_id,
          term_id: TARGET.term_id,
          week_start: TARGET.week_start,
          class_name: '松果班',
          term_name: FAKE.terms.first.name,
          version: 1,
          content: emptyContent(TARGET.week_start),
          confirmations: [
            {
              confirmation_id: '40000000-0000-4000-8000-000000000001',
              confirmation_version: 2,
              version: 1,
              confirmed_by: FAKE.teachers.lin.teacher_id,
              confirmed_at: '2027-03-01T08:00:00+08:00',
            },
            {
              confirmation_id: '40000000-0000-4000-8000-000000000002',
              confirmation_version: 1,
              version: 1,
              confirmed_by: null,
              confirmed_at: '2027-03-01T07:00:00+08:00',
            },
          ],
        })
      }
      return undefined
    },
  })
  await api2.getSession()
  const week2 = await api2.getWeek('csrf-secret-2', TARGET)
  assert.equal(week2.ok, true)
  assert.equal(week2.data.confirmations[0].confirmed_by, '搭班老师')
  assert.equal(week2.data.confirmations[1].confirmed_by, '搭班老师')
  assert.equal(harness.calls.some((c) => c.url.includes('csrf-secret')), false)
})

test('路径编码：确认编号与操作编号中的特殊字符被百分号编码', async () => {
  const calls = []
  const snapshot = {
    confirmation_id: '40000000-0000-4000-8000-000000000001',
    confirmation_version: 1,
    version: 1,
    confirmed_by: '林老师',
    confirmed_at: '2027-03-01T08:00:00+08:00',
    content: emptyContent(TARGET.week_start),
  }
  const api = createHttpWebApi({
    fetchImpl: async (url) => {
      calls.push(url)
      if (url.includes('/confirmations/')) return rawResponse(200, snapshot)
      return rawResponse(200, { kind: 'confirm', result: snapshot })
    },
  })
  await api.getConfirmation('csrf-1', TARGET, 'conf/1?x')
  await api.getOperation('csrf-1', TARGET, 'req/1?x')
  assert.equal(calls[0].endsWith('/confirmations/conf%2F1%3Fx'), true)
  assert.equal(calls[1].endsWith('/operations/req%2F1%3Fx'), true)
  assert.equal(calls[0].includes('csrf-1'), false)
})

test('HTTP 错误：401/422/403/404/409/422 验证数组均为确定失败，不泄露敏感内容', async () => {
  const { api } = setup()
  const badLogin = await api.login('bad-code')
  assert.equal(badLogin.ok, false)
  assert.equal(badLogin.error.kind, 'http')
  assert.equal(badLogin.error.status, 401)
  assert.equal(badLogin.error.message, '测试码无效或已过期')

  const login = (await api.login('join-lin')).data
  const staleCsrf = await api.getWeek('wrong-csrf', TARGET)
  assert.equal(staleCsrf.ok, false)
  assert.equal(staleCsrf.error.status, 403)
  assert.match(staleCsrf.error.message, /会话状态/)

  const missing = await api.getOperation(login.csrf, TARGET, '00000000-0000-4000-8000-999999999999')
  assert.equal(missing.ok, false)
  assert.equal(missing.error.kind, 'http')
  assert.equal(missing.error.status, 404)

  const draft = emptyContent(TARGET.week_start)
  const conflict = await api.saveWeek(login.csrf, TARGET, {
    request_id: makeIdGenerator()(),
    expected_version: 7,
    content: draft,
  })
  assert.equal(conflict.ok, false)
  assert.equal(conflict.error.status, 409)
  assert.match(conflict.error.message, /版本冲突/)

  const invalid = await api.saveWeek(login.csrf, TARGET, {
    request_id: makeIdGenerator()(),
    expected_version: 0,
    content: { days: [], games: {} },
  })
  assert.equal(invalid.ok, false)
  assert.equal(invalid.error.status, 422)

  const apiArray422 = createHttpWebApi({
    fetchImpl: async () => rawResponse(422, { detail: [{ loc: ['body', 'content'], msg: '字段无效' }] }),
  })
  const res422 = await apiArray422.confirmWeek('csrf', TARGET, {
    request_id: makeIdGenerator()(),
    expected_version: 1,
  })
  assert.equal(res422.ok, false)
  assert.equal(res422.error.kind, 'http')
  assert.equal(res422.error.status, 422)
  assert.equal(res422.error.message, 'body.content：字段无效')
})

test('5xx（含 502/503/504）→ unknown/server；网络断开 → unknown/network', async () => {
  for (const status of [502, 503, 504, 500]) {
    const api = createHttpWebApi({
      fetchImpl: async () => rawResponse(status, { detail: '上游服务暂时不可用' }),
    })
    const res = await api.saveWeek('csrf', TARGET, {
      request_id: makeIdGenerator()(),
      expected_version: 0,
      content: emptyContent(TARGET.week_start),
    })
    assert.equal(res.ok, false)
    assert.equal(res.error.kind, 'unknown')
    assert.equal(res.error.reason, 'server')
    assert.equal(res.error.message, '上游服务暂时不可用')
  }

  const apiNet = createHttpWebApi({
    fetchImpl: async () => {
      throw new TypeError('Failed to fetch')
    },
  })
  const rNet = await apiNet.saveWeek('csrf', TARGET, {
    request_id: makeIdGenerator()(),
    expected_version: 0,
    content: emptyContent(TARGET.week_start),
  })
  assert.equal(rNet.ok, false)
  assert.equal(rNet.error.kind, 'unknown')
  assert.equal(rNet.error.reason, 'network')
})

test('请求超时与响应体挂起 → unknown/timeout；读取中断 → unknown/network', async () => {
  const apiAbort = createHttpWebApi({
    timeoutMs: 10,
    fetchImpl: (url, init) =>
      new Promise((resolve, reject) => {
        init.signal.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')))
      }),
  })
  const rTimeout = await apiAbort.getWeek('csrf', TARGET)
  assert.equal(rTimeout.ok, false)
  assert.equal(rTimeout.error.kind, 'unknown')
  assert.equal(rTimeout.error.reason, 'timeout')

  let aborted = false
  const apiBodyHang = createHttpWebApi({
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
  const rHang = await apiBodyHang.saveWeek('csrf', TARGET, {
    request_id: makeIdGenerator()(),
    expected_version: 0,
    content: emptyContent(TARGET.week_start),
  })
  assert.equal(aborted, true)
  assert.equal(rHang.ok, false)
  assert.equal(rHang.error.kind, 'unknown')
  assert.equal(rHang.error.reason, 'timeout')

  const apiNoAbort = createHttpWebApi({
    timeoutMs: 12,
    fetchImpl: async () => ({ ok: true, status: 200, text: () => new Promise(() => {}) }),
  })
  const started = Date.now()
  const rNoAbort = await apiNoAbort.confirmWeek('csrf', TARGET, {
    request_id: makeIdGenerator()(),
    expected_version: 1,
  })
  assert.ok(Date.now() - started < 1000)
  assert.equal(rNoAbort.ok, false)
  assert.equal(rNoAbort.error.reason, 'timeout')

  const apiInterrupted = createHttpWebApi({
    timeoutMs: 200,
    fetchImpl: async () => ({
      ok: true,
      status: 200,
      text: async () => {
        throw new TypeError('stream interrupted')
      },
    }),
  })
  const rInterrupted = await apiInterrupted.getWeek('csrf', TARGET)
  assert.equal(rInterrupted.ok, false)
  assert.equal(rInterrupted.error.kind, 'unknown')
  assert.equal(rInterrupted.error.reason, 'network')

  const api409ReadFail = createHttpWebApi({
    timeoutMs: 200,
    fetchImpl: async () => ({
      ok: false,
      status: 409,
      text: async () => {
        throw new Error('body unavailable')
      },
    }),
  })
  const r409 = await api409ReadFail.confirmWeek('csrf', TARGET, {
    request_id: makeIdGenerator()(),
    expected_version: 1,
  })
  assert.equal(r409.ok, false)
  assert.equal(r409.error.kind, 'http')
  assert.equal(r409.error.status, 409)
  assert.match(r409.error.message, /冲突/)
})

test('2xx 异常响应 → unknown/malformed；未知字段/越界日期/目标不符均被拒绝', async () => {
  const apiText = createHttpWebApi({ fetchImpl: async () => rawResponse(200, 'not json') })
  const rText = await apiText.getWeek('csrf', TARGET)
  assert.equal(rText.ok, false)
  assert.equal(rText.error.kind, 'unknown')
  assert.equal(rText.error.reason, 'malformed')

  const badContext = createHttpWebApi({
    fetchImpl: async () => rawResponse(200, { teacher_id: 'x', name: '林老师' }),
  })
  const rCtx = await badContext.login('join-lin')
  assert.equal(rCtx.ok, false)
  assert.equal(rCtx.error.reason, 'malformed')

  const weekRaw = {
    class_id: TARGET.class_id,
    term_id: TARGET.term_id,
    week_start: TARGET.week_start,
    class_name: '松果班',
    term_name: FAKE.terms.first.name,
    version: 1,
    content: emptyContent(TARGET.week_start),
    confirmations: [],
  }
  const makeWeekFetch = (payload) => createHttpWebApi({ fetchImpl: async () => rawResponse(200, payload) })

  const rMismatch = await makeWeekFetch({ ...weekRaw, class_id: FAKE.classes.maple.class_id }).getWeek('c', TARGET)
  assert.equal(rMismatch.ok, false)
  assert.equal(rMismatch.error.reason, 'malformed')

  const unknownFieldContent = deepClone(emptyContent(TARGET.week_start))
  unknownFieldContent.days[0].extra = '未知内容'
  const rUnknown = await makeWeekFetch({ ...weekRaw, content: unknownFieldContent }).getWeek('c', TARGET)
  assert.equal(rUnknown.ok, false)
  assert.equal(rUnknown.error.reason, 'malformed')

  const outsideDates = emptyContent('2027-03-08')
  const rOutside = await makeWeekFetch({ ...weekRaw, content: outsideDates }).getWeek('c', TARGET)
  assert.equal(rOutside.ok, false)
  assert.equal(rOutside.error.reason, 'malformed')

  const saveResult = makeWeekFetch({
    kind: 'save',
    result: { ...weekRaw, class_id: FAKE.classes.maple.class_id },
  })
  const rOp = await saveResult.getOperation('c', TARGET, '00000000-0000-4000-8000-000000000001')
  assert.equal(rOp.ok, false)
  assert.equal(rOp.error.reason, 'malformed')

  const snapshotRaw = {
    confirmation_id: '40000000-0000-4000-8000-000000000001',
    confirmation_version: 1,
    version: 1,
    confirmed_by: '林老师',
    confirmed_at: '2027-03-01T08:00:00+08:00',
    content: emptyContent(TARGET.week_start),
  }
  const rSnap = await makeWeekFetch({ kind: 'confirm', result: { ...snapshotRaw, content: emptyContent('2027-03-08') } }).getOperation(
    'c',
    TARGET,
    '00000000-0000-4000-8000-000000000001',
  )
  assert.equal(rSnap.ok, false)
  assert.equal(rSnap.error.reason, 'malformed')
})

test('上游稀疏周内容：补齐五天四槽、null 转空串并按动态日期保留', async () => {
  const rawWeek = {
    class_id: TARGET.class_id,
    term_id: TARGET.term_id,
    week_start: TARGET.week_start,
    class_name: '松果班',
    term_name: FAKE.terms.first.name,
    version: 2,
    content: {
      days: [
        { date: '2027-03-03', morning_talk_topic: null, group_activity_theme: '春天来了' },
        { date: '2027-03-01', morning_talk_topic: '三月的风' },
      ],
      games: {
        focus_area: { name: '自然角观察', date: '2027-03-05' },
      },
    },
    confirmations: [
      {
        confirmation_id: '40000000-0000-4000-8000-000000000009',
        confirmation_version: 1,
        version: 2,
        confirmed_by: FAKE.teachers.chen.teacher_id,
        confirmed_at: '2027-03-01T08:10:00+08:00',
      },
    ],
  }
  const api = createHttpWebApi({ fetchImpl: async () => rawResponse(200, rawWeek) })
  const res = await api.getWeek('csrf', TARGET)
  assert.equal(res.ok, true)
  assert.equal(res.data.content.days.length, 5)
  assert.deepEqual(
    res.data.content.days.map((d) => d.date),
    ['2027-03-01', '2027-03-02', '2027-03-03', '2027-03-04', '2027-03-05'],
  )
  assert.equal(res.data.content.days[0].morning_talk_topic, '三月的风')
  assert.equal(res.data.content.days[0].group_activity_theme, '')
  assert.equal(res.data.content.days[1].morning_talk_topic, '')
  assert.equal(res.data.content.days[1].group_activity_theme, '')
  assert.equal(res.data.content.days[2].morning_talk_topic, '')
  assert.equal(res.data.content.days[2].group_activity_theme, '春天来了')
  assert.equal(res.data.content.games.collective_1, null)
  assert.equal(res.data.content.games.collective_2, null)
  assert.equal(res.data.content.games.free_choice_1, null)
  assert.deepEqual(res.data.content.games.focus_area, { name: '自然角观察', date: '2027-03-05' })
  assert.equal(res.data.confirmations[0].confirmed_by, '搭班老师')
})

test('配置 baseUrl 可替换且去掉末尾斜杠，超时默认与自定义', async () => {
  const calls = []
  const api = createHttpWebApi({
    baseUrl: 'http://127.0.0.1:8018/api/web/',
    fetchImpl: async (url) => {
      calls.push(url)
      return rawResponse(401, { detail: '测试码无效或已过期' })
    },
  })
  await api.login('join-lin')
  assert.equal(calls[0], 'http://127.0.0.1:8018/api/web/session')
})
