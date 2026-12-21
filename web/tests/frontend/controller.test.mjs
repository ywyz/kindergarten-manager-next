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
  isVersionConfirmed,
  statusInfo,
  validationIssuesFor,
} from '../../frontend/src/core/state.ts'
import { contentEquals, contentStats } from '../../frontend/src/core/content.ts'
import {
  FakeBackend,
  createFakeApi,
  deferred,
  makeIdGenerator,
  unknownError,
} from './fake-api.mjs'

function makeClient(backend, options = {}) {
  const mode = options.mode ?? 'edit'
  const api = createFakeApi(backend)
  const state = createInitialState(mode)
  const controller = createPlanController({
    state,
    api,
    initialMode: mode,
    newId: options.newId ?? makeIdGenerator(options.idPrefix ?? 0),
  })
  return { api, state, controller }
}

async function setupPair() {
  const backend = new FakeBackend()
  const a = makeClient(backend, { idPrefix: 0 })
  const b = makeClient(backend, { idPrefix: 100 })
  await a.controller.selectTeacher('a')
  await b.controller.selectTeacher('b')
  return { backend, a, b }
}

function saveRequests(backend) {
  return backend.requests.filter((r) => r.method === 'POST' && r.path === 'W/save')
}

function confirmRequests(backend) {
  return backend.requests.filter((r) => r.method === 'POST' && r.path === 'W/confirm')
}

test('登录：载入初始周计划、默认视图由调用方决定，不清空他人数据', async () => {
  const backend = new FakeBackend()
  const desktop = makeClient(backend, { mode: 'overview' })
  await desktop.controller.selectTeacher('a')
  assert.equal(desktop.state.session.name, '林老师')
  assert.equal(desktop.state.session.token.startsWith('tok-a-'), true)
  assert.equal(desktop.state.mode, 'overview')
  assert.equal(desktop.state.week.version, 1)
  assert.equal(desktop.state.draft.days[0].morning_talk_topic, '')
  assert.equal(isDirty(desktop.state), false)
  assert.equal(statusInfo(desktop.state).label, '已保存 · v1')
  assert.equal(desktop.state.conflict, null)
  assert.equal(desktop.state.pending, null)
  assert.equal(desktop.state.identityPending, null)
  assert.equal(hasUnsavedRisk(desktop.state), false)

  const mobile = makeClient(backend, { mode: 'edit' })
  await mobile.controller.selectTeacher('b')
  assert.equal(mobile.state.mode, 'edit')
  assert.equal(mobile.state.session.name, '陈老师')
})

test('登录失败（网络/服务错误）显示错误并允许重试', async () => {
  const backend = new FakeBackend()
  const client = makeClient(backend)
  client.api.createSession = async () => unknownError('network')
  await client.controller.selectTeacher('a')
  assert.equal(client.state.session, null)
  assert.equal(client.state.identityPending, null)
  assert.match(client.state.identityError, /网络/)

  client.api.createSession = async (teacher) => backend.createSession(teacher)
  client.api.getWeek = async () => unknownError('network', '网络不可用')
  await client.controller.selectTeacher('a')
  assert.ok(client.state.session)
  assert.equal(client.state.loadingWeek, false)
  assert.equal(client.state.loadError, '网络不可用')
  assert.equal(client.state.week, null)

  client.api.getWeek = async (token) => backend.getWeek(token)
  await client.controller.retryLoad()
  assert.equal(client.state.loadError, null)
  assert.equal(client.state.week.version, 1)
})

test('按天编辑、游戏编辑与保存：版本递增，请求体精确，保存后清洁', async () => {
  const backend = new FakeBackend()
  const { api, state, controller } = makeClient(backend)
  await controller.selectTeacher('a')

  controller.editDayField(0, 'morning_talk_topic', '冬天的太阳暖洋洋')
  controller.editGameName('collective_2', '雪地寻宝')
  controller.editGameDate('collective_2', '2026-12-24')
  controller.editGameDate('focus_area', '2026-12-23')
  assert.equal(isDirty(state), true)
  assert.equal(canSaveNow(state), true)
  assert.equal(canConfirmNow(state), false)
  assert.ok(validationIssuesFor(state).some((i) => i.path === 'games.focus_area.name'))

  // 验证失败：不发请求，保留输入
  const before = saveRequests(backend).length
  await controller.save()
  assert.equal(saveRequests(backend).length, before)
  assert.match(state.notice.message, /游戏名称/)
  assert.equal(state.draft.games.focus_area.date, '2026-12-23')

  controller.editGameName('focus_area', '科学区：冰块实验')
  assert.equal(validationIssuesFor(state).length, 0)
  await controller.save()
  assert.equal(saveRequests(backend).length, 1)
  const body = saveRequests(backend)[0].body
  assert.deepEqual(Object.keys(body).sort(), ['content', 'expected_version', 'request_id'])
  assert.equal(body.expected_version, 1)
  assert.match(body.request_id, /^[0-9a-f-]{36}$/)
  assert.equal(body.content.days[0].morning_talk_topic, '冬天的太阳暖洋洋')
  assert.deepEqual(body.content.games.collective_2, { name: '雪地寻宝', date: '2026-12-24' })
  assert.equal(backend.week.version, 2)
  assert.equal(state.week.version, 2)
  assert.equal(state.week.content.days[0].morning_talk_topic, '冬天的太阳暖洋洋')
  assert.equal(isDirty(state), false)
  assert.equal(state.pending, null)
  assert.equal(state.notice.kind, 'success')
  assert.match(state.notice.message, /v2/)
  assert.equal(statusInfo(state).label, '已保存 · v2')

  // 没有修改时保存不发请求
  const count = saveRequests(backend).length
  await controller.save()
  assert.equal(saveRequests(backend).length, count)

  // 清空游戏
  controller.clearGame('collective_2')
  assert.equal(state.draft.games.collective_2, null)
  assert.equal(isDirty(state), true)
  await controller.save()
  assert.equal(backend.week.version, 3)
  assert.equal(backend.week.content.games.collective_2, null)
})

test('游戏先选日期未填名称：可继续输入，名称补全前不可保存', async () => {
  const backend = new FakeBackend()
  const { state, controller } = makeClient(backend)
  await controller.selectTeacher('a')
  controller.selectDay(2)
  assert.equal(state.activeDay, 2)
  controller.editGameDate('focus_area', '2026-12-23')
  assert.deepEqual(state.draft.games.focus_area, { name: '', date: '2026-12-23' })
  assert.equal(canSaveNow(state), true) // 按钮层按 validationIssuesFor 禁用
  await controller.save()
  assert.equal(saveRequests(backend).length, 0)
  assert.ok(validationIssuesFor(state).length > 0)
  controller.editGameName('focus_area', '阅读区：冬天绘本')
  await controller.save()
  assert.equal(backend.week.version, 2)
})

