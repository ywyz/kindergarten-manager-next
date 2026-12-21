import test from 'node:test'
import assert from 'node:assert/strict'
import { createPlanController } from '../../frontend/src/core/controller.ts'
import {
  canEditContent,
  canSaveNow,
  createInitialState,
  hasUnsavedRisk,
  isDirty,
} from '../../frontend/src/core/state.ts'
import {
  FAKE,
  FakeBackend,
  createFakeBrowser,
  deferred,
  makeIdGenerator,
  unknownError,
} from './fake-api.mjs'

const TERM1 = FAKE.terms.first.term_id
const TERM2 = FAKE.terms.second.term_id
const WEEK = '2026-12-21'
const tick = () => new Promise((resolve) => setTimeout(resolve, 0))

function makeClient(backend, options = {}) {
  const { api, browser } = createFakeBrowser(backend)
  const mode = options.mode ?? 'edit'
  const state = createInitialState(mode)
  const controller = createPlanController({
    state,
    api,
    initialMode: mode,
    newId: options.newId ?? makeIdGenerator(options.idPrefix ?? 0),
    today: () => options.today ?? WEEK,
  })
  return { api, browser, state, controller }
}

test('退出等待服务确认：遮住旧内容并禁止登录，确认后才清空并允许重登', async () => {
  const backend = new FakeBackend()
  const client = makeClient(backend)
  const { api, state, controller, browser } = client
  await controller.login('join-lin')
  controller.editDayField(0, 'morning_talk_topic', '退出前修改')

  const realLogout = api.logout.bind(api)
  const realLogin = api.login.bind(api)
  const gate = deferred()
  let logoutCalls = 0
  let loginCalls = 0
  api.logout = async (csrf) => {
    logoutCalls += 1
    await gate.promise
    return realLogout(csrf)
  }
  api.login = async (code) => {
    loginCalls += 1
    return realLogin(code)
  }

  const loggingOut = controller.logout(true)
  await Promise.resolve()
  assert.equal(state.logoutState, 'pending')
  assert.equal(state.logoutError, null)
  assert.equal(logoutCalls, 1)
  assert.ok(state.context)
  assert.equal(state.draft.days[0].morning_talk_topic, '退出前修改')
  assert.equal(canEditContent(state), false)
  assert.equal(canSaveNow(state), false)
  assert.equal(hasUnsavedRisk(state), true)

  // 在途期间不允许重新登录、重复退出或改发请求
  await controller.login('join-chen')
  assert.equal(loginCalls, 0)
  assert.equal(state.context.name, '林老师')
  await controller.retryLogout()
  await controller.logout(true)
  assert.equal(logoutCalls, 1)
  assert.equal(backend.getSession(browser).ok, true)

  gate.resolve()
  await loggingOut
  assert.equal(state.logoutState, 'idle')
  assert.equal(state.logoutError, null)
  assert.equal(state.context, null)
  assert.equal(state.week, null)
  assert.equal(state.draft, null)
  assert.equal(state.stash, null)
  assert.match(state.loginNotice, /已退出登录/)
  assert.equal(hasUnsavedRisk(state), false)
  assert.equal(backend.getSession(browser).ok, false)

  await controller.login('join-lin')
  assert.ok(state.context)
  assert.equal(state.week.version, 0)
  assert.equal(state.draft.days[0].morning_talk_topic, '')
  assert.equal(state.loginNotice, null)
})

