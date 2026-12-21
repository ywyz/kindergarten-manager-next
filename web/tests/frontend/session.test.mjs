import test from 'node:test'
import assert from 'node:assert/strict'
import { createPlanController } from '../../frontend/src/core/controller.ts'
import {
  canConfirmNow,
  canEditContent,
  canSaveNow,
  createInitialState,
  hasUnsavedRisk,
  isDirty,
  statusInfo,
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
const PINE = FAKE.classes.pine.class_id
const MAPLE = FAKE.classes.maple.class_id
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

test('启动检查 GET /session：无会话或网络错误可重试，登录后进入页面', async () => {
  const backend = new FakeBackend()
  const client = makeClient(backend)
  await client.controller.bootstrap()
  assert.equal(client.state.bootstrapping, false)
  assert.equal(client.state.bootError, null)
  assert.equal(client.state.context, null)
  assert.equal(client.state.week, null)

  const realGetSession = client.api.getSession.bind(client.api)
  client.api.getSession = async () => unknownError('network', '服务不可用')
  await client.controller.retryBootstrap()
  assert.equal(client.state.bootstrapping, false)
  assert.equal(client.state.bootError, '服务不可用')
  assert.equal(client.state.context, null)

  client.api.getSession = realGetSession
  await client.controller.retryBootstrap()
  assert.equal(client.state.bootError, null)
  assert.equal(client.state.context, null)
})

test('登录：正确测试码进入默认周，错误与空测试码给出简明中文且不进入页面', async () => {
  const backend = new FakeBackend()
  const client = makeClient(backend, { today: '2026-12-21' })
  await client.controller.login('   ')
  assert.equal(client.state.loginError, '请输入一次性测试码或恢复码。')
  assert.equal(client.state.context, null)

  await client.controller.login('wrong-code')
  assert.equal(client.state.loginPending, false)
  assert.equal(client.state.loginError, '测试码无效或已过期')
  assert.equal(client.state.context, null)
  assert.equal(client.state.week, null)

  await client.controller.login('join-lin')
  assert.equal(client.state.loginError, null)
  assert.equal(client.state.loginPending, false)
  assert.equal(client.state.context.name, '林老师')
  assert.equal(client.state.context.school, '青松幼儿园')
  assert.equal(client.state.context.class_name, '松果班')
  assert.equal(client.state.selectedTermId, TERM1)
  assert.equal(client.state.selectedWeekStart, WEEK)
  assert.equal(client.state.week.version, 0)
  assert.equal(client.state.mode, 'edit')
  assert.equal(client.state.loadError, null)
})

test('不同日期的默认选择：第二学期与超出学期范围时选择邻近周', async () => {
  const backend = new FakeBackend()

  const chen = makeClient(backend, { today: '2027-03-03' })
  await chen.controller.login('join-chen')
  assert.equal(chen.state.selectedTermId, TERM2)
  assert.equal(chen.state.selectedWeekStart, '2027-03-01')
  assert.deepEqual(
    chen.state.draft.days.map((d) => d.date),
    ['2027-03-01', '2027-03-02', '2027-03-03', '2027-03-04', '2027-03-05'],
  )

  const lin = makeClient(backend, { today: '2027-06-26' })
  await lin.controller.login('join-lin')
  assert.equal(lin.state.selectedTermId, TERM2)
  assert.equal(lin.state.selectedWeekStart, '2027-06-21')

  const zhou = makeClient(backend, { today: '2026-08-30' })
  await zhou.controller.login('join-zhou')
  assert.equal(zhou.state.context.class_name, '枫叶班')
  assert.equal(zhou.state.selectedTermId, TERM1)
  assert.equal(zhou.state.selectedWeekStart, '2026-08-31')
})

test('未绑定班级：terms=[]、无周可载入；选班只接受列表并 PUT {class_id}，绑定后禁止改班', async () => {
  const backend = new FakeBackend()
  const client = makeClient(backend)
  await client.controller.login('join-su')
  const { state, controller } = client
  assert.equal(state.context.class_id, null)
  assert.equal(state.context.class_name, null)
  assert.deepEqual(state.context.terms, [])
  assert.equal(state.context.classes.length, 2)
  assert.equal(state.selectedTermId, null)
  assert.equal(state.week, null)
  assert.equal(canEditContent(state), false)

  await controller.selectClass('33333333-0000-4000-8000-000000000099')
  assert.match(state.classError, /列表/)
  assert.equal(backend.requests.length, 0)

  const realSelect = client.api.selectClass.bind(client.api)
  client.api.selectClass = async () => ({
    ok: false,
    error: { kind: 'http', status: 409, message: '班级绑定失败，请重试' },
  })
  await controller.selectClass(PINE)
  assert.equal(state.classPending, false)
  assert.equal(state.classError, '班级绑定失败，请重试')
  assert.equal(state.context.class_id, null)
  assert.equal(backend.requests.length, 0)

  client.api.selectClass = realSelect
  await controller.selectClass(PINE)
  assert.equal(state.classError, null)
  assert.equal(state.context.class_id, PINE)
  assert.equal(state.context.class_name, '松果班')
  assert.equal(state.context.terms.length, 2)
  assert.equal(state.selectedTermId, TERM1)
  assert.equal(state.selectedWeekStart, WEEK)
  assert.equal(state.week.version, 0)
  assert.equal(backend.requests.find((r) => r.method === 'PUT').body.class_id, PINE)

  // 已绑定后控制器拒绝再次改班，不发请求
  let selectCalls = 0
  client.api.selectClass = async () => {
    selectCalls += 1
    return { ok: false, error: { kind: 'http', status: 409, message: '已绑定' } }
  }
  await controller.selectClass(MAPLE)
  assert.equal(selectCalls, 0)
  assert.equal(state.context.class_id, PINE)
  assert.equal(state.classError, null)
})

test('未绑定教师选择原班级可恢复保留草稿，选择其他班级不会复用', async () => {
  const backend = new FakeBackend()
  const first = makeClient(backend)
  await first.controller.login('join-lin')
  first.controller.editDayField(0, 'morning_talk_topic', '未绑定前的草稿')
  backend.expireSessions()
  await first.controller.refresh()
  assert.equal(first.state.context, null)
  assert.ok(first.state.stash)

  backend.rebindTeacher('lin', null)
  await first.controller.login('resume-lin')
  assert.equal(first.state.context.class_id, null)
  assert.ok(first.state.stash)
  assert.equal(first.state.stash.class_id, PINE)

  // 选择其他班级：清空旧草稿，不跨班复用
  await first.controller.selectClass(MAPLE)
  assert.equal(first.state.context.class_id, MAPLE)
  assert.equal(first.state.context.class_name, '枫叶班')
  assert.equal(first.state.stash, null)
  assert.equal(first.state.week.class_name, '枫叶班')
  assert.equal(first.state.draft.days[0].morning_talk_topic, '')
  assert.equal(isDirty(first.state), false)
  assert.match(first.state.notice.message, /未恢复/)

  // 再次过期并选择原班级：恢复草稿
  backend.reset()
  const second = makeClient(backend)
  await second.controller.login('join-lin')
  second.controller.editDayField(0, 'morning_talk_topic', '同班草稿')
  backend.expireSessions()
  await second.controller.refresh()
  assert.ok(second.state.stash)
  backend.rebindTeacher('lin', null)
  await second.controller.login('resume-lin')
  assert.equal(second.state.context.class_id, null)
  await second.controller.selectClass(PINE)
  assert.equal(second.state.context.class_id, PINE)
  assert.equal(second.state.stash, null)
  assert.equal(second.state.week.class_name, '松果班')
  assert.equal(second.state.draft.days[0].morning_talk_topic, '同班草稿')
  assert.equal(isDirty(second.state), true)
  assert.match(second.state.notice.message, /已恢复未保存的修改/)
  await second.controller.save()
  assert.equal(second.state.week.version, 1)
})

test('会话过期：干净会话直接回登录页；未保存草稿留在内存，登录失败不丢，异身份被拒，同身份恢复', async () => {
  const backend = new FakeBackend()
  const a = makeClient(backend)
  const b = makeClient(backend)
  await a.controller.login('join-lin')
  await b.controller.login('join-chen')

  backend.expireSessions()
  await a.controller.refresh()
  assert.equal(a.state.context, null)
  assert.equal(a.state.stash, null)
  assert.match(a.state.loginNotice, /过期/)
  assert.equal(hasUnsavedRisk(a.state), false)
  await a.controller.login('resume-lin')
  assert.ok(a.state.context)
  assert.equal(a.state.loginNotice, null)
  assert.equal(a.state.week.version, 0)

  // 脏草稿 + 会话过期
  backend.expireSessions()
  b.controller.editDayField(0, 'morning_talk_topic', '乙未保存的草稿')
  await b.controller.refresh()
  assert.equal(b.state.context, null)
  assert.equal(b.state.week, null)
  assert.equal(isDirty(b.state), false)
  assert.ok(b.state.stash)
  assert.equal(b.state.stash.teacher_id, FAKE.teachers.chen.teacher_id)
  assert.equal(b.state.stash.draft.days[0].morning_talk_topic, '乙未保存的草稿')
  assert.match(b.state.loginNotice, /过期/)
  assert.equal(hasUnsavedRisk(b.state), true)

  // 登录失败不得丢弃未保存内容
  await b.controller.login('wrong-code')
  assert.equal(b.state.loginError, '测试码无效或已过期')
  assert.ok(b.state.stash)
  assert.equal(b.state.stash.draft.days[0].morning_talk_topic, '乙未保存的草稿')
  assert.equal(b.state.context, null)

  // 不同身份登录被拒绝并丢弃新会话，草稿保留
  await b.controller.login('join-lin')
  assert.equal(b.state.context, null)
  assert.match(b.state.loginError, /陈老师/)
  assert.match(b.state.loginError, /未保存/)
  assert.ok(b.state.stash)
  assert.equal(b.state.stash.draft.days[0].morning_talk_topic, '乙未保存的草稿')
  const checkSession = backend.getSession(b.browser)
  assert.equal(checkSession.ok, false)

  // 同一身份重新登录恢复
  await b.controller.login('join-chen')
  assert.ok(b.state.context)
  assert.equal(b.state.stash, null)
  assert.equal(b.state.selectedTermId, TERM1)
  assert.equal(b.state.selectedWeekStart, WEEK)
  assert.equal(b.state.week.version, 0)
  assert.equal(b.state.draft.days[0].morning_talk_topic, '乙未保存的草稿')
  assert.equal(isDirty(b.state), true)
  assert.match(b.state.notice.message, /已恢复未保存的修改/)
  await b.controller.save()
  assert.equal(b.state.week.version, 1)
  assert.equal(backend.getWeekRecord({ class_id: PINE, term_id: TERM1, week_start: WEEK }).version, 1)
})

test('会话过期后同教师班级变化或原周次不可用：不复用旧草稿', async () => {
  const backend = new FakeBackend()
  const client = makeClient(backend)
  await client.controller.login('join-lin')
  client.controller.editDayField(0, 'morning_talk_topic', '换班前的草稿')
  backend.expireSessions()
  await client.controller.refresh()
  assert.ok(client.state.stash)

  backend.rebindTeacher('lin', MAPLE)
  await client.controller.login('resume-lin')
  assert.equal(client.state.context.class_id, MAPLE)
  assert.equal(client.state.context.class_name, '枫叶班')
  assert.equal(client.state.stash, null)
  assert.equal(client.state.draft.days[0].morning_talk_topic, '')
  assert.equal(client.state.week.class_name, '枫叶班')
  assert.equal(isDirty(client.state), false)
  assert.match(client.state.notice.message, /未恢复/)

  // 同班但原学期/周次不可用
  const backend2 = new FakeBackend()
  const c2 = makeClient(backend2)
  await c2.controller.login('join-lin')
  c2.controller.editDayField(0, 'morning_talk_topic', '旧学期草稿')
  backend2.expireSessions()
  await c2.controller.refresh()
  assert.ok(c2.state.stash)
  backend2.terms = [FAKE.terms.second]
  await c2.controller.login('resume-lin')
  assert.equal(c2.state.context.class_id, PINE)
  assert.equal(c2.state.stash, null)
  assert.equal(c2.state.selectedTermId, TERM2)
  assert.equal(c2.state.selectedWeekStart, '2027-02-22')
  assert.equal(c2.state.draft.days[0].morning_talk_topic, '')
  assert.equal(isDirty(c2.state), false)
  assert.match(c2.state.notice.message, /未恢复/)
})

test('保存结果未知时会话过期：重登同身份后用新会话核实原 request_id，不重发', async () => {
  const backend = new FakeBackend()
  const client = makeClient(backend)
  await client.controller.login('join-lin')
  client.controller.editDayField(0, 'morning_talk_topic', '跨会话核实')

  const realSave = client.api.saveWeek.bind(client.api)
  const realGetOp = client.api.getOperation.bind(client.api)
  let postCalls = 0
  let sentId = null
  client.api.saveWeek = async (csrf, target, body) => {
    postCalls += 1
    sentId = body.request_id
    realSave(csrf, target, body)
    backend.expireSessions()
    return unknownError('network')
  }
  let opCalls = 0
  client.api.getOperation = async (csrf, target, requestId) => {
    opCalls += 1
    return realGetOp(csrf, target, requestId)
  }

  await client.controller.save()
  assert.equal(postCalls, 1)
  assert.equal(opCalls, 1)
  assert.equal(client.state.context, null)
  assert.equal(client.state.pending, null)
  assert.ok(client.state.stash)
  assert.ok(client.state.stash.pending)
  assert.equal(client.state.stash.pending.kind, 'save')
  assert.equal(client.state.stash.pending.phase, 'unknown')
  assert.equal(client.state.stash.pending.request_id, sentId)
  assert.equal(client.state.stash.draft.days[0].morning_talk_topic, '跨会话核实')
  assert.match(client.state.loginNotice, /原操作编号/)

  await client.controller.login('resume-lin')
  assert.equal(client.state.context.name, '林老师')
  assert.equal(client.state.pending, null)
  assert.equal(client.state.stash, null)
  assert.equal(client.state.conflict, null)
  assert.equal(client.state.week.version, 1)
  assert.equal(client.state.draft.days[0].morning_talk_topic, '跨会话核实')
  assert.equal(isDirty(client.state), false)
  assert.equal(postCalls, 1)
  assert.equal(opCalls, 2)
  assert.match(client.state.notice.message, /已恢复：上次保存已生效/)
})

test('确认结果未知时会话过期：重登后核实原确认回执并恢复快照，不重复确认', async () => {
  const backend = new FakeBackend()
  const client = makeClient(backend)
  await client.controller.login('join-lin')
  client.controller.editDayField(0, 'morning_talk_topic', '确认前保存')
  await client.controller.save()

  const realConfirm = client.api.confirmWeek.bind(client.api)
  let postCalls = 0
  client.api.confirmWeek = async (csrf, target, body) => {
    postCalls += 1
    realConfirm(csrf, target, body)
    backend.expireSessions()
    return unknownError('network')
  }
  await client.controller.confirm()
  assert.equal(postCalls, 1)
  assert.equal(client.state.context, null)
  assert.ok(client.state.stash)
  assert.equal(client.state.stash.pending.kind, 'confirm')
  assert.equal(client.state.stash.pending.phase, 'unknown')
  assert.equal(backend.confirmations.length, 1)

  await client.controller.login('resume-lin')
  assert.equal(client.state.context.name, '林老师')
  assert.equal(client.state.week.version, 1)
  assert.equal(client.state.week.confirmations.length, 1)
  assert.equal(client.state.pending, null)
  assert.equal(client.state.stash, null)
  assert.ok(client.state.lastConfirmed)
  assert.match(client.state.notice.message, /上次确认已生效/)
  assert.equal(postCalls, 1)
  assert.equal(backend.confirmations.length, 1)
})

test('会话过期且上游数据被重置：恢复草稿与最新内容做三方合并，不静默丢稿', async () => {
  const backend = new FakeBackend()
  const client = makeClient(backend)
  await client.controller.login('join-lin')
  client.controller.editDayField(0, 'morning_talk_topic', '重启前的草稿')
  await client.controller.save()
  assert.equal(client.state.week.version, 1)
  client.controller.editDayField(2, 'morning_talk_topic', '重启前的新草稿')
  assert.equal(client.state.week.version, 1)

  backend.expireSessions()
  await client.controller.refresh()
  assert.ok(client.state.stash)
  backend.reset() // 服务重启：会话、数据、操作记录清空，回到空周 v0
  await client.controller.login('resume-lin')
  assert.ok(client.state.context)
  assert.equal(client.state.conflict.status, 'review')
  assert.equal(client.state.conflict.latest.version, 0)
  assert.equal(client.state.week.version, 1)
  assert.equal(client.state.draft.days[2].morning_talk_topic, '重启前的新草稿')
  const cmp = client.state.conflict.comparison
  assert.ok(cmp.localOnly.some((f) => f.id === 'day:2:morning_talk_topic'))
  assert.equal(client.controller.applyConflictResolution(), true)
  assert.equal(client.state.week.version, 0)
  assert.equal(client.state.draft.days[2].morning_talk_topic, '重启前的新草稿')
  assert.equal(isDirty(client.state), true)
  await client.controller.save()
  assert.equal(client.state.week.version, 1)
  assert.equal(backend.getWeekRecord({ class_id: PINE, term_id: TERM1, week_start: WEEK }).content.days[2].morning_talk_topic, '重启前的新草稿')
})

test('会话过期且无可恢复内容：放弃草稿提示与 logout 清理', async () => {
  const backend = new FakeBackend()
  const client = makeClient(backend)
  await client.controller.login('join-lin')
  client.controller.editDayField(0, 'morning_talk_topic', '将要放弃')
  backend.expireSessions()
  await client.controller.refresh()
  assert.ok(client.state.stash)
  assert.ok(client.state.loginNotice)
  client.controller.discardStash()
  assert.equal(client.state.stash, null)
  assert.equal(client.state.loginNotice, null)
  assert.equal(hasUnsavedRisk(client.state), false)
})

test('退出：仅注销本会话，不影响同班另一位老师；脏草稿/未知结果需明确强制退出', async () => {
  const backend = new FakeBackend()
  const a = makeClient(backend)
  const b = makeClient(backend)
  await a.controller.login('join-lin')
  await b.controller.login('join-chen')

  await a.controller.logout()
  assert.equal(a.state.context, null)
  assert.equal(a.state.week, null)
  assert.equal(a.state.draft, null)
  assert.equal(backend.getSession(a.browser).ok, false)
  assert.equal(backend.getSession(b.browser).ok, true)
  await b.controller.refresh()
  assert.equal(b.state.week.version, 0)

  b.controller.editDayField(0, 'morning_talk_topic', '退出前的修改')
  await b.controller.logout()
  assert.ok(b.state.context)
  assert.equal(b.state.draft.days[0].morning_talk_topic, '退出前的修改')
  assert.equal(backend.getSession(b.browser).ok, true)

  await b.controller.logout(true)
  assert.equal(b.state.context, null)
  assert.equal(b.state.week, null)
  assert.equal(b.state.stash, null)
  assert.equal(backend.getSession(b.browser).ok, false)
})

test('未保存或未知结果时直接 logout() 被拒绝，force 才清理', async () => {
  const backend = new FakeBackend()
  const client = makeClient(backend)
  await client.controller.login('join-lin')
  client.controller.editDayField(0, 'morning_talk_topic', '未知结果保留')
  client.api.saveWeek = async () => unknownError('network')
  client.api.getOperation = async () => unknownError('network')
  await client.controller.save()
  assert.equal(client.state.pending.phase, 'unknown')
  await client.controller.logout()
  assert.ok(client.state.context)
  assert.ok(client.state.pending)
  await client.controller.logout(true)
  assert.equal(client.state.context, null)
  assert.equal(client.state.pending, null)
  assert.equal(client.state.week, null)
})

test('切换学期/周次：动态加载对应周、按目标隔离确认摘要；非法目标被拒绝', async () => {
  const backend = new FakeBackend()
  const client = makeClient(backend)
  await client.controller.login('join-lin')
  const { state, controller } = client

  controller.editDayField(0, 'morning_talk_topic', '第一学期第17周')
  await controller.save()
  await controller.confirm()
  assert.equal(state.week.confirmations.length, 1)
  const firstConfId = state.week.confirmations[0].confirmation_id

  const switched = await controller.switchTarget(TERM2, '2027-02-22')
  assert.equal(switched, true)
  assert.equal(state.selectedTermId, TERM2)
  assert.equal(state.selectedWeekStart, '2027-02-22')
  assert.equal(state.week.class_id, PINE)
  assert.equal(state.week.term_id, TERM2)
  assert.equal(state.week.week_start, '2027-02-22')
  assert.equal(state.week.version, 0)
  assert.deepEqual(
    state.draft.days.map((d) => d.date),
    ['2027-02-22', '2027-02-23', '2027-02-24', '2027-02-25', '2027-02-26'],
  )
  assert.equal(state.week.confirmations.length, 0)
  assert.equal(state.draft.days[0].morning_talk_topic, '')
  assert.equal(backend.requests.at(-1).target.term_id, TERM2)
  assert.equal(backend.requests.at(-1).target.week_start, '2027-02-22')

  controller.editDayField(1, 'group_activity_theme', '第二学期活动')
  await controller.save()
  await controller.confirm()
  const secondConfId = state.week.confirmations[0].confirmation_id
  assert.notEqual(secondConfId, firstConfId)

  // 切回原周仍能显示该周已见摘要与内容
  assert.equal(await controller.switchTarget(TERM1, WEEK), true)
  assert.equal(state.selectedWeekStart, WEEK)
  assert.equal(state.week.version, 1)
  assert.equal(state.draft.days[0].morning_talk_topic, '第一学期第17周')
  assert.deepEqual(state.week.confirmations.map((c) => c.confirmation_id), [firstConfId])

  assert.equal(await controller.switchTarget(TERM2, '2027-03-01'), true)
  assert.equal(state.week.week_start, '2027-03-01')
  assert.equal(state.draft.days[0].date, '2027-03-01')
  const beforeInvalid = backend.requests.length
  assert.equal(await controller.switchTarget(TERM2, '2027-02-15'), false)
  assert.equal(state.selectedWeekStart, '2027-03-01')
  assert.equal(backend.requests.length, beforeInvalid)
  assert.match(state.notice.message, /范围/)
})

test('切换周次防误丢：脏草稿需明确放弃、请求在途禁止切换、迟到响应不覆盖新状态', async () => {
  const backend = new FakeBackend()
  const client = makeClient(backend)
  await client.controller.login('join-lin')
  const { state, controller, api } = client

  controller.editDayField(0, 'morning_talk_topic', '草稿不应被误丢')
  const requestsBefore = backend.requests.length
  assert.equal(await controller.switchTarget(TERM2, '2027-02-22'), false)
  assert.equal(state.selectedTermId, TERM1)
  assert.equal(state.selectedWeekStart, WEEK)
  assert.equal(state.draft.days[0].morning_talk_topic, '草稿不应被误丢')
  assert.equal(backend.requests.length, requestsBefore)

  // 明确放弃后切换成功，草稿不跨周复用
  assert.equal(await controller.switchTarget(TERM2, '2027-02-22', { discardDraft: true }), true)
  assert.equal(state.selectedTermId, TERM2)
  assert.equal(state.draft.days[0].morning_talk_topic, '')
  assert.equal(isDirty(state), false)

  // 请求在途期间禁止切换（即使传 discardDraft）
  const realSave = api.saveWeek.bind(api)
  const gate = deferred()
  let calls = 0
  api.saveWeek = async (csrf, target, body) => {
    calls += 1
    await gate.promise
    return realSave(csrf, target, body)
  }
  controller.editDayField(0, 'morning_talk_topic', '保存在途')
  const saving = controller.save()
  assert.equal(state.pending.phase, 'inflight')
  assert.equal(await controller.switchTarget(TERM1, WEEK), false)
  assert.equal(await controller.switchTarget(TERM1, WEEK, { discardDraft: true }), false)
  assert.match(state.notice.message, /核实完成/)
  assert.equal(state.selectedTermId, TERM2)
  assert.equal(state.selectedWeekStart, '2027-02-22')
  assert.equal(calls, 1)
  gate.resolve()
  await saving
  assert.equal(state.week.version, 1)

  // 切换加载请求迟到，期间已退出：迟到响应不得回填
  const backend2 = new FakeBackend()
  const client2 = makeClient(backend2)
  const realGetWeek = client2.api.getWeek.bind(client2.api)
  const loadGate = deferred()
  let firstLoad = true
  client2.api.getWeek = async (csrf, target) => {
    if (firstLoad) {
      firstLoad = false
      await loadGate.promise
    }
    return realGetWeek(csrf, target)
  }
  const loginPromise = client2.controller.login('join-lin')
  await tick()
  assert.ok(client2.state.context)
  assert.equal(client2.state.loadingWeek, true)
  await client2.controller.logout(true)
  assert.equal(client2.state.context, null)
  loadGate.resolve()
  await loginPromise
  assert.equal(client2.state.context, null)
  assert.equal(client2.state.week, null)
  assert.equal(client2.state.loadingWeek, false)
  assert.equal(client2.state.selectedTermId, null)

  // 刷新请求迟到期间退出，迟到响应同样被忽略
  const backend3 = new FakeBackend()
  const client3 = makeClient(backend3)
  await client3.controller.login('join-lin')
  const realGetWeek3 = client3.api.getWeek.bind(client3.api)
  const refreshGate = deferred()
  client3.api.getWeek = async (csrf, target) => {
    await refreshGate.promise
    return realGetWeek3(csrf, target)
  }
  const refreshing = client3.controller.refresh()
  await tick()
  assert.equal(client3.state.refreshing, true)
  await client3.controller.logout()
  assert.equal(client3.state.context, null)
  refreshGate.resolve()
  await refreshing
  assert.equal(client3.state.context, null)
  assert.equal(client3.state.week, null)
  assert.equal(client3.state.refreshing, false)
})

test('另一标签登录后旧页面 CSRF 不匹配：拒绝读写、保留草稿、不串身份；退出不撤销新会话', async () => {
  const backend = new FakeBackend()
  const client = makeClient(backend)
  await client.controller.login('join-lin')
  client.controller.editDayField(0, 'morning_talk_topic', '旧页面草稿')

  // 同一浏览器另一标签改用陈老师登录
  const other = await client.api.login('join-chen')
  assert.equal(other.ok, true)
  assert.equal(other.data.name, '陈老师')

  await client.controller.refresh()
  assert.match(client.state.notice.message, /刷新失败：会话状态已变化/)
  assert.equal(client.state.context.name, '林老师')
  assert.equal(client.state.week.version, 0)
  assert.equal(client.state.draft.days[0].morning_talk_topic, '旧页面草稿')
  assert.equal(isDirty(client.state), true)
  assert.equal(client.state.stash, null)

  await client.controller.save()
  assert.match(client.state.notice.message, /保存未成功：会话状态已变化/)
  assert.equal(client.state.pending, null)
  assert.equal(client.state.conflict, null)
  assert.equal(client.state.draft.days[0].morning_talk_topic, '旧页面草稿')
  assert.equal(backend.getWeekRecord({ class_id: PINE, term_id: TERM1, week_start: WEEK }), null)

  await client.controller.logout(true)
  assert.equal(client.state.context, null)
  // 退出旧页面不撤销另一标签的新会话
  const session = backend.getSession(client.browser)
  assert.equal(session.ok, true)
  assert.equal(session.data.name, '陈老师')
})

test('身份失效/成员变化 401/403：保留草稿不误报成功、不串班', async () => {
  const backend = new FakeBackend()
  const client = makeClient(backend)
  await client.controller.login('join-chen')
  client.controller.editDayField(0, 'morning_talk_topic', '成员变化前草稿')

  // 同园异班：服务拒绝当前班级读取，返回 403，保留草稿
  backend.rebindTeacher('chen', MAPLE)
  await client.controller.refresh()
  assert.match(client.state.notice.message, /刷新失败：没有权限访问该班级/)
  assert.ok(client.state.context)
  assert.equal(client.state.week.version, 0)
  assert.equal(client.state.draft.days[0].morning_talk_topic, '成员变化前草稿')
  assert.equal(client.state.stash, null)

  // 保存同样被拒绝，草稿保留
  await client.controller.save()
  assert.match(client.state.notice.message, /保存未成功：没有权限访问该班级/)
  assert.equal(client.state.pending, null)
  assert.equal(client.state.draft.days[0].morning_talk_topic, '成员变化前草稿')
  assert.equal(backend.getWeekRecord({ class_id: PINE, term_id: TERM1, week_start: WEEK }), null)
  assert.equal(canSaveNow(client.state), true)

  // 同园异班教师只能看到自己的班级
  const zhou = makeClient(backend)
  await zhou.controller.login('join-zhou')
  assert.equal(zhou.state.context.class_id, MAPLE)
  assert.equal(zhou.state.week.class_name, '枫叶班')
  assert.equal(zhou.state.week.class_id, MAPLE)
  assert.equal(canConfirmNow(zhou.state), false)
  assert.equal(statusInfo(zhou.state).label, '空周 · 尚未保存')
})