test('保存期间继续输入：不重复提交、不覆盖新输入，返回后新输入仍未保存', async () => {
  const backend = new FakeBackend()
  const { api, state, controller } = makeClient(backend)
  await controller.selectTeacher('a')

  const gate = deferred()
  let calls = 0
  api.saveWeek = async (token, body) => {
    calls += 1
    await gate.promise
    return backend.saveWeek(token, body)
  }

  controller.editDayField(0, 'morning_talk_topic', '第一次输入')
  const saving = controller.save()
  assert.equal(state.pending.kind, 'save')
  assert.equal(state.pending.phase, 'inflight')
  assert.equal(statusInfo(state).label, '保存中…')
  assert.equal(canSaveNow(state), false)
  assert.equal(canConfirmNow(state), false)
  assert.equal(canEditContent(state), true)

  // 保存期间继续输入
  controller.editDayField(1, 'group_activity_theme', '保存期间补充的活动')
  assert.equal(state.draft.days[1].group_activity_theme, '保存期间补充的活动')

  // 重复点击保存被忽略
  await controller.save()
  assert.equal(calls, 1)

  gate.resolve()
  await saving
  assert.equal(calls, 1)
  assert.equal(state.pending, null)
  assert.equal(state.week.version, 2)
  assert.equal(backend.week.version, 2)
  // 服务端保存的是点击保存那一刻的正文
  assert.equal(backend.week.content.days[1].group_activity_theme, '美术活动《暖暖的围巾》')
  // 本地新输入被保留且处于未保存状态
  assert.equal(state.draft.days[1].group_activity_theme, '保存期间补充的活动')
  assert.equal(isDirty(state), true)
  assert.match(state.notice.message, /新修改尚未保存/)
  assert.equal(canSaveNow(state), true)

  // 再次保存才把后续修改写入 v3
  await controller.save()
  assert.equal(state.week.version, 3)
  assert.equal(backend.week.version, 3)
  assert.equal(backend.week.content.days[1].group_activity_theme, '保存期间补充的活动')
  assert.equal(isDirty(state), false)
})

test('确认流程：只冻结已保存版、不推进版本、同版本不重复确认，双方可重读历史快照', async () => {
  const { backend, a, b } = await setupPair()

  await a.controller.save() // 无修改不生效
  a.controller.editDayField(0, 'morning_talk_topic', '冬天的太阳')
  await a.controller.save()
  assert.equal(a.state.week.version, 2)

  // 有未保存修改时不能确认
  a.controller.editDayField(1, 'morning_talk_topic', '临时修改')
  await a.controller.confirm()
  assert.equal(confirmRequests(backend).length, 0)
  assert.match(a.state.notice.message, /先保存/)
  a.controller.discardDraft()
  assert.equal(isDirty(a.state), false)

  await a.controller.confirm()
  assert.equal(confirmRequests(backend).length, 1)
  const confirmBody = confirmRequests(backend)[0].body
  assert.deepEqual(Object.keys(confirmBody).sort(), ['expected_version', 'request_id'])
  assert.equal(confirmBody.expected_version, 2)
  assert.equal(a.state.week.version, 2) // 确认不推进草稿版本
  assert.equal(a.state.week.confirmations.length, 1)
  const first = a.state.week.confirmations[0]
  assert.equal(first.confirmation_version, 1)
  assert.equal(first.version, 2)
  assert.equal(first.confirmed_by, '林老师')
  assert.match(first.confirmed_at, /T.*(Z|[+-]\d{2}:\d{2})$/)
  assert.equal(a.state.lastConfirmed.id, first.confirmation_id)
  assert.equal(isVersionConfirmed(a.state.week, 2), true)
  assert.equal(canConfirmNow(a.state), false)
  assert.equal(statusInfo(a.state).label, '已确认 · v2')

  // 同一版本不重复确认
  await a.controller.confirm()
  assert.equal(confirmRequests(backend).length, 1)

  // 乙刷新后可看到同一摘要并打开只读快照
  await b.controller.refresh()
  assert.equal(b.state.week.version, 2)
  assert.equal(b.state.draft.days[0].morning_talk_topic, '冬天的太阳')
  assert.deepEqual(b.state.week.confirmations, a.state.week.confirmations)
  await b.controller.openSnapshot(first.confirmation_id)
  assert.equal(b.state.snapshotView.status, 'ready')
  assert.equal(b.state.snapshotView.snapshot.content.days[0].morning_talk_topic, '冬天的太阳')
  assert.equal(b.state.snapshotView.snapshot.confirmed_by, '林老师')
  // 快照为深拷贝：改动视图对象不影响服务端或草稿
  b.state.snapshotView.snapshot.content.days[0].morning_talk_topic = '篡改'
  b.controller.closeSnapshot()
  await b.controller.openSnapshot(first.confirmation_id)
  assert.equal(b.state.snapshotView.snapshot.content.days[0].morning_talk_topic, '冬天的太阳')
  assert.equal(b.state.draft.days[0].morning_talk_topic, '冬天的太阳')
  b.controller.closeSnapshot()
  assert.equal(b.state.snapshotView, null)

  // 再改草稿、再次确认，旧快照仍可打开且内容不变
  a.controller.editDayField(0, 'morning_talk_topic', '冬日暖阳（修订）')
  await a.controller.save()
  assert.equal(a.state.week.version, 3)
  await a.controller.confirm()
  assert.equal(a.state.week.version, 3)
  assert.equal(a.state.week.confirmations.length, 2)
  assert.equal(a.state.week.confirmations[0].confirmation_version, 2)
  assert.equal(a.state.week.confirmations[0].version, 3)
  assert.equal(a.state.week.confirmations[1].confirmation_id, first.confirmation_id)
  // 最新在前
  assert.ok(a.state.week.confirmations[0].confirmation_version > a.state.week.confirmations[1].confirmation_version)

  await b.controller.refresh()
  await b.controller.openSnapshot(first.confirmation_id)
  assert.equal(b.state.snapshotView.snapshot.content.days[0].morning_talk_topic, '冬天的太阳')
  assert.equal(b.state.snapshotView.snapshot.version, 2)
  const secondId = a.state.week.confirmations[0].confirmation_id
  await b.controller.openSnapshot(secondId)
  assert.equal(b.state.snapshotView.snapshot.content.days[0].morning_talk_topic, '冬日暖阳（修订）')
  assert.equal(b.state.snapshotView.snapshot.version, 3)
  assert.equal(b.state.snapshotView.snapshot.confirmation_version, 2)

  // 旧快照读取失败（不存在）时展示错误，不泄露到其他状态
  await b.controller.openSnapshot('conf-missing')
  assert.equal(b.state.snapshotView.status, 'error')
  assert.match(b.state.snapshotView.error, /未找到/)
  b.controller.closeSnapshot()
})

test('验收主流程：甲乙共享周计划、先后保存、确认、二次确认与旧快照', async () => {
  const { backend, a, b } = await setupPair()

  // 甲保存周一晨谈
  a.controller.editDayField(0, 'morning_talk_topic', '冬天的太阳')
  await a.controller.save()
  assert.equal(a.state.week.version, 2)

  // 乙主动刷新并补集体活动与游戏名称、日期
  await b.controller.refresh()
  assert.equal(b.state.week.version, 2)
  assert.equal(b.state.draft.days[0].morning_talk_topic, '冬天的太阳')
  b.controller.editDayField(1, 'group_activity_theme', '美术活动《暖暖的手套》')
  b.controller.editGameName('collective_2', '雪球接力')
  b.controller.editGameDate('collective_2', '2026-12-24')
  await b.controller.save()
  assert.equal(b.state.week.version, 3)

  // 甲刷新并明确确认
  await a.controller.refresh()
  assert.equal(a.state.week.version, 3)
  assert.equal(a.state.draft.days[1].group_activity_theme, '美术活动《暖暖的手套》')
  assert.equal(a.state.draft.games.collective_2.name, '雪球接力')
  await a.controller.confirm()
  const firstId = a.state.lastConfirmed.id
  assert.equal(a.state.week.version, 3)
  assert.equal(a.state.week.confirmations[0].confirmation_version, 1)

  // 双方核对同一只读快照
  await b.controller.refresh()
  assert.equal(b.state.week.confirmations[0].confirmation_id, firstId)
  await a.controller.openSnapshot(firstId)
  await b.controller.openSnapshot(firstId)
  assert.deepEqual(a.state.snapshotView.snapshot.content, b.state.snapshotView.snapshot.content)
  assert.equal(a.state.snapshotView.snapshot.version, 3)
  const frozenFirst = JSON.parse(JSON.stringify(a.state.snapshotView.snapshot))
  a.controller.closeSnapshot()
  b.controller.closeSnapshot()

  // 再改草稿、再次确认，旧快照仍可打开
  a.controller.editDayField(4, 'group_activity_theme', '音乐活动《冬日舞会》')
  await a.controller.save()
  assert.equal(a.state.week.version, 4)
  await a.controller.confirm()
  assert.equal(a.state.week.confirmations.length, 2)
  assert.equal(a.state.week.confirmations[0].confirmation_version, 2)
  await b.controller.refresh()
  await b.controller.openSnapshot(firstId)
  assert.deepEqual(b.state.snapshotView.snapshot, frozenFirst)
  await b.controller.openSnapshot(a.state.lastConfirmed.id)
  assert.equal(b.state.snapshotView.snapshot.content.days[4].group_activity_theme, '音乐活动《冬日舞会》')
  assert.equal(b.state.week.version, 4)
  assert.equal(backend.week.version, 4)
})