test('退出失败未确认：明确警告本机可能仍登录、旧内容保持隐藏、禁止登录，重试成功后才退出', async () => {
  const backend = new FakeBackend()
  const client = makeClient(backend)
  const { api, state, controller, browser } = client
  await controller.login('join-lin')
  controller.editDayField(0, 'morning_talk_topic', '失败时保留')

  const realLogout = api.logout.bind(api)
  const realLogin = api.login.bind(api)
  let offline = true
  let logoutCalls = 0
  let loginCalls = 0
  api.logout = async (csrf) => {
    logoutCalls += 1
    if (offline) return unknownError('network', '网络连接失败或已中断，未收到服务响应。')
    return realLogout(csrf)
  }
  api.login = async (code) => {
    loginCalls += 1
    return realLogin(code)
  }

  await controller.logout(true)
  assert.equal(logoutCalls, 1)
  assert.equal(state.logoutState, 'failed')
  assert.equal(state.logoutError, '网络连接失败或已中断，未收到服务响应。')
  // 状态仍保留旧内容供重试，但界面按 logoutState 隐藏且不可编辑
  assert.ok(state.context)
  assert.equal(state.draft.days[0].morning_talk_topic, '失败时保留')
  assert.equal(canEditContent(state), false)
  assert.equal(canSaveNow(state), false)
  assert.equal(hasUnsavedRisk(state), true)
  assert.equal(state.loginNotice, null)
  assert.equal(backend.getSession(browser).ok, true)

  // 未确认前禁止登录与普通退出；重查按钮用 retryLogout
  await controller.login('join-lin')
  assert.equal(loginCalls, 0)
  assert.equal(state.context.name, '林老师')
  await controller.logout()
  assert.equal(logoutCalls, 1)
  assert.equal(state.logoutState, 'failed')

  offline = false
  await controller.retryLogout()
  assert.equal(logoutCalls, 2)
  assert.equal(state.logoutState, 'idle')
  assert.equal(state.logoutError, null)
  assert.equal(state.context, null)
  assert.equal(state.draft, null)
  assert.match(state.loginNotice, /已退出登录/)
  assert.equal(backend.getSession(browser).ok, false)
  await controller.login('join-lin')
  assert.ok(state.context)
})

test('退出超时或 5xx 同样视为未确认失败，保留重试入口', async () => {
  const backend = new FakeBackend()
  const client = makeClient(backend)
  await client.controller.login('join-lin')
  const realLogout = client.api.logout.bind(client.api)
  client.api.logout = async () => unknownError('timeout', '请求超时，未收到服务响应。')
  await client.controller.logout(true)
  assert.equal(client.state.logoutState, 'failed')
  assert.equal(client.state.logoutError, '请求超时，未收到服务响应。')
  assert.ok(client.state.context)
  assert.equal(client.state.logoutState === 'failed', true)

  client.api.logout = async () => ({ ok: false, error: { kind: 'unknown', reason: 'server', message: '服务暂时不可用，操作结果未知。' } })
  await client.controller.retryLogout()
  assert.equal(client.state.logoutState, 'failed')
  assert.equal(client.state.logoutError, '服务暂时不可用，操作结果未知。')

  client.api.logout = realLogout
  await client.controller.retryLogout()
  assert.equal(client.state.logoutState, 'idle')
  assert.equal(client.state.context, null)
})

test('退出返回 401 视为会话已失效并完成退出；返回 403 只关闭旧页面，不注销新身份也不串用草稿', async () => {
  // 401
  const backend1 = new FakeBackend()
  const c1 = makeClient(backend1)
  await c1.controller.login('join-lin')
  c1.api.logout = async () => ({
    ok: false,
    error: { kind: 'http', status: 401, message: '会话无效或已过期' },
  })
  await c1.controller.logout()
  assert.equal(c1.state.logoutState, 'idle')
  assert.equal(c1.state.context, null)
  assert.match(c1.state.loginNotice, /失效/)
  await c1.controller.login('join-lin')
  assert.ok(c1.state.context)

  // 403：同一浏览器另一标签已登录陈老师
  const backend = new FakeBackend()
  const client = makeClient(backend)
  await client.controller.login('join-lin')
  client.controller.editDayField(0, 'morning_talk_topic', '旧身份草稿')
  const other = await client.api.login('join-chen')
  assert.equal(other.ok, true)
  assert.equal(other.data.name, '陈老师')

  await client.controller.logout(true)
  assert.equal(client.state.logoutState, 'idle')
  assert.equal(client.state.logoutError, null)
  assert.equal(client.state.context, null)
  assert.equal(client.state.draft, null)
  assert.equal(client.state.week, null)
  assert.equal(client.state.stash, null)
  assert.match(client.state.loginNotice, /未注销其他页面/)
  // 新身份会话仍有效
  const session = backend.getSession(client.browser)
  assert.equal(session.ok, true)
  assert.equal(session.data.name, '陈老师')

  // 旧页面未保存草稿不随重新登录带入
  await client.controller.login('join-lin')
  assert.equal(client.state.context.name, '林老师')
  assert.equal(client.state.week.version, 0)
  assert.equal(client.state.draft.days[0].morning_talk_topic, '')
  assert.equal(isDirty(client.state), false)
})