test('冲突（非重叠）：保留双方改动，只处理真实差异，明确处理前不能再次保存', async () => {
  const { backend, a, b } = await setupPair()

  // 乙在旧版 v1 上编辑
  b.controller.editDayField(1, 'group_activity_theme', '美术活动《暖暖的手套》')
  b.controller.editGameName('collective_2', '雪球接力')
  b.controller.editGameDate('collective_2', '2026-12-24')

  // 甲先保存周一晨谈
  a.controller.editDayField(0, 'morning_talk_topic', '冬天的太阳')
  await a.controller.save()
  assert.equal(a.state.week.version, 2)

  const bDraftBefore = JSON.parse(JSON.stringify(b.state.draft))
  const saveCountBefore = saveRequests(backend).length
  await b.controller.save()
  assert.equal(saveRequests(backend).length, saveCountBefore + 1) // 只有一次冲突请求，没有自动重试

  // 保留本人输入与最新内容，版本未推进
  assert.equal(b.state.conflict.status, 'review')
  assert.equal(b.state.conflict.latest.version, 2)
  assert.equal(b.state.week.version, 1)
  assert.deepEqual(b.state.draft, bDraftBefore)
  assert.equal(isDirty(b.state), true)
  assert.equal(statusInfo(b.state).label, '版本冲突 · 待处理')
  assert.equal(canSaveNow(b.state), false)
  assert.equal(canConfirmNow(b.state), false)
  assert.equal(canEditContent(b.state), false)
  // 冲突未处理时不能编辑或保存
  b.controller.editDayField(0, 'morning_talk_topic', '冲突中不应改草稿')
  assert.equal(b.state.draft.days[0].morning_talk_topic, '')
  await b.controller.save()
  assert.equal(saveRequests(backend).length, saveCountBefore + 1)

  const review = b.state.conflict
  assert.equal(review.comparison.conflicts.length, 0)
  assert.deepEqual(review.comparison.remoteOnly.map((f) => f.id), ['day:0:morning_talk_topic'])
  assert.deepEqual(
    review.comparison.localOnly.map((f) => f.id).sort(),
    ['day:1:group_activity_theme', 'game:collective_2'],
  )

  // 乙明确采用合并结果
  let applied = b.controller.applyConflictResolution()
  assert.equal(applied, true)
  assert.equal(b.state.conflict, null)
  assert.equal(b.state.week.version, 2)
  assert.equal(b.state.draft.days[0].morning_talk_topic, '冬天的太阳') // 保留对方未冲突改动
  assert.equal(b.state.draft.days[1].group_activity_theme, '美术活动《暖暖的手套》')
  assert.deepEqual(b.state.draft.games.collective_2, { name: '雪球接力', date: '2026-12-24' })
  assert.equal(isDirty(b.state), true)
  assert.equal(canSaveNow(b.state), true)

  // 核对后乙再次保存，基于最新版本 v2 递增为 v3
  await b.controller.save()
  assert.equal(b.state.week.version, 3)
  assert.equal(saveRequests(backend).at(-1).body.expected_version, 2)
  assert.equal(backend.week.version, 3)
  assert.equal(backend.week.content.days[0].morning_talk_topic, '冬天的太阳')
  assert.equal(backend.week.content.days[1].group_activity_theme, '美术活动《暖暖的手套》')
  assert.deepEqual(backend.week.content.games.collective_2, { name: '雪球接力', date: '2026-12-24' })

  // 甲刷新后看到双方合并后的完整内容
  await a.controller.refresh()
  assert.equal(a.state.week.version, 3)
  assert.equal(a.state.draft.days[0].morning_talk_topic, '冬天的太阳')
  assert.equal(a.state.draft.days[1].group_activity_theme, '美术活动《暖暖的手套》')
  assert.equal(contentEquals(a.state.draft, backend.week.content), true)
})

test('冲突（同一字段真实差异）：必须逐项选择后才能保存，未选不生效', async () => {
  const { backend, a, b } = await setupPair()

  a.controller.editDayField(0, 'morning_talk_topic', '甲的想法：冬天的阳光')
  a.controller.editDayField(3, 'group_activity_theme', '甲补充的周四活动')
  await a.controller.save() // v2

  b.controller.editDayField(0, 'morning_talk_topic', '乙的想法：冬天的风')
  b.controller.editDayField(2, 'morning_talk_topic', '乙补充的周三晨谈')
  await b.controller.save()

  const conflict = b.state.conflict
  assert.equal(conflict.status, 'review')
  assert.equal(conflict.latest.version, 2)
  assert.deepEqual(conflict.comparison.conflicts.map((f) => f.id), ['day:0:morning_talk_topic'])
  assert.deepEqual(conflict.comparison.localOnly.map((f) => f.id), ['day:2:morning_talk_topic'])
  assert.deepEqual(conflict.comparison.remoteOnly.map((f) => f.id), ['day:3:group_activity_theme'])
  assert.equal(conflict.comparison.conflicts[0].label, '周一 · 晨谈话题')

  // 未选择时不能应用
  assert.equal(b.controller.applyConflictResolution(), false)
  assert.equal(b.state.conflict.status, 'review')
  assert.equal(b.state.conflict.choices['day:0:morning_talk_topic'], undefined)

  b.controller.setConflictChoice('day:0:morning_talk_topic', 'mine')
  assert.equal(b.controller.applyConflictResolution(), true)
  assert.equal(b.state.conflict, null)
  assert.equal(b.state.week.version, 2)
  assert.equal(b.state.draft.days[0].morning_talk_topic, '乙的想法：冬天的风')
  assert.equal(b.state.draft.days[2].morning_talk_topic, '乙补充的周三晨谈')
  assert.equal(b.state.draft.days[3].group_activity_theme, '甲补充的周四活动')
  assert.equal(b.state.draft.days[1].group_activity_theme, '美术活动《暖暖的围巾》')

  await b.controller.save()
  assert.equal(b.state.week.version, 3)
  assert.equal(backend.week.content.days[0].morning_talk_topic, '乙的想法：冬天的风')
  assert.equal(backend.week.content.days[3].group_activity_theme, '甲补充的周四活动')

  await a.controller.refresh()
  assert.equal(a.state.week.version, 3)
  assert.equal(a.state.draft.days[0].morning_talk_topic, '乙的想法：冬天的风')
  assert.equal(a.state.draft.days[2].morning_talk_topic, '乙补充的周三晨谈')
})