test('BFCache 恢复核实会话：同一会话保留草稿，核验期间隐藏并禁止操作，失败可重试', async () => {
  const backend = new FakeBackend()
  const client = makeClient(backend)
  const { api, state, controller } = client
  await controller.login('join-lin')
  controller.editDayField(0, 'morning_talk_topic', 'BFCache 草稿')

  const realGetSession = api.getSession.bind(api)
  const gate = deferred()
  let sessionCalls = 0
  api.getSession = async () => {
    sessionCalls += 1
    await gate.promise
    return realGetSession()
  }

  const revalidating = controller.revalidateSession()
  await Promise.resolve()
  assert.equal(sessionCalls, 1)
  assert.equal(state.revalidating, true)
  assert.equal(state.revalidateError, null)
  assert.equal(canEditContent(state), false)
  assert.equal(canSaveNow(state), false)
  assert.equal(hasUnsavedRisk(state), true)
  assert.equal(await controller.switchTarget(TERM2, '2027-02-22'), false)
  await controller.save()
  assert.equal(state.pending, null)
  assert.equal(state.notice, null)

  gate.resolve()
  await revalidating
  assert.equal(state.revalidating, false)
  assert.equal(state.revalidateError, null)
  assert.equal(state.context.name, '林老师')
  assert.equal(state.week.version, 0)
  assert.equal(state.draft.days[0].morning_talk_topic, 'BFCache 草稿')
  assert.equal(isDirty(state), true)
  assert.equal(canEditContent(state), true)

  // 核验网络失败：旧内容隐藏并禁止编辑/登录，重试成功后保留草稿
  let offline = true
  let failureCalls = 0
  api.getSession = async () => {
    failureCalls += 1
    if (offline) return unknownError('network', '网络连接失败或已中断，未收到服务响应。')
    return realGetSession()
  }
  const loginSpyBefore = state.context
  await controller.revalidateSession()
  assert.equal(failureCalls, 1)
  assert.equal(state.revalidating, false)
  assert.equal(state.revalidateError, '网络连接失败或已中断，未收到服务响应。')
  assert.ok(state.context)
  assert.equal(canEditContent(state), false)
  assert.equal(canSaveNow(state), false)
  assert.equal(hasUnsavedRisk(state), true)
  await controller.login('join-chen')
  assert.equal(state.context, loginSpyBefore)
  assert.equal(state.revalidateError, '网络连接失败或已中断，未收到服务响应。')

  offline = false
  await controller.retryRevalidate()
  assert.equal(state.revalidateError, null)
  assert.equal(state.revalidating, false)
  assert.equal(state.context.name, '林老师')
  assert.equal(state.draft.days[0].morning_talk_topic, 'BFCache 草稿')
  assert.equal(canEditContent(state), true)
})

test('BFCache 恢复核实 401：回登录并保留同身份草稿；无会话页面不发起多余核验', async () => {
  const backend = new FakeBackend()
  const client = makeClient(backend)
  await client.controller.login('join-lin')
  client.controller.editDayField(0, 'morning_talk_topic', '恢复保留')
  backend.expireSessions()
  await client.controller.revalidateSession()
  assert.equal(client.state.revalidating, false)
  assert.equal(client.state.revalidateError, null)
  assert.equal(client.state.context, null)
  assert.ok(client.state.stash)
  assert.equal(client.state.stash.draft.days[0].morning_talk_topic, '恢复保留')
  assert.match(client.state.loginNotice, /失效|退出/)
  await client.controller.login('join-lin')
  assert.equal(client.state.draft.days[0].morning_talk_topic, '恢复保留')
  assert.equal(isDirty(client.state), true)

  // 登录页（无 context）恢复不请求会话核验
  const backend2 = new FakeBackend()
  const client2 = makeClient(backend2)
  let calls = 0
  const realGetSession = client2.api.getSession.bind(client2.api)
  client2.api.getSession = async () => {
    calls += 1
    return realGetSession()
  }
  await client2.controller.revalidateSession()
  assert.equal(calls, 0)
  assert.equal(client2.state.revalidating, false)
})

test('BFCache 恢复发现身份已变化：清空旧页面与旧草稿，不注销新会话，重新登录不复用旧稿', async () => {
  const backend = new FakeBackend()
  const client = makeClient(backend)
  await client.controller.login('join-lin')
  client.controller.editDayField(0, 'morning_talk_topic', '旧身份草稿')
  const other = await client.api.login('join-chen')
  assert.equal(other.ok, true)

  await client.controller.revalidateSession()
  assert.equal(client.state.revalidating, false)
  assert.equal(client.state.revalidateError, null)
  assert.equal(client.state.logoutState, 'idle')
  assert.equal(client.state.context, null)
  assert.equal(client.state.week, null)
  assert.equal(client.state.draft, null)
  assert.equal(client.state.stash, null)
  assert.match(client.state.loginNotice, /登录状态已变化/)
  assert.match(client.state.loginNotice, /旧草稿未保留/)
  const session = backend.getSession(client.browser)
  assert.equal(session.ok, true)
  assert.equal(session.data.name, '陈老师')

  await client.controller.login('join-chen')
  assert.equal(client.state.context.name, '陈老师')
  assert.equal(client.state.draft.days[0].morning_talk_topic, '')
  assert.equal(isDirty(client.state), false)
})

test('BFCache 恢复时若退出未确认则重试注销，确认后允许重新登录', async () => {
  const backend = new FakeBackend()
  const client = makeClient(backend)
  await client.controller.login('join-lin')
  const realLogout = client.api.logout.bind(client.api)
  let offline = true
  let calls = 0
  client.api.logout = async (csrf) => {
    calls += 1
    if (offline) return unknownError('network', '网络连接失败或已中断，未收到服务响应。')
    return realLogout(csrf)
  }
  await client.controller.logout()
  assert.equal(client.state.logoutState, 'failed')
  offline = false
  await client.controller.revalidateSession()
  assert.equal(calls, 2)
  assert.equal(client.state.logoutState, 'idle')
  assert.equal(client.state.context, null)
  assert.match(client.state.loginNotice, /已退出登录/)
  assert.equal(backend.getSession(client.browser).ok, false)
})

test('迟到的旧退出响应不影响后续新登录与新会话', async () => {
  const backend = new FakeBackend()
  const client = makeClient(backend)
  const { api, state, controller, browser } = client
  await controller.login('join-lin')
  const realLogout = api.logout.bind(api)
  const firstGate = deferred()
  let calls = 0
  api.logout = async (csrf) => {
    calls += 1
    if (calls === 1) {
      await firstGate.promise
      return { ok: true, data: undefined }
    }
    return realLogout(csrf)
  }
  const firstLogout = controller.logout()
  await Promise.resolve()
  assert.equal(state.logoutState, 'pending')
  // 页面恢复触发重试，使旧的注销尝试过期
  await controller.revalidateSession()
  assert.equal(state.logoutState, 'idle')
  assert.equal(state.context, null)
  assert.equal(calls, 2)
  assert.equal(backend.getSession(browser).ok, false)

  await controller.login('join-chen')
  assert.equal(state.context.name, '陈老师')
  const newCsrf = state.context.csrf

  // 旧退出请求迟到返回，不得改动新会话或新页面状态
  firstGate.resolve()
  await firstLogout
  assert.equal(state.context.name, '陈老师')
  assert.equal(state.context.csrf, newCsrf)
  assert.equal(state.logoutState, 'idle')
  assert.equal(state.loginNotice, null)
  const session = backend.getSession(browser)
  assert.equal(session.ok, true)
  assert.equal(session.data.name, '陈老师')
})