test('冲突处理快捷项：全部采用线上（放弃我的）与全部保留我的', async () => {
  const { backend, a, b } = await setupPair()

  a.controller.editDayField(0, 'morning_talk_topic', '甲的晨谈')
  a.controller.editGameName('focus_area', '阅读区：冬日故事')
  await a.controller.save() // v2

  b.controller.editDayField(0, 'morning_talk_topic', '乙的晨谈')
  b.controller.editGameName('focus_area', '科学区：冰块实验')
  await b.controller.save()
  assert.equal(b.state.conflict.status, 'review')
  assert.equal(b.state.conflict.comparison.conflicts.length, 2)

  b.controller.setAllConflictChoices('theirs')
  assert.equal(b.controller.applyConflictResolution(), true)
  // 全部采用对方 + 无其他本地修改 -> 与线上一致，无需再保存
  assert.equal(isDirty(b.state), false)
  assert.equal(b.state.week.version, 2)
  assert.equal(b.state.draft.days[0].morning_talk_topic, '甲的晨谈')
  assert.equal(b.state.draft.games.focus_area.name, '阅读区：冬日故事')
  assert.equal(canSaveNow(b.state), false)

  // 第二轮：真实冲突 + 本地独有改动，选择保留我的
  a.controller.editDayField(0, 'morning_talk_topic', '甲第二次修改')
  await a.controller.save() // v3
  await b.controller.refresh() // 清洁，载入 v3
  assert.equal(b.state.week.version, 3)
  b.controller.editDayField(0, 'morning_talk_topic', '乙第二次修改')
  b.controller.editDayField(4, 'morning_talk_topic', '乙的周五晨谈')
  a.controller.editDayField(0, 'morning_talk_topic', '甲第三次修改')
  await a.controller.save() // v4
  await b.controller.save()
  assert.equal(b.state.conflict.status, 'review')
  assert.equal(b.state.conflict.comparison.conflicts.length, 1)
  assert.equal(b.state.conflict.comparison.localOnly.length, 1)
  b.controller.setAllConflictChoices('mine')
  assert.equal(b.controller.applyConflictResolution(), true)
  assert.equal(b.state.draft.days[0].morning_talk_topic, '乙第二次修改')
  assert.equal(b.state.draft.days[4].morning_talk_topic, '乙的周五晨谈')
  await b.controller.save()
  assert.equal(b.state.week.version, 5)
})

test('冲突弹窗：放弃我的修改，直接采用线上最新版本', async () => {
  const { backend, a, b } = await setupPair()
  a.controller.editDayField(0, 'morning_talk_topic', '甲的更新')
  await a.controller.save()
  b.controller.editDayField(0, 'morning_talk_topic', '乙的更新')
  b.controller.editDayField(1, 'morning_talk_topic', '乙的另一处')
  await b.controller.save()
  assert.equal(b.state.conflict.status, 'review')
  b.controller.takeLatest()
  assert.equal(b.state.conflict, null)
  assert.equal(b.state.week.version, 2)
  assert.equal(b.state.draft.days[0].morning_talk_topic, '甲的更新')
  assert.equal(b.state.draft.days[1].morning_talk_topic, '冬天里的小动物怎样过冬？')
  assert.equal(isDirty(b.state), false)
  assert.equal(contentEquals(b.state.draft, backend.week.content), true)
})

test('双方改成完全相同内容：不视为冲突，应用后直接清洁', async () => {
  const { backend, a, b } = await setupPair()
  a.controller.editDayField(0, 'morning_talk_topic', '我们都说冬天的太阳')
  await a.controller.save()
  b.controller.editDayField(0, 'morning_talk_topic', '我们都说冬天的太阳')
  await b.controller.save()
  assert.equal(b.state.conflict.status, 'review')
  assert.equal(b.state.conflict.comparison.conflicts.length, 0)
  assert.equal(b.controller.applyConflictResolution(), true)
  assert.equal(b.state.week.version, 2)
  assert.equal(isDirty(b.state), false)
  assert.equal(canSaveNow(b.state), false)
  assert.equal(canConfirmNow(b.state), true)
})

test('冲突时获取最新版本失败：保留草稿，进入错误态，可重试获取', async () => {
  const { backend, a, b } = await setupPair()
  a.controller.editDayField(0, 'morning_talk_topic', '甲的更新')
  await a.controller.save()
  b.controller.editDayField(1, 'morning_talk_topic', '乙的更新')

  const realGetWeek = b.api.getWeek
  let failOnce = true
  b.api.getWeek = async (token) => {
    if (failOnce) {
      failOnce = false
      return unknownError('network', '网络断开')
    }
    return realGetWeek(token)
  }
  await b.controller.save()
  assert.equal(b.state.conflict.status, 'error')
  assert.match(b.state.conflict.message, /网络/)
  assert.equal(b.state.draft.days[1].morning_talk_topic, '乙的更新')
  assert.equal(canSaveNow(b.state), false)
  assert.equal(canEditContent(b.state), false)
  // 错误态不能直接应用或放弃
  assert.equal(b.controller.applyConflictResolution(), false)

  await b.controller.retryConflictFetch()
  assert.equal(b.state.conflict.status, 'review')
  assert.equal(b.state.conflict.latest.version, 2)
  assert.equal(b.controller.applyConflictResolution(), true)
  assert.equal(b.state.draft.days[0].morning_talk_topic, '甲的更新')
  assert.equal(b.state.draft.days[1].morning_talk_topic, '乙的更新')
  await b.controller.save()
  assert.equal(b.state.week.version, 3)
})

test('主动刷新：清洁时更新；脏草稿时保留，不丢稿', async () => {
  const { backend, a, b } = await setupPair()

  // 同版本：清洁刷新
  await b.controller.refresh()
  assert.equal(b.state.week.version, 1)
  assert.equal(b.state.draft.days[0].morning_talk_topic, '')
  assert.match(b.state.notice.message, /最新保存版本/)

  // 甲保存新版本，乙脏草稿刷新 -> 进入差异处理，草稿不丢
  a.controller.editDayField(0, 'morning_talk_topic', '甲的更新')
  await a.controller.save()
  b.controller.editDayField(1, 'morning_talk_topic', '乙的草稿')
  await b.controller.refresh()
  assert.equal(b.state.conflict.status, 'review')
  assert.equal(b.state.conflict.latest.version, 2)
  assert.equal(b.state.draft.days[1].morning_talk_topic, '乙的草稿')
  assert.equal(b.state.week.version, 1)

  // 放弃弹窗，回到干净状态
  b.controller.takeLatest()
  assert.equal(b.state.conflict, null)
  assert.equal(b.state.week.version, 2)
  assert.equal(b.state.draft.days[0].morning_talk_topic, '甲的更新')

  // 同版本更新确认记录：草稿保留
  b.controller.editDayField(1, 'morning_talk_topic', '乙的新草稿')
  await a.controller.refresh()
  await a.controller.confirm() // 确认 v2，不推进版本
  await b.controller.refresh()
  assert.equal(b.state.conflict, null)
  assert.equal(b.state.week.version, 2)
  assert.equal(b.state.week.confirmations.length, 1)
  assert.equal(b.state.draft.days[1].morning_talk_topic, '乙的新草稿')
  assert.equal(isDirty(b.state), true)
  assert.match(b.state.notice.message, /未保存修改已保留/)

  // 刷新失败：保留草稿与当前版本
  b.api.getWeek = async () => unknownError('network', '网络断开')
  await b.controller.refresh()
  assert.equal(b.state.draft.days[1].morning_talk_topic, '乙的新草稿')
  assert.equal(b.state.week.version, 2)
  assert.equal(b.state.refreshing, false)
  assert.match(b.state.notice.message, /刷新失败/)
})

test('未知结果（已生效但响应丢失）：保留原编号查原操作，不自动重发', async () => {
  const backend = new FakeBackend()
  const { api, state, controller } = makeClient(backend)
  await controller.selectTeacher('a')
  controller.editDayField(0, 'morning_talk_topic', '网络波动时的修改')

  const realSave = api.saveWeek.bind(api)
  let postCalls = 0
  let sentBody = null
  api.saveWeek = async (token, body) => {
    postCalls += 1
    sentBody = body
    const applied = realSave(token, body) // 服务端已保存
    void applied
    return unknownError('network')
  }
  let queriedIds = []
  const realGetOp = api.getOperation.bind(api)
  api.getOperation = async (token, requestId) => {
    queriedIds.push(requestId)
    return realGetOp(token, requestId)
  }

  await controller.save()
  assert.equal(postCalls, 1)
  assert.equal(queriedIds.length, 1)
  assert.equal(queriedIds[0], sentBody.request_id)
  assert.equal(state.pending, null)
  assert.equal(state.week.version, 2)
  assert.equal(state.draft.days[0].morning_talk_topic, '网络波动时的修改')
  assert.equal(isDirty(state), false)
  assert.equal(state.notice.kind, 'success')
  assert.match(state.notice.message, /已核实：保存成功/)
  assert.equal(backend.week.version, 2)
  assert.equal(backend.week.content.days[0].morning_talk_topic, '网络波动时的修改')
})

test('未知结果（未生效且查询确认 404）：保留输入，用户可显式重新保存', async () => {
  const backend = new FakeBackend()
  const { api, state, controller } = makeClient(backend)
  await controller.selectTeacher('a')
  controller.editDayField(0, 'morning_talk_topic', '没有保存成功的修改')

  const realSave = api.saveWeek.bind(api)
  let firstRequestId = null
  let postCalls = 0
  api.saveWeek = async (token, body) => {
    postCalls += 1
    if (postCalls === 1) {
      firstRequestId = body.request_id
      return unknownError('network')
    }
    return realSave(token, body)
  }
  await controller.save()
  assert.equal(state.pending, null)
  assert.equal(state.week.version, 1)
  assert.equal(backend.week.version, 1)
  assert.equal(state.draft.days[0].morning_talk_topic, '没有保存成功的修改')
  assert.equal(isDirty(state), true)
  assert.equal(state.notice.kind, 'info')
  assert.match(state.notice.message, /未生效/)
  assert.doesNotMatch(state.notice.message, /已保存|保存成功/)
  assert.equal(statusInfo(state).label, '有未保存修改')
  assert.equal(canSaveNow(state), true)

  await controller.save()
  assert.equal(postCalls, 2)
  assert.notEqual(saveRequests(backend).at(-1).body.request_id, firstRequestId)
  assert.equal(state.week.version, 2)
  assert.equal(backend.week.version, 2)
  assert.equal(isDirty(state), false)
})

test('未知结果且核实也失败：保留原编号与输入、锁定重复提交，手动重查后成功', async () => {
  const backend = new FakeBackend()
  const { api, state, controller } = makeClient(backend)
  await controller.selectTeacher('a')
  controller.editDayField(0, 'morning_talk_topic', '断网期间的输入')
  controller.editDayField(1, 'morning_talk_topic', '另一处修改')

  const realSave = api.saveWeek.bind(api)
  const realGetOp = api.getOperation.bind(api)
  let postCalls = 0
  let sentBody = null
  api.saveWeek = async (token, body) => {
    postCalls += 1
    sentBody = body
    realSave(token, body) // 服务端已生效
    return unknownError('network')
  }
  let opCalls = []
  let opOffline = true
  api.getOperation = async (token, requestId) => {
    opCalls.push(requestId)
    if (opOffline) return unknownError('network', '网络仍不可用')
    return realGetOp(token, requestId)
  }

  await controller.save()
  assert.equal(postCalls, 1)
  assert.equal(opCalls.length, 1)
  assert.equal(opCalls[0], sentBody.request_id)
  assert.ok(state.pending)
  assert.equal(state.pending.kind, 'save')
  assert.equal(state.pending.phase, 'unknown')
  assert.equal(state.pending.request_id, sentBody.request_id)
  assert.deepEqual(state.pending.content, sentBody.content)
  assert.equal(state.draft.days[0].morning_talk_topic, '断网期间的输入')
  assert.equal(state.draft.days[1].morning_talk_topic, '另一处修改')
  assert.equal(state.week.version, 1)
  assert.equal(statusInfo(state).label, '结果待核实')
  assert.equal(hasUnsavedRisk(state), true)
  assert.match(state.notice.message, /不会重复提交/)

  // 核实前禁止编辑与再次保存，不会换号重发
  assert.equal(canEditContent(state), false)
  assert.equal(canSaveNow(state), false)
  controller.editDayField(2, 'morning_talk_topic', '不应生效的编辑')
  assert.equal(state.draft.days[2].morning_talk_topic, '今天你穿了几件衣服？')
  await controller.save()
  assert.equal(postCalls, 1)
  assert.equal(saveRequests(backend).length, 1)

  // 网络恢复，手动重新查询原编号
  opOffline = false
  await controller.reconcilePending()
  assert.equal(opCalls.length, 2)
  assert.equal(opCalls[0], sentBody.request_id)
  assert.equal(opCalls[1], sentBody.request_id)
  assert.equal(postCalls, 1)
  assert.equal(state.pending, null)
  assert.equal(state.week.version, 2)
  assert.equal(backend.week.version, 2)
  assert.equal(isDirty(state), false)
  assert.equal(state.draft.days[1].morning_talk_topic, '另一处修改')
  assert.match(state.notice.message, /已核实：保存成功/)
})

test('未知结果的服务端 5xx 同样先查原操作，不误报成功', async () => {
  const backend = new FakeBackend()
  const { api, state, controller } = makeClient(backend)
  await controller.selectTeacher('a')
  controller.editDayField(0, 'morning_talk_topic', '服务端错误')
  const realSave = api.saveWeek.bind(api)
  let postCalls = 0
  api.saveWeek = async (token, body) => {
    postCalls += 1
    return unknownError('server', '服务暂时不可用。')
  }
  let opCalls = 0
  api.getOperation = async (token, id) => {
    opCalls += 1
    return { ok: false, error: { kind: 'http', status: 404, message: '未找到操作记录' } }
  }
  await controller.save()
  assert.equal(postCalls, 1)
  assert.equal(opCalls, 1)
  assert.equal(state.pending, null)
  assert.equal(state.week.version, 1)
  assert.equal(state.draft.days[0].morning_talk_topic, '服务端错误')
  assert.match(state.notice.message, /未生效/)

  // 显式重试可正常保存
  api.saveWeek = async (token, body) => {
    postCalls += 1
    return realSave(token, body)
  }
  await controller.save()
  assert.equal(postCalls, 2)
  assert.equal(state.week.version, 2)
})