test('启动检查与登录重叠：任一进行中时忽略另一请求与重复提交', async () => {
  const backend = new FakeBackend()
  const client = makeClient(backend)
  const { api, state, controller } = client
  const realGetSession = api.getSession.bind(api)
  const realLogin = api.login.bind(api)
  const bootGate = deferred()
  let bootCalls = 0
  let loginCalls = 0
  api.getSession = async () => {
    bootCalls += 1
    await bootGate.promise
    return realGetSession()
  }
  api.login = async (code) => {
    loginCalls += 1
    return realLogin(code)
  }
  const booting = controller.bootstrap()
  assert.equal(state.bootstrapping, true)
  await controller.login('join-lin')
  assert.equal(loginCalls, 0)
  assert.equal(state.context, null)
  await controller.retryBootstrap()
  assert.equal(bootCalls, 1)
  bootGate.resolve()
  await booting
  assert.equal(state.bootstrapping, false)
  assert.equal(state.context, null)
  assert.equal(loginCalls, 0)
  await controller.login('join-lin')
  assert.equal(loginCalls, 1)
  assert.ok(state.context)

  // 登录请求在途：重复登录与启动检查均被忽略
  const backend2 = new FakeBackend()
  const client2 = makeClient(backend2)
  const loginGate = deferred()
  let loginCalls2 = 0
  let sessionCalls2 = 0
  const realLogin2 = client2.api.login.bind(client2.api)
  const realGetSession2 = client2.api.getSession.bind(client2.api)
  client2.api.login = async (code) => {
    loginCalls2 += 1
    await loginGate.promise
    return realLogin2(code)
  }
  client2.api.getSession = async () => {
    sessionCalls2 += 1
    return realGetSession2()
  }
  const loggingIn = client2.controller.login('join-lin')
  assert.equal(client2.state.loginPending, true)
  await client2.controller.login('join-chen')
  await client2.controller.bootstrap()
  await client2.controller.retryBootstrap()
  assert.equal(loginCalls2, 1)
  assert.equal(sessionCalls2, 0)
  loginGate.resolve()
  await loggingIn
  assert.equal(client2.state.loginPending, false)
  assert.equal(client2.state.context.name, '林老师')

  // 已登录后再次登录被忽略
  await client2.controller.login('join-chen')
  assert.equal(loginCalls2, 1)
  assert.equal(client2.state.context.name, '林老师')
})