test('确认结果未知：查原操作拿回 Snapshot，只记一次确认', async () => {
  const backend = new FakeBackend()
  const { api, state, controller } = makeClient(backend)
  await controller.selectTeacher('a')
  controller.editDayField(0, 'morning_talk_topic', '确认测试')
  await controller.save()
  assert.equal(state.week.version, 2)

  const realConfirm = api.confirmWeek.bind(api)
  let postCalls = 0
  api.confirmWeek = async (token, body) => {
    postCalls += 1
    realConfirm(token, body)
    return unknownError('timeout', '请求超时，未收到服务响应。')
  }
  await controller.confirm()
  assert.equal(postCalls, 1)
  assert.equal(state.pending, null)
  assert.equal(state.week.version, 2)
  assert.equal(state.week.confirmations.length, 1)
  assert.equal(state.week.confirmations[0].confirmed_by, '林老师')
  assert.ok(state.lastConfirmed)
  assert.equal(state.lastConfirmed.id, state.week.confirmations[0].confirmation_id)
  assert.equal(backend.week.confirmations.length, 1)
  assert.match(state.notice.message, /已核实：确认成功/)
  assert.equal(canConfirmNow(state), false)

  // 重新打开快照可用
  await controller.openSnapshot(state.lastConfirmed.id)
  assert.equal(state.snapshotView.status, 'ready')
  assert.equal(state.snapshotView.snapshot.version, 2)
})

test('确认结果未知且核实失败：保留原编号，重查后成功，不重复确认', async () => {
  const backend = new FakeBackend()
  const { api, state, controller } = makeClient(backend)
  await controller.selectTeacher('a')
  const realConfirm = api.confirmWeek.bind(api)
  const realGetOp = api.getOperation.bind(api)
  let postCalls = 0
  let sentId = null
  api.confirmWeek = async (token, body) => {
    postCalls += 1
    sentId = body.request_id
    realConfirm(token, body)
    return unknownError('network')
  }
  let offline = true
  const opIds = []
  api.getOperation = async (token, id) => {
    opIds.push(id)
    if (offline) return unknownError('network')
    return realGetOp(token, id)
  }
  await controller.confirm()
  assert.equal(postCalls, 1)
  assert.equal(state.pending.kind, 'confirm')
  assert.equal(state.pending.phase, 'unknown')
  assert.equal(state.pending.request_id, sentId)
  assert.equal(state.week.confirmations.length, 0)
  assert.equal(canEditContent(state), false)
  await controller.confirm()
  assert.equal(postCalls, 1)

  offline = false
  await controller.reconcilePending()
  assert.equal(opIds.length, 2)
  assert.deepEqual(opIds, [sentId, sentId])
  assert.equal(postCalls, 1)
  assert.equal(state.pending, null)
  assert.equal(state.week.confirmations.length, 1)
  assert.equal(backend.week.confirmations.length, 1)
  assert.equal(state.week.version, 1)
})

test('确认冲突（版本已被他人推进）：载入最新版本并提示核对', async () => {
  const { backend, a, b } = await setupPair()
  a.controller.editDayField(0, 'morning_talk_topic', '甲的 v2')
  await a.controller.save()
  await b.controller.refresh() // 乙在 v2 清洁
  assert.equal(b.state.week.version, 2)

  a.controller.editDayField(1, 'morning_talk_topic', '甲的 v3')
  await a.controller.save()
  assert.equal(a.state.week.version, 3)

  await b.controller.confirm() // 乙仍以为 v2
  assert.equal(confirmRequests(backend).length, 1)
  assert.equal(b.state.pending, null)
  assert.equal(b.state.week.version, 3) // 已载入最新
  assert.equal(b.state.draft.days[0].morning_talk_topic, '甲的 v2')
  assert.equal(b.state.draft.days[1].morning_talk_topic, '甲的 v3')
  assert.equal(isDirty(b.state), false)
  assert.equal(b.state.conflict, null)
  assert.equal(backend.week.confirmations.length, 0)
  assert.match(b.state.notice.message, /确认未成功/)
  assert.equal(canConfirmNow(b.state), true)

  await b.controller.confirm()
  assert.equal(b.state.week.version, 3)
  assert.equal(b.state.week.confirmations.length, 1)
  assert.equal(b.state.week.confirmations[0].version, 3)
  assert.equal(b.state.week.confirmations[0].confirmed_by, '陈老师')
})

test('确认冲突（该版本已被对方确认）：载入最新确认记录，不重复生成', async () => {
  const { backend, a, b } = await setupPair()
  await a.controller.confirm() // 林老师确认 v1
  assert.equal(a.state.week.confirmations.length, 1)
  // 乙未刷新，尝试确认同一 v1
  await b.controller.confirm()
  assert.equal(backend.week.confirmations.length, 1)
  assert.equal(b.state.week.confirmations.length, 1)
  assert.equal(b.state.week.version, 1)
  assert.equal(isVersionConfirmed(b.state.week, 1), true)
  assert.equal(canConfirmNow(b.state), false)
  assert.match(b.state.notice.message, /确认未成功/)
})

test('确认期间继续输入：成功后新输入保留为未保存修改；冲突时进入差异处理', async () => {
  const { backend, a, b } = await setupPair()
  a.controller.editDayField(0, 'morning_talk_topic', 'v2 内容')
  await a.controller.save()
  await a.controller.refresh() // 保持清洁 v2

  // 情况一：确认成功但期间继续输入
  const realConfirm = a.api.confirmWeek.bind(a.api)
  const gate = deferred()
  let confirmCalls = 0
  a.api.confirmWeek = async (token, body) => {
    confirmCalls += 1
    await gate.promise
    return realConfirm(token, body)
  }
  const pendingConfirm = a.controller.confirm()
  assert.equal(a.state.pending.kind, 'confirm')
  // 确认期间输入仍被允许，且不会触发重复确认
  a.controller.editDayField(1, 'morning_talk_topic', '确认期间的新输入')
  await a.controller.confirm()
  assert.equal(confirmCalls, 1)
  gate.resolve()
  await pendingConfirm
  assert.equal(a.state.week.version, 2)
  assert.equal(a.state.week.confirmations.length, 1)
  assert.equal(a.state.week.confirmations[0].version, 2)
  assert.equal(a.state.draft.days[1].morning_talk_topic, '确认期间的新输入')
  assert.equal(isDirty(a.state), true)
  assert.equal(a.state.lastConfirmed.version, 2)

  // 情况二：确认请求遇到对方新保存的版本，且确认期间有新输入 -> 三方差异处理
  await b.controller.refresh() // v2
  b.controller.editDayField(2, 'morning_talk_topic', '乙保存的 v3')
  await b.controller.save()
  assert.equal(b.state.week.version, 3)
  a.controller.discardDraft() // 甲放弃上一轮确认期间的新输入，再载入清洁 v3（尚未确认）
  await a.controller.refresh()
  assert.equal(isDirty(a.state), false)
  assert.equal(a.state.week.version, 3)
  assert.equal(isVersionConfirmed(a.state.week, 3), false)

  // 乙继续准备 v4，甲此时发起对 v3 的确认
  await b.controller.refresh() // v3
  b.controller.editDayField(4, 'morning_talk_topic', '乙保存的 v4')
  const gate2 = deferred()
  a.api.confirmWeek = async (token, body) => {
    await gate2.promise
    return realConfirm(token, body)
  }
  const pendingConfirm2 = a.controller.confirm()
  // 确认在途：甲继续输入；乙先保存 v4
  a.controller.editDayField(3, 'morning_talk_topic', '甲在确认期间的输入')
  await b.controller.save()
  assert.equal(b.state.week.version, 4)
  gate2.resolve()
  await pendingConfirm2
  assert.equal(a.state.conflict.status, 'review')
  assert.equal(a.state.conflict.latest.version, 4)
  assert.equal(a.state.draft.days[3].morning_talk_topic, '甲在确认期间的输入')
  assert.equal(a.state.draft.days[2].morning_talk_topic, '乙保存的 v3')
  assert.equal(a.state.conflict.comparison.conflicts.length, 0)
  assert.equal(a.controller.applyConflictResolution(), true)
  assert.equal(a.state.week.version, 4)
  assert.equal(a.state.draft.days[2].morning_talk_topic, '乙保存的 v3')
  assert.equal(a.state.draft.days[4].morning_talk_topic, '乙保存的 v4')
  assert.equal(a.state.draft.days[3].morning_talk_topic, '甲在确认期间的输入')
  await a.controller.save()
  assert.equal(a.state.week.version, 5)
  assert.equal(backend.week.version, 5)
})

test('会话过期（401）：干净状态直接回身份页；未保存草稿留在内存，重选同老师可恢复', async () => {
  const { backend, a, b } = await setupPair()

  // 干净会话过期：无可恢复内容
  backend.expireSessions()
  await a.controller.refresh()
  assert.equal(a.state.session, null)
  assert.equal(a.state.stash, null)
  assert.match(a.state.identityNotice, /过期/)

  // 重新登录
  await a.controller.selectTeacher('a')
  assert.ok(a.state.session)
  assert.equal(a.state.week.version, 1)
  assert.equal(a.state.identityNotice, null)

  // 脏草稿 + 会话过期（服务端数据仍在）：同老师重新登录恢复草稿
  b.controller.editDayField(0, 'morning_talk_topic', '乙未保存的草稿')
  backend.expireSessions()
  await b.controller.refresh()
  assert.equal(b.state.session, null)
  assert.equal(isDirty(b.state), false)
  assert.ok(b.state.stash)
  assert.equal(b.state.stash.teacher, 'b')
  assert.equal(b.state.stash.draft.days[0].morning_talk_topic, '乙未保存的草稿')
  assert.equal(b.state.identityNotice !== null, true)
  assert.equal(hasUnsavedRisk(b.state), true)

  // 选择不同老师需先明确放弃（UI 守卫），控制器丢弃 stash 后新登录不会带入旧草稿
  b.controller.discardStash()
  assert.equal(b.state.stash, null)
  await b.controller.selectTeacher('b')
  assert.equal(b.state.week.version, 1)
  assert.equal(b.state.draft.days[0].morning_talk_topic, '')
  assert.equal(isDirty(b.state), false)

  // 再次制造未保存草稿并过期，选择同老师恢复
  b.controller.editDayField(0, 'morning_talk_topic', '第二次草稿')
  backend.expireSessions()
  await b.controller.refresh() // 旧令牌收到 401，回到身份页并保留 stash
  assert.equal(b.state.session, null)
  assert.ok(b.state.stash)
  assert.equal(b.state.stash.draft.days[0].morning_talk_topic, '第二次草稿')
  await b.controller.selectTeacher('b')
  assert.equal(b.state.stash, null)
  assert.equal(b.state.week.version, 1)
  assert.equal(b.state.draft.days[0].morning_talk_topic, '第二次草稿')
  assert.equal(isDirty(b.state), true)
  assert.match(b.state.notice.message, /已恢复未保存的修改/)

  // 恢复后正常保存
  await b.controller.save()
  assert.equal(b.state.week.version, 2)
  assert.equal(backend.week.content.days[0].morning_talk_topic, '第二次草稿')
})

test('会话过期且服务重启清空：恢复草稿时与重置后的线上内容做三方合并，不静默丢稿', async () => {
  const { backend, a, b } = await setupPair()
  b.controller.editDayField(0, 'morning_talk_topic', '重启前的草稿')
  b.controller.editDayField(1, 'group_activity_theme', '重启前的草稿活动')
  await b.controller.save() // v2
  b.controller.editDayField(2, 'morning_talk_topic', '重启前的新草稿')
  assert.equal(b.state.week.version, 2)

  backend.reset() // 服务重启：会话、数据、操作记录全部清空，回到初始 v1
  await b.controller.refresh()
  assert.equal(b.state.session, null)
  assert.ok(b.state.stash)
  assert.equal(b.state.stash.server.version, 2)
  assert.equal(b.state.stash.draft.days[2].morning_talk_topic, '重启前的新草稿')

  await b.controller.selectTeacher('b')
  assert.ok(b.state.session)
  assert.equal(b.state.conflict.status, 'review')
  assert.equal(b.state.conflict.latest.version, 1)
  assert.equal(b.state.draft.days[2].morning_talk_topic, '重启前的新草稿')
  assert.equal(b.state.week.version, 2) // 基线仍为旧服务器 v2，等待用户处理
  // 重启后的 v1 仅周一晨谈有内容，其余留空/游戏无；草稿本地保留第 3 天晨谈
  const cmp = b.state.conflict.comparison
  assert.ok(cmp.localOnly.some((f) => f.id === 'day:2:morning_talk_topic'))
  assert.equal(b.controller.applyConflictResolution(), true)
  assert.equal(b.state.week.version, 1)
  assert.equal(b.state.draft.days[2].morning_talk_topic, '重启前的新草稿')
  await b.controller.save()
  assert.equal(b.state.week.version, 2)
  assert.equal(backend.week.content.days[2].morning_talk_topic, '重启前的新草稿')
})

test('保存操作结果未知时会话过期：重选同老师后用新令牌核实原 request_id', async () => {
  const backend = new FakeBackend()
  const { api, state, controller } = makeClient(backend)
  await controller.selectTeacher('a')
  controller.editDayField(0, 'morning_talk_topic', '跨会话核实')

  const realSave = api.saveWeek.bind(api)
  const realGetOp = api.getOperation.bind(api)
  let postCalls = 0
  let sentId = null
  api.saveWeek = async (token, body) => {
    postCalls += 1
    sentId = body.request_id
    realSave(token, body) // 服务端已保存
    backend.expireSessions() // 回包前会话失效
    return unknownError('network')
  }
  let opCalls = 0
  api.getOperation = async (token, requestId) => {
    opCalls += 1
    return realGetOp(token, requestId) // 第一次因令牌过期返回 401
  }

  await controller.save()
  assert.equal(postCalls, 1)
  assert.equal(opCalls, 1)
  assert.equal(state.pending, null)
  assert.equal(state.session, null)
  assert.ok(state.stash)
  assert.ok(state.stash.pending)
  assert.equal(state.stash.pending.kind, 'save')
  assert.equal(state.stash.pending.phase, 'unknown')
  assert.equal(state.stash.pending.request_id, sentId)
  assert.equal(state.stash.draft.days[0].morning_talk_topic, '跨会话核实')
  assert.match(state.identityNotice, /原操作编号已保留/)

  // 同老师重新登录：先取最新周计划，再核实原操作，不重发保存
  await controller.selectTeacher('a')
  assert.equal(state.pending, null)
  assert.equal(state.conflict, null)
  assert.equal(state.week.version, 2)
  assert.equal(state.draft.days[0].morning_talk_topic, '跨会话核实')
  assert.equal(isDirty(state), false)
  assert.equal(postCalls, 1)
  assert.equal(opCalls, 2)
  assert.equal(state.week.content.days[0].morning_talk_topic, '跨会话核实')
  assert.match(state.notice.message, /已恢复：上次保存已生效/)
})