test('草稿恢复期间禁止切换学期/周次，恢复后仍停留在原目标周，不串周', async () => {
  const backend = new FakeBackend()
  const client = makeClient(backend)
  const { api, state, controller } = client
  await controller.login('join-lin')
  controller.editDayField(0, 'morning_talk_topic', '恢复期间的输入')

  const realSave = api.saveWeek.bind(api)
  const realGetOp = api.getOperation.bind(api)
  let postCalls = 0
  api.saveWeek = async (csrf, target, body) => {
    postCalls += 1
    realSave(csrf, target, body)
    return unknownError('network')
  }
  api.getOperation = async () => unknownError('network')
  await controller.save()
  assert.equal(postCalls, 1)
  assert.equal(state.pending.phase, 'unknown')

  backend.expireSessions()
  api.getOperation = async (csrf, target, requestId) => realGetOp(csrf, target, requestId)
  await controller.reconcilePending()
  assert.equal(state.context, null)
  assert.ok(state.stash)
  assert.equal(state.stash.pending.kind, 'save')
  assert.equal(state.stash.pending.phase, 'unknown')
  assert.equal(state.stash.draft.days[0].morning_talk_topic, '恢复期间的输入')

  const resumeGate = deferred()
  let resumeOpCalls = 0
  api.getOperation = async (csrf, target, requestId) => {
    resumeOpCalls += 1
    await resumeGate.promise
    return realGetOp(csrf, target, requestId)
  }
  const relogin = controller.login('resume-lin')
  for (let i = 0; i < 30 && resumeOpCalls === 0; i += 1) await Promise.resolve()
  assert.equal(resumeOpCalls, 1)
  assert.equal(state.context?.teacher_id, FAKE.teachers.lin.teacher_id)
  assert.equal(state.loadingWeek, true)
  assert.equal(state.week, null)
  assert.equal(state.selectedTermId, TERM1)
  assert.equal(state.selectedWeekStart, WEEK)
  assert.equal(canEditContent(state), false)

  // 恢复核验尚在进行时，任何切换目标的尝试都被拒绝且不发新周请求
  assert.equal(await controller.switchTarget(TERM2, '2027-02-22'), false)
  assert.equal(await controller.switchTarget(TERM2, '2027-03-01', { discardDraft: true }), false)
  await controller.retryLoad()
  assert.equal(state.selectedTermId, TERM1)
  assert.equal(state.selectedWeekStart, WEEK)
  assert.equal(state.loadingWeek, true)
  assert.equal(
    backend.requests.some(
      (r) => r.method === 'GET' && r.path === 'W' && r.target?.term_id === TERM2,
    ),
    false,
  )

  resumeGate.resolve()
  await relogin
  assert.equal(state.loadingWeek, false)
  assert.equal(state.selectedTermId, TERM1)
  assert.equal(state.selectedWeekStart, WEEK)
  assert.equal(state.week.week_start, WEEK)
  assert.equal(state.week.term_id, TERM1)
  assert.equal(state.week.version, 1)
  assert.equal(state.draft.days[0].morning_talk_topic, '恢复期间的输入')
  assert.equal(state.pending, null)
  assert.equal(state.stash, null)
  assert.match(state.notice.message, /已恢复：上次保存已生效/)
  assert.equal(
    backend.requests.some(
      (r) => r.method === 'GET' && r.path === 'W' && r.target?.term_id === TERM2,
    ),
    false,
  )
})

test('草稿恢复加载期间禁止切换目标；恢复完成后才能显式放弃草稿并切换', async () => {
  const backend = new FakeBackend()
  const client = makeClient(backend)
  const { api, state, controller } = client
  await controller.login('join-lin')
  controller.editDayField(0, 'morning_talk_topic', '无挂起草稿')
  backend.expireSessions()
  await controller.refresh()
  assert.equal(state.context, null)
  assert.ok(state.stash)
  assert.equal(state.stash.pending, null)

  const realGetWeek = api.getWeek.bind(api)
  const gate = deferred()
  let getCalls = 0
  api.getWeek = async (csrf, target) => {
    getCalls += 1
    await gate.promise
    return realGetWeek(csrf, target)
  }
  const relogin = controller.login('resume-lin')
  for (let i = 0; i < 30 && getCalls === 0; i += 1) await Promise.resolve()
  assert.equal(getCalls, 1)
  assert.equal(state.loadingWeek, true)
  assert.equal(state.selectedTermId, TERM1)
  assert.equal(state.selectedWeekStart, WEEK)
  assert.equal(await controller.switchTarget(TERM2, '2027-02-22', { discardDraft: true }), false)
  assert.equal(state.selectedTermId, TERM1)
  assert.equal(state.selectedWeekStart, WEEK)

  gate.resolve()
  await relogin
  assert.equal(state.loadingWeek, false)
  assert.equal(state.selectedTermId, TERM1)
  assert.equal(state.selectedWeekStart, WEEK)
  assert.equal(state.week.week_start, WEEK)
  assert.equal(state.draft.days[0].morning_talk_topic, '无挂起草稿')
  assert.equal(isDirty(state), true)
  assert.match(state.notice.message, /已恢复未保存的修改/)

  // 恢复完成后仍保留防误丢：未明确放弃不能切，明确放弃后可切
  assert.equal(await controller.switchTarget(TERM2, '2027-02-22'), false)
  assert.equal(state.selectedWeekStart, WEEK)
  assert.equal(await controller.switchTarget(TERM2, '2027-02-22', { discardDraft: true }), true)
  assert.equal(state.selectedTermId, TERM2)
  assert.equal(state.selectedWeekStart, '2027-02-22')
  assert.equal(state.week.week_start, '2027-02-22')
  assert.equal(isDirty(state), false)
})