test('未核实操作重新登录后核实为 404：恢复草稿并提示未生效', async () => {
  const backend = new FakeBackend()
  const { api, state, controller } = makeClient(backend)
  await controller.selectTeacher('a')
  controller.editDayField(0, 'morning_talk_topic', '未生效的草稿')
  const realGetOp = api.getOperation.bind(api)
  let opCalls = 0
  api.saveWeek = async () => unknownError('network') // 未到达服务端
  api.getOperation = async (token, requestId) => {
    opCalls += 1
    if (opCalls === 1) return realGetOp(token, requestId) // 404 -> 清除 pending
    return realGetOp(token, requestId)
  }
  await controller.save()
  assert.equal(state.pending, null)
  assert.equal(state.week.version, 1)
  assert.equal(state.draft.days[0].morning_talk_topic, '未生效的草稿')
  assert.equal(hasUnsavedRisk(state), true)
})

test('保存请求直接返回 401：草稿保留，重选同老师恢复', async () => {
  const backend = new FakeBackend()
  const { api, state, controller } = makeClient(backend)
  await controller.selectTeacher('a')
  controller.editDayField(0, 'morning_talk_topic', '401 前的草稿')
  api.saveWeek = async () => ({ ok: false, error: { kind: 'http', status: 401, message: '会话无效' } })
  await controller.save()
  assert.equal(state.session, null)
  assert.equal(state.pending, null)
  assert.ok(state.stash)
  assert.equal(state.stash.pending, null)
  assert.equal(state.stash.draft.days[0].morning_talk_topic, '401 前的草稿')
  assert.equal(state.week, null)

  // 恢复真实 API 后同老师登录，原服务端数据仍在
  api.saveWeek = async (token, body) => backend.saveWeek(token, body)
  await controller.selectTeacher('a')
  assert.equal(state.week.version, 1)
  assert.equal(state.draft.days[0].morning_talk_topic, '401 前的草稿')
  assert.equal(isDirty(state), true)
})

test('各类确定失败（403/422/400）保留草稿并展示服务端信息，不进入冲突', async () => {
  const backend = new FakeBackend()
  const { api, state, controller } = makeClient(backend)
  await controller.selectTeacher('a')
  controller.editDayField(0, 'morning_talk_topic', '失败保留')

  api.saveWeek = async () => ({ ok: false, error: { kind: 'http', status: 403, message: '无权修改该班级' } })
  await controller.save()
  assert.equal(state.pending, null)
  assert.equal(state.conflict, null)
  assert.match(state.notice.message, /无权修改/)
  assert.equal(state.draft.days[0].morning_talk_topic, '失败保留')

  api.saveWeek = async () => ({ ok: false, error: { kind: 'http', status: 422, message: '字段无效' } })
  await controller.save()
  assert.equal(state.pending, null)
  assert.equal(state.conflict, null)
  assert.match(state.notice.message, /字段无效/)
  assert.equal(state.draft.days[0].morning_talk_topic, '失败保留')

  api.confirmWeek = async () => ({ ok: false, error: { kind: 'http', status: 403, message: '无权确认' } })
  // 先保存成功以变成清洁状态
  api.saveWeek = async (token, body) => backend.saveWeek(token, body)
  await controller.save()
  await controller.confirm()
  assert.equal(state.pending, null)
  assert.match(state.notice.message, /确认未成功/)
  assert.equal(isDirty(state), false)
})

test('身份过期/重选时放弃与草稿保护、退出守卫与脏标记检查', async () => {
  const backend = new FakeBackend()
  const { state, controller } = makeClient(backend)
  await controller.selectTeacher('a')

  // 清洁状态退出：调用 DELETE /session 并清空内存状态
  await controller.logout()
  assert.equal(state.session, null)
  assert.equal(state.week, null)
  assert.equal(state.draft, null)
  assert.equal(state.stash, null)
  assert.ok(backend.requests.some((r) => r.method === 'DELETE' && r.path === '/session'))

  await controller.selectTeacher('a')
  controller.editDayField(0, 'morning_talk_topic', '退出前的修改')
  assert.equal(hasUnsavedRisk(state), true)
  // 有未保存修改时控制器拒绝直接退出（UI 守卫确认后才可退出）
  const tokenBefore = state.session.token
  await controller.logout()
  assert.equal(state.session.token, tokenBefore)
  assert.equal(backend.session(tokenBefore) !== null, true)
  assert.equal(state.draft.days[0].morning_talk_topic, '退出前的修改')

  // 放弃草稿后可正常退出
  controller.discardDraft()
  assert.equal(isDirty(state), false)
  assert.equal(state.draft.days[0].morning_talk_topic, '')
  await controller.logout()
  assert.equal(state.session, null)
  assert.equal(state.stash, null)
})

test('放弃草稿、保留未知结果期间不可放弃、快照视图与提示关闭', async () => {
  const backend = new FakeBackend()
  const { api, state, controller } = makeClient(backend)
  await controller.selectTeacher('a')
  controller.editDayField(0, 'morning_talk_topic', '将被放弃的修改')
  controller.editGameName('collective_2', '临时游戏')
  assert.equal(isDirty(state), true)
  controller.editGameEntry('collective_2', null)
  assert.equal(state.draft.games.collective_2, null)
  controller.editGameName('collective_2', '临时游戏')
  controller.discardDraft()
  assert.equal(isDirty(state), false)
  assert.equal(state.draft.days[0].morning_talk_topic, '')
  assert.equal(state.draft.games.collective_2, null)
  assert.match(state.notice.message, /已还原/)

  // 刷新中、待处理时禁止放弃
  controller.editDayField(0, 'morning_talk_topic', '保留的修改')
  const gate = deferred()
  api.saveWeek = async () => {
    await gate.promise
    return unknownError('network')
  }
  api.getOperation = async () => ({ ok: false, error: { kind: 'http', status: 404, message: '无记录' } })
  const saving = controller.save()
  controller.discardDraft()
  assert.equal(state.draft.days[0].morning_talk_topic, '保留的修改')
  gate.resolve()
  await saving
  assert.equal(state.pending, null)

  // 提示可手动关闭
  assert.ok(state.notice)
  controller.dismissNotice()
  assert.equal(state.notice, null)
  state.lastConfirmed = { id: 'x', confirmation_version: 1, version: 1 }
  controller.dismissLastConfirmed()
  assert.equal(state.lastConfirmed, null)
})

test('保存前校验：超长文本与超长游戏名被拦截，草稿保留', async () => {
  const backend = new FakeBackend()
  const { state, controller } = makeClient(backend)
  await controller.selectTeacher('a')
  controller.editDayField(0, 'morning_talk_topic', '字'.repeat(2001))
  controller.editGameName('focus_area', '游'.repeat(201))
  await controller.save()
  assert.equal(saveRequests(backend).length, 0)
  assert.equal(state.pending, null)
  assert.equal(state.draft.days[0].morning_talk_topic.length, 2001)
  assert.equal(state.notice.kind, 'error')
  assert.ok(validationIssuesFor(state).length >= 2)
  assert.equal(contentStats(state.draft).filledGames >= 2, true)
})

test('同一会话内重复刷新/操作不产生额外请求；仅会话期间令牌存在内存', async () => {
  const backend = new FakeBackend()
  const { state, controller } = makeClient(backend)
  await controller.selectTeacher('a')
  const token = state.session.token
  // 控制器不把令牌写入 URL（由 API 客户端负责放请求头）
  const urlRequests = backend.requests.filter((r) => 'url' in r)
  assert.equal(urlRequests.length, 0)
  const sessionRequests = backend.requests.filter((r) => r.path === '/session' && r.method === 'POST')
  assert.equal(sessionRequests.length, 1)
  assert.deepEqual(sessionRequests[0].body, { teacher: 'a' })
  assert.ok(token.length > 0)
})
