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
import { contentEquals } from '../../frontend/src/core/content.ts'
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

async function setupPair(options = {}) {
  const backend = new FakeBackend()
  const today = options.today ?? WEEK
  const a = makeClient(backend, { idPrefix: 0, today })
  const b = makeClient(backend, { idPrefix: 100, today })
  await a.controller.login('join-lin')
  await b.controller.login('join-chen')
  return { backend, a, b }
}

function saveRequests(backend) {
  return backend.requests.filter((r) => r.method === 'POST' && r.path === 'W/save')
}

function confirmRequests(backend) {
  return backend.requests.filter((r) => r.method === 'POST' && r.path === 'W/confirm')
}

test('登录初始空周 v0：动态五天、空槽、未保存不得确认；按天与游戏编辑后保存 v1', async () => {
  const backend = new FakeBackend()
  const client = makeClient(backend, { mode: 'overview' })
  await client.controller.login('join-lin')
  const { state, controller } = client
  assert.equal(state.context.name, '林老师')
  assert.equal(state.context.class_name, '松果班')
  assert.equal(state.selectedTermId, TERM1)
  assert.equal(state.selectedWeekStart, WEEK)
  assert.equal(state.mode, 'overview')
  assert.equal(state.week.version, 0)
  assert.deepEqual(
    state.draft.days.map((d) => d.date),
    ['2026-12-21', '2026-12-22', '2026-12-23', '2026-12-24', '2026-12-25'],
  )
  assert.equal(state.draft.days.every((d) => d.morning_talk_topic === '' && d.group_activity_theme === ''), true)
  assert.deepEqual(state.draft.games, {
    collective_1: null,
    collective_2: null,
    free_choice_1: null,
    focus_area: null,
  })
  assert.equal(state.week.confirmations.length, 0)
  assert.equal(isDirty(state), false)
  assert.equal(statusInfo(state).label, '空周 · 尚未保存')
  assert.equal(canConfirmNow(state), false)
  assert.match(statusInfo(state).label, /尚未保存/)
  assert.equal(hasUnsavedRisk(state), false)

  await controller.confirm()
  assert.equal(confirmRequests(backend).length, 0)
  assert.match(state.notice.message, /尚未保存/)

  controller.editDayField(0, 'morning_talk_topic', '冬天的太阳')
  controller.editGameName('collective_2', '  雪地寻宝  ')
  controller.editGameDate('collective_2', '2026-12-24')
  controller.editGameDate('focus_area', '2026-12-23')
  assert.equal(isDirty(state), true)
  assert.equal(canSaveNow(state), true)
  assert.equal(canConfirmNow(state), false)
  assert.ok(validationIssuesFor(state).some((i) => i.path === 'games.focus_area.name'))

  await controller.save()
  assert.equal(saveRequests(backend).length, 0)
  assert.match(state.notice.message, /游戏名称/)
  assert.equal(state.draft.games.focus_area.date, '2026-12-23')

  controller.editGameName('focus_area', '科学区：冰块实验')
  assert.equal(validationIssuesFor(state).length, 0)
  await controller.save()
  assert.equal(saveRequests(backend).length, 1)
  const body = saveRequests(backend)[0].body
  assert.deepEqual(Object.keys(body).sort(), ['content', 'expected_version', 'request_id'])
  assert.equal(body.expected_version, 0)
  assert.match(body.request_id, /^[0-9a-f-]{36}$/)
  assert.equal(body.content.days[0].morning_talk_topic, '冬天的太阳')
  assert.deepEqual(body.content.games.collective_2, { name: '雪地寻宝', date: '2026-12-24' })
  assert.deepEqual(body.content.games.focus_area, { name: '科学区：冰块实验', date: '2026-12-23' })
  assert.equal(backend.getWeekRecord({ class_id: FAKE.classes.pine.class_id, term_id: TERM1, week_start: WEEK }).version, 1)
  assert.equal(state.week.version, 1)
  assert.equal(isDirty(state), false)
  assert.equal(state.pending, null)
  assert.equal(state.notice.kind, 'success')
  assert.match(state.notice.message, /v1/)
  assert.equal(statusInfo(state).label, '已保存 · v1')

  const count = saveRequests(backend).length
  await controller.save()
  assert.equal(saveRequests(backend).length, count)

  controller.clearGame('collective_2')
  assert.equal(state.draft.games.collective_2, null)
  assert.equal(isDirty(state), true)
  await controller.save()
  assert.equal(state.week.version, 2)
  assert.equal(backend.getWeekRecord({ class_id: FAKE.classes.pine.class_id, term_id: TERM1, week_start: WEEK }).content.games.collective_2, null)
})

test('保存期间继续输入：不重复提交、不覆盖新输入，返回后新输入仍未保存', async () => {
  const backend = new FakeBackend()
  const { api, state, controller } = makeClient(backend)
  await controller.login('join-lin')
  const realSave = api.saveWeek.bind(api)
  const gate = deferred()
  let calls = 0
  api.saveWeek = async (csrf, target, body) => {
    calls += 1
    await gate.promise
    return realSave(csrf, target, body)
  }

  controller.editDayField(0, 'morning_talk_topic', '第一次输入')
  const saving = controller.save()
  assert.equal(state.pending.kind, 'save')
  assert.equal(state.pending.phase, 'inflight')
  assert.equal(statusInfo(state).label, '保存中…')
  assert.equal(canSaveNow(state), false)
  assert.equal(canConfirmNow(state), false)
  assert.equal(canEditContent(state), true)

  controller.editDayField(1, 'group_activity_theme', '保存期间补充的活动')
  assert.equal(state.draft.days[1].group_activity_theme, '保存期间补充的活动')
  await controller.save()
  assert.equal(calls, 1)

  gate.resolve()
  await saving
  assert.equal(calls, 1)
  assert.equal(state.pending, null)
  assert.equal(state.week.version, 1)
  assert.equal(state.draft.days[0].morning_talk_topic, '第一次输入')
  assert.equal(state.draft.days[1].group_activity_theme, '保存期间补充的活动')
  assert.equal(backend.getWeekRecord({ class_id: FAKE.classes.pine.class_id, term_id: TERM1, week_start: WEEK }).content.days[1].group_activity_theme, '')
  assert.equal(isDirty(state), true)
  assert.match(state.notice.message, /新修改尚未保存/)
  assert.equal(canSaveNow(state), true)

  await controller.save()
  assert.equal(state.week.version, 2)
  assert.equal(isDirty(state), false)
  assert.equal(
    backend.getWeekRecord({ class_id: FAKE.classes.pine.class_id, term_id: TERM1, week_start: WEEK }).content.days[1].group_activity_theme,
    '保存期间补充的活动',
  )
})

test('确认流程：只冻结已保存版、不推进版本、不重复确认；历史列表按本次已见摘要合并并可回看旧快照', async () => {
  const { backend, a, b } = await setupPair()

  a.controller.editDayField(0, 'morning_talk_topic', '冬天的太阳')
  await a.controller.save()
  assert.equal(a.state.week.version, 1)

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
  assert.equal(confirmBody.expected_version, 1)
  assert.equal(a.state.week.version, 1)
  assert.equal(a.state.week.confirmations.length, 1)
  const first = a.state.week.confirmations[0]
  assert.equal(first.confirmation_version, 1)
  assert.equal(first.version, 1)
  assert.equal(first.confirmed_by, '林老师')
  assert.match(first.confirmed_at, /T.*(Z|[+-]\d{2}:\d{2})$/)
  assert.equal(a.state.lastConfirmed.id, first.confirmation_id)
  assert.equal(isVersionConfirmed(a.state.week, 1), true)
  assert.equal(canConfirmNow(a.state), false)
  assert.equal(statusInfo(a.state).label, '已确认 · v1')

  await a.controller.confirm()
  assert.equal(confirmRequests(backend).length, 1)

  await b.controller.refresh()
  assert.equal(b.state.week.version, 1)
  assert.equal(b.state.draft.days[0].morning_talk_topic, '冬天的太阳')
  assert.deepEqual(b.state.week.confirmations, a.state.week.confirmations)
  const confCountBefore = backend.requests.filter((r) => r.path === 'W/confirmations').length
  await b.controller.openSnapshot(first.confirmation_id)
  assert.equal(b.state.snapshotView.status, 'ready')
  assert.equal(b.state.snapshotView.snapshot.content.days[0].morning_talk_topic, '冬天的太阳')
  assert.equal(b.state.snapshotView.snapshot.confirmed_by, '林老师')
  assert.equal(backend.requests.filter((r) => r.path === 'W/confirmations').length, confCountBefore + 1)
  b.state.snapshotView.snapshot.content.days[0].morning_talk_topic = '篡改'
  b.controller.closeSnapshot()
  await b.controller.openSnapshot(first.confirmation_id)
  assert.equal(b.state.snapshotView.snapshot.content.days[0].morning_talk_topic, '冬天的太阳')
  assert.equal(b.state.draft.days[0].morning_talk_topic, '冬天的太阳')
  b.controller.closeSnapshot()
  assert.equal(b.state.snapshotView, null)

  // 第二版确认后，旧快照仍可打开
  a.controller.editDayField(0, 'morning_talk_topic', '冬日暖阳（修订）')
  await a.controller.save()
  assert.equal(a.state.week.version, 2)
  await a.controller.confirm()
  assert.equal(a.state.week.version, 2)
  assert.equal(a.state.week.confirmations.length, 2)
  assert.equal(a.state.week.confirmations[0].confirmation_version, 2)
  assert.equal(a.state.week.confirmations[0].version, 2)
  assert.equal(a.state.week.confirmations[1].confirmation_id, first.confirmation_id)
  const secondId = a.state.week.confirmations[0].confirmation_id

  // 上游 GET 只返回最新 confirmation，浏览器按本次已见摘要合并保留旧记录
  await b.controller.refresh()
  assert.equal(b.state.week.version, 2)
  assert.equal(b.state.week.confirmations.length, 2)
  assert.deepEqual(
    b.state.week.confirmations.map((c) => c.confirmation_version),
    [2, 1],
  )
  await b.controller.openSnapshot(first.confirmation_id)
  assert.equal(b.state.snapshotView.snapshot.content.days[0].morning_talk_topic, '冬天的太阳')
  assert.equal(b.state.snapshotView.snapshot.version, 1)
  await b.controller.openSnapshot(secondId)
  assert.equal(b.state.snapshotView.snapshot.content.days[0].morning_talk_topic, '冬日暖阳（修订）')
  assert.equal(b.state.snapshotView.snapshot.version, 2)
  assert.equal(b.state.snapshotView.snapshot.confirmation_version, 2)

  // 新会话只看到上游返回的最新摘要，但按当前权限仍可向上游读取旧快照
  const c = makeClient(backend)
  await c.controller.login('join-chen')
  assert.equal(c.state.week.confirmations.length, 1)
  assert.equal(c.state.week.confirmations[0].confirmation_id, secondId)
  await c.controller.openSnapshot(first.confirmation_id)
  assert.equal(c.state.snapshotView.status, 'ready')
  assert.equal(c.state.snapshotView.snapshot.content.days[0].morning_talk_topic, '冬天的太阳')

  await b.controller.openSnapshot('40000000-0000-4000-8000-999999999999')
  assert.equal(b.state.snapshotView.status, 'error')
  assert.match(b.state.snapshotView.error, /没有找到/)
  b.controller.closeSnapshot()
})

test('验收主流程：甲乙共享周计划、先后保存、确认、二次确认与旧快照不变', async () => {
  const { backend, a, b } = await setupPair()

  a.controller.editDayField(0, 'morning_talk_topic', '冬天的太阳')
  await a.controller.save()
  assert.equal(a.state.week.version, 1)

  await b.controller.refresh()
  assert.equal(b.state.week.version, 1)
  assert.equal(b.state.draft.days[0].morning_talk_topic, '冬天的太阳')
  b.controller.editDayField(1, 'group_activity_theme', '美术活动《暖暖的手套》')
  b.controller.editGameName('collective_2', '雪球接力')
  b.controller.editGameDate('collective_2', '2026-12-24')
  await b.controller.save()
  assert.equal(b.state.week.version, 2)

  await a.controller.refresh()
  assert.equal(a.state.week.version, 2)
  assert.equal(a.state.draft.days[1].group_activity_theme, '美术活动《暖暖的手套》')
  assert.equal(a.state.draft.games.collective_2.name, '雪球接力')
  await a.controller.confirm()
  const firstId = a.state.lastConfirmed.id
  assert.equal(a.state.week.version, 2)
  assert.equal(a.state.week.confirmations[0].confirmation_version, 1)

  await b.controller.refresh()
  assert.equal(b.state.week.confirmations[0].confirmation_id, firstId)
  await a.controller.openSnapshot(firstId)
  await b.controller.openSnapshot(firstId)
  assert.deepEqual(a.state.snapshotView.snapshot.content, b.state.snapshotView.snapshot.content)
  assert.equal(a.state.snapshotView.snapshot.version, 2)
  const frozenFirst = JSON.parse(JSON.stringify(a.state.snapshotView.snapshot))
  a.controller.closeSnapshot()
  b.controller.closeSnapshot()

  a.controller.editDayField(4, 'group_activity_theme', '音乐活动《冬日舞会》')
  await a.controller.save()
  assert.equal(a.state.week.version, 3)
  await a.controller.confirm()
  assert.equal(a.state.week.confirmations.length, 2)
  assert.equal(a.state.week.confirmations[0].confirmation_version, 2)
  await b.controller.refresh()
  await b.controller.openSnapshot(firstId)
  assert.deepEqual(b.state.snapshotView.snapshot, frozenFirst)
  await b.controller.openSnapshot(a.state.lastConfirmed.id)
  assert.equal(b.state.snapshotView.snapshot.content.days[4].group_activity_theme, '音乐活动《冬日舞会》')
  assert.equal(b.state.week.version, 3)
  assert.equal(backend.confirmations.length, 2)
})

test('冲突（非重叠）：保留双方改动，明确处理前不能再次保存或编辑', async () => {
  const { backend, a, b } = await setupPair()

  b.controller.editDayField(1, 'group_activity_theme', '美术活动《暖暖的手套》')
  b.controller.editGameName('collective_2', '雪球接力')
  b.controller.editGameDate('collective_2', '2026-12-24')

  a.controller.editDayField(0, 'morning_talk_topic', '冬天的太阳')
  await a.controller.save()
  assert.equal(a.state.week.version, 1)

  const bDraftBefore = JSON.parse(JSON.stringify(b.state.draft))
  const saveCountBefore = saveRequests(backend).length
  await b.controller.save()
  assert.equal(saveRequests(backend).length, saveCountBefore + 1)
  assert.equal(b.state.conflict.status, 'review')
  assert.equal(b.state.conflict.latest.version, 1)
  assert.equal(b.state.week.version, 0)
  assert.deepEqual(b.state.draft, bDraftBefore)
  assert.equal(isDirty(b.state), true)
  assert.equal(statusInfo(b.state).label, '版本冲突 · 待处理')
  assert.equal(canSaveNow(b.state), false)
  assert.equal(canConfirmNow(b.state), false)
  assert.equal(canEditContent(b.state), false)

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

  assert.equal(b.controller.applyConflictResolution(), true)
  assert.equal(b.state.conflict, null)
  assert.equal(b.state.week.version, 1)
  assert.equal(b.state.draft.days[0].morning_talk_topic, '冬天的太阳')
  assert.equal(b.state.draft.days[1].group_activity_theme, '美术活动《暖暖的手套》')
  assert.deepEqual(b.state.draft.games.collective_2, { name: '雪球接力', date: '2026-12-24' })
  assert.equal(isDirty(b.state), true)
  assert.equal(canSaveNow(b.state), true)

  await b.controller.save()
  assert.equal(b.state.week.version, 2)
  assert.equal(saveRequests(backend).at(-1).body.expected_version, 1)
  assert.equal(backend.getWeekRecord({ class_id: FAKE.classes.pine.class_id, term_id: TERM1, week_start: WEEK }).version, 2)

  await a.controller.refresh()
  assert.equal(a.state.week.version, 2)
  assert.equal(a.state.draft.days[0].morning_talk_topic, '冬天的太阳')
  assert.equal(a.state.draft.days[1].group_activity_theme, '美术活动《暖暖的手套》')
  assert.equal(contentEquals(a.state.draft, b.state.draft), true)
})

test('冲突（同一字段真实差异）：必须逐项选择后才能应用，未选不生效', async () => {
  const { backend, a, b } = await setupPair()

  a.controller.editDayField(0, 'morning_talk_topic', '甲的想法：冬天的阳光')
  a.controller.editDayField(3, 'group_activity_theme', '甲补充的周四活动')
  await a.controller.save()

  b.controller.editDayField(0, 'morning_talk_topic', '乙的想法：冬天的风')
  b.controller.editDayField(2, 'morning_talk_topic', '乙补充的周三晨谈')
  await b.controller.save()

  const conflict = b.state.conflict
  assert.equal(conflict.status, 'review')
  assert.equal(conflict.latest.version, 1)
  assert.deepEqual(conflict.comparison.conflicts.map((f) => f.id), ['day:0:morning_talk_topic'])
  assert.deepEqual(conflict.comparison.localOnly.map((f) => f.id), ['day:2:morning_talk_topic'])
  assert.deepEqual(conflict.comparison.remoteOnly.map((f) => f.id), ['day:3:group_activity_theme'])
  assert.equal(conflict.comparison.conflicts[0].label, '周一 · 晨谈话题')

  assert.equal(b.controller.applyConflictResolution(), false)
  assert.equal(b.state.conflict.status, 'review')
  assert.equal(b.state.conflict.choices['day:0:morning_talk_topic'], undefined)

  b.controller.setConflictChoice('day:0:morning_talk_topic', 'mine')
  assert.equal(b.controller.applyConflictResolution(), true)
  assert.equal(b.state.conflict, null)
  assert.equal(b.state.week.version, 1)
  assert.equal(b.state.draft.days[0].morning_talk_topic, '乙的想法：冬天的风')
  assert.equal(b.state.draft.days[2].morning_talk_topic, '乙补充的周三晨谈')
  assert.equal(b.state.draft.days[3].group_activity_theme, '甲补充的周四活动')

  await b.controller.save()
  assert.equal(b.state.week.version, 2)
  assert.equal(backend.getWeekRecord({ class_id: FAKE.classes.pine.class_id, term_id: TERM1, week_start: WEEK }).content.days[0].morning_talk_topic, '乙的想法：冬天的风')
  await a.controller.refresh()
  assert.equal(a.state.week.version, 2)
  assert.equal(a.state.draft.days[0].morning_talk_topic, '乙的想法：冬天的风')
})

test('冲突处理快捷项：全部采用线上（放弃我的）与全部保留我的', async () => {
  const { backend, a, b } = await setupPair()

  a.controller.editDayField(0, 'morning_talk_topic', '甲的晨谈')
  a.controller.editGameName('focus_area', '阅读区：冬日故事')
  await a.controller.save()

  b.controller.editDayField(0, 'morning_talk_topic', '乙的晨谈')
  b.controller.editGameName('focus_area', '科学区：冰块实验')
  await b.controller.save()
  assert.equal(b.state.conflict.status, 'review')
  assert.equal(b.state.conflict.comparison.conflicts.length, 2)

  b.controller.setAllConflictChoices('theirs')
  assert.equal(b.controller.applyConflictResolution(), true)
  assert.equal(isDirty(b.state), false)
  assert.equal(b.state.week.version, 1)
  assert.equal(b.state.draft.days[0].morning_talk_topic, '甲的晨谈')
  assert.equal(b.state.draft.games.focus_area.name, '阅读区：冬日故事')
  assert.equal(canSaveNow(b.state), false)

  a.controller.editDayField(0, 'morning_talk_topic', '甲第二次修改')
  await a.controller.save()
  await b.controller.refresh()
  assert.equal(b.state.week.version, 2)
  b.controller.editDayField(0, 'morning_talk_topic', '乙第二次修改')
  b.controller.editDayField(4, 'morning_talk_topic', '乙的周五晨谈')
  a.controller.editDayField(0, 'morning_talk_topic', '甲第三次修改')
  await a.controller.save()
  await b.controller.save()
  assert.equal(b.state.conflict.status, 'review')
  assert.equal(b.state.conflict.comparison.conflicts.length, 1)
  assert.equal(b.state.conflict.comparison.localOnly.length, 1)
  b.controller.setAllConflictChoices('mine')
  assert.equal(b.controller.applyConflictResolution(), true)
  assert.equal(b.state.draft.days[0].morning_talk_topic, '乙第二次修改')
  assert.equal(b.state.draft.days[4].morning_talk_topic, '乙的周五晨谈')
  await b.controller.save()
  assert.equal(b.state.week.version, 4)
  assert.equal(backend.getWeekRecord({ class_id: FAKE.classes.pine.class_id, term_id: TERM1, week_start: WEEK }).version, 4)
})

test('冲突弹窗放弃我的修改；双方改成相同内容不算冲突', async () => {
  const { backend, a, b } = await setupPair()
  a.controller.editDayField(0, 'morning_talk_topic', '甲的更新')
  await a.controller.save()
  b.controller.editDayField(0, 'morning_talk_topic', '乙的更新')
  b.controller.editDayField(1, 'morning_talk_topic', '乙的另一处')
  await b.controller.save()
  assert.equal(b.state.conflict.status, 'review')
  b.controller.takeLatest()
  assert.equal(b.state.conflict, null)
  assert.equal(b.state.week.version, 1)
  assert.equal(b.state.draft.days[0].morning_talk_topic, '甲的更新')
  assert.equal(isDirty(b.state), false)
  assert.equal(contentEquals(b.state.draft, backend.getWeekRecord({ class_id: FAKE.classes.pine.class_id, term_id: TERM1, week_start: WEEK }).content), true)

  // 相同内容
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

test('冲突时获取最新版本失败：保留草稿进入错误态，可重试获取', async () => {
  const { backend, a, b } = await setupPair()
  a.controller.editDayField(0, 'morning_talk_topic', '甲的更新')
  await a.controller.save()
  b.controller.editDayField(1, 'morning_talk_topic', '乙的更新')

  const realGetWeek = b.api.getWeek
  let failOnce = true
  b.api.getWeek = async (csrf, target) => {
    if (failOnce) {
      failOnce = false
      return unknownError('network', '网络断开')
    }
    return realGetWeek(csrf, target)
  }
  await b.controller.save()
  assert.equal(b.state.conflict.status, 'error')
  assert.match(b.state.conflict.message, /网络/)
  assert.equal(b.state.draft.days[1].morning_talk_topic, '乙的更新')
  assert.equal(canSaveNow(b.state), false)
  assert.equal(canEditContent(b.state), false)
  assert.equal(b.controller.applyConflictResolution(), false)

  await b.controller.retryConflictFetch()
  assert.equal(b.state.conflict.status, 'review')
  assert.equal(b.state.conflict.latest.version, 1)
  assert.equal(b.controller.applyConflictResolution(), true)
  assert.equal(b.state.draft.days[0].morning_talk_topic, '甲的更新')
  assert.equal(b.state.draft.days[1].morning_talk_topic, '乙的更新')
  await b.controller.save()
  assert.equal(b.state.week.version, 2)
})

test('主动刷新：清洁时更新；脏草稿时保留并进入差异处理；无推送说明', async () => {
  const { backend, a, b } = await setupPair()

  await b.controller.refresh()
  assert.equal(b.state.week.version, 0)
  assert.equal(b.state.draft.days[0].morning_talk_topic, '')
  assert.match(b.state.notice.message, /最新保存版本/)

  a.controller.editDayField(0, 'morning_talk_topic', '甲的更新')
  await a.controller.save()
  b.controller.editDayField(1, 'morning_talk_topic', '乙的草稿')
  await b.controller.refresh()
  assert.equal(b.state.conflict.status, 'review')
  assert.equal(b.state.conflict.latest.version, 1)
  assert.equal(b.state.draft.days[1].morning_talk_topic, '乙的草稿')
  assert.equal(b.state.week.version, 0)

  b.controller.takeLatest()
  assert.equal(b.state.conflict, null)
  assert.equal(b.state.week.version, 1)
  assert.equal(b.state.draft.days[0].morning_talk_topic, '甲的更新')

  b.controller.editDayField(1, 'morning_talk_topic', '乙的新草稿')
  await a.controller.refresh()
  await a.controller.confirm()
  await b.controller.refresh()
  assert.equal(b.state.conflict, null)
  assert.equal(b.state.week.version, 1)
  assert.equal(b.state.week.confirmations.length, 1)
  assert.equal(b.state.draft.days[1].morning_talk_topic, '乙的新草稿')
  assert.equal(isDirty(b.state), true)
  assert.match(b.state.notice.message, /未保存修改已保留/)

  const realGetWeek = b.api.getWeek
  b.api.getWeek = async () => unknownError('network', '网络断开')
  await b.controller.refresh()
  assert.equal(b.state.draft.days[1].morning_talk_topic, '乙的新草稿')
  assert.equal(b.state.week.version, 1)
  assert.equal(b.state.refreshing, false)
  assert.match(b.state.notice.message, /刷新失败/)
  b.api.getWeek = realGetWeek
  assert.equal(backend.confirmations.length, 1)
})

test('未知结果（保存已生效但响应丢失）：保留原编号查原操作，不自动重发', async () => {
  const backend = new FakeBackend()
  const { api, state, controller } = makeClient(backend)
  await controller.login('join-lin')
  controller.editDayField(0, 'morning_talk_topic', '网络波动时的修改')

  const realSave = api.saveWeek.bind(api)
  let postCalls = 0
  let sentBody = null
  api.saveWeek = async (csrf, target, body) => {
    postCalls += 1
    sentBody = body
    realSave(csrf, target, body)
    return unknownError('network')
  }
  const queriedIds = []
  const realGetOp = api.getOperation.bind(api)
  api.getOperation = async (csrf, target, requestId) => {
    queriedIds.push(requestId)
    return realGetOp(csrf, target, requestId)
  }

  await controller.save()
  assert.equal(postCalls, 1)
  assert.deepEqual(queriedIds, [sentBody.request_id])
  assert.equal(state.pending, null)
  assert.equal(state.week.version, 1)
  assert.equal(state.draft.days[0].morning_talk_topic, '网络波动时的修改')
  assert.equal(isDirty(state), false)
  assert.equal(state.notice.kind, 'success')
  assert.match(state.notice.message, /已核实：保存成功/)
  assert.equal(backend.getWeekRecord({ class_id: FAKE.classes.pine.class_id, term_id: TERM1, week_start: WEEK }).version, 1)
})

test('未知结果（未生效且查询 404）：保留输入，可显式重新保存', async () => {
  const backend = new FakeBackend()
  const { api, state, controller } = makeClient(backend)
  await controller.login('join-lin')
  controller.editDayField(0, 'morning_talk_topic', '没有保存成功的修改')

  const realSave = api.saveWeek.bind(api)
  const realGetOp = api.getOperation.bind(api)
  let firstRequestId = null
  let postCalls = 0
  const queried = []
  api.saveWeek = async (csrf, target, body) => {
    postCalls += 1
    if (postCalls === 1) {
      firstRequestId = body.request_id
      return unknownError('network')
    }
    return realSave(csrf, target, body)
  }
  api.getOperation = async (csrf, target, requestId) => {
    queried.push(requestId)
    return realGetOp(csrf, target, requestId)
  }
  await controller.save()
  assert.equal(postCalls, 1)
  assert.deepEqual(queried, [firstRequestId])
  assert.equal(state.pending, null)
  assert.equal(state.week.version, 0)
  assert.equal(backend.getWeekRecord({ class_id: FAKE.classes.pine.class_id, term_id: TERM1, week_start: WEEK }), null)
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
  assert.equal(state.week.version, 1)
  assert.equal(isDirty(state), false)
})

test('未知结果且核实也失败：保留原编号与输入、锁定重复提交，手动重查后成功', async () => {
  const backend = new FakeBackend()
  const { api, state, controller } = makeClient(backend)
  await controller.login('join-lin')
  controller.editDayField(0, 'morning_talk_topic', '断网期间的输入')
  controller.editDayField(1, 'morning_talk_topic', '另一处修改')

  const realSave = api.saveWeek.bind(api)
  const realGetOp = api.getOperation.bind(api)
  let postCalls = 0
  let sentBody = null
  api.saveWeek = async (csrf, target, body) => {
    postCalls += 1
    sentBody = body
    realSave(csrf, target, body)
    return unknownError('network')
  }
  const opCalls = []
  let opOffline = true
  api.getOperation = async (csrf, target, requestId) => {
    opCalls.push(requestId)
    if (opOffline) return unknownError('network', '网络仍不可用')
    return realGetOp(csrf, target, requestId)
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
  assert.equal(state.week.version, 0)
  assert.equal(statusInfo(state).label, '结果待核实')
  assert.equal(hasUnsavedRisk(state), true)
  assert.match(state.notice.message, /不会重复提交/)

  assert.equal(canEditContent(state), false)
  assert.equal(canSaveNow(state), false)
  controller.editDayField(2, 'morning_talk_topic', '不应生效的编辑')
  assert.equal(state.draft.days[2].morning_talk_topic, '')
  await controller.save()
  assert.equal(postCalls, 1)
  assert.equal(saveRequests(backend).length, 1)

  opOffline = false
  await controller.reconcilePending()
  assert.equal(opCalls.length, 2)
  assert.equal(opCalls[0], sentBody.request_id)
  assert.equal(opCalls[1], sentBody.request_id)
  assert.equal(postCalls, 1)
  assert.equal(state.pending, null)
  assert.equal(state.week.version, 1)
  assert.equal(isDirty(state), false)
  assert.equal(state.draft.days[0].morning_talk_topic, '断网期间的输入')
  assert.equal(state.draft.days[1].morning_talk_topic, '另一处修改')
  assert.match(state.notice.message, /已核实：保存成功/)
})

test('未知结果类型不一致：保留原编号并提示，不覆盖当前草稿', async () => {
  const backend = new FakeBackend()
  const { api, state, controller } = makeClient(backend)
  await controller.login('join-lin')
  controller.editDayField(0, 'morning_talk_topic', '类型校验')
  api.saveWeek = async () => unknownError('network')
  api.getOperation = async () => ({
    ok: true,
    data: { kind: 'confirm', result: { confirmation_id: '40000000-0000-4000-8000-000000000001', confirmation_version: 1, version: 1, confirmed_by: '林老师', confirmed_at: '2026-12-21T08:00:00+08:00', content: state.draft } },
  })
  await controller.save()
  assert.ok(state.pending)
  assert.equal(state.pending.phase, 'unknown')
  assert.match(state.pending.error, /不一致/)
  assert.match(state.notice.message, /已恢复|类型不一致|请勿重复提交/)
  assert.equal(state.draft.days[0].morning_talk_topic, '类型校验')
})

test('未知结果的服务端 5xx 同样先查原操作，不误报成功；可显式重试', async () => {
  const backend = new FakeBackend()
  const { api, state, controller } = makeClient(backend)
  await controller.login('join-lin')
  controller.editDayField(0, 'morning_talk_topic', '服务端错误')
  const realSave = api.saveWeek.bind(api)
  let postCalls = 0
  api.saveWeek = async () => {
    postCalls += 1
    return unknownError('server', '服务暂时不可用。')
  }
  let opCalls = 0
  api.getOperation = async () => {
    opCalls += 1
    return { ok: false, error: { kind: 'http', status: 404, message: '未找到操作记录' } }
  }
  await controller.save()
  assert.equal(postCalls, 1)
  assert.equal(opCalls, 1)
  assert.equal(state.pending, null)
  assert.equal(state.week.version, 0)
  assert.equal(state.draft.days[0].morning_talk_topic, '服务端错误')
  assert.match(state.notice.message, /未生效/)

  api.saveWeek = async (csrf, target, body) => {
    postCalls += 1
    return realSave(csrf, target, body)
  }
  await controller.save()
  assert.equal(postCalls, 2)
  assert.equal(state.week.version, 1)
})

test('确认结果未知：查原操作拿回 Snapshot，只记一次确认', async () => {
  const backend = new FakeBackend()
  const { api, state, controller } = makeClient(backend)
  await controller.login('join-lin')
  controller.editDayField(0, 'morning_talk_topic', '确认测试')
  await controller.save()
  assert.equal(state.week.version, 1)

  const realConfirm = api.confirmWeek.bind(api)
  let postCalls = 0
  api.confirmWeek = async (csrf, target, body) => {
    postCalls += 1
    realConfirm(csrf, target, body)
    return unknownError('timeout', '请求超时，未收到服务响应。')
  }
  await controller.confirm()
  assert.equal(postCalls, 1)
  assert.equal(state.pending, null)
  assert.equal(state.week.version, 1)
  assert.equal(state.week.confirmations.length, 1)
  assert.equal(state.week.confirmations[0].confirmed_by, '林老师')
  assert.ok(state.lastConfirmed)
  assert.equal(state.lastConfirmed.id, state.week.confirmations[0].confirmation_id)
  assert.equal(backend.confirmations.length, 1)
  assert.match(state.notice.message, /已核实：确认成功/)
  assert.equal(canConfirmNow(state), false)

  await controller.openSnapshot(state.lastConfirmed.id)
  assert.equal(state.snapshotView.status, 'ready')
  assert.equal(state.snapshotView.snapshot.version, 1)
})

test('确认结果未知且核实失败：保留原编号，重查后成功，不重复确认', async () => {
  const backend = new FakeBackend()
  const { api, state, controller } = makeClient(backend)
  await controller.login('join-lin')
  controller.editDayField(0, 'morning_talk_topic', '确认未知测试')
  await controller.save()
  const realConfirm = api.confirmWeek.bind(api)
  const realGetOp = api.getOperation.bind(api)
  let postCalls = 0
  let sentId = null
  api.confirmWeek = async (csrf, target, body) => {
    postCalls += 1
    sentId = body.request_id
    realConfirm(csrf, target, body)
    return unknownError('network')
  }
  let offline = true
  const opIds = []
  api.getOperation = async (csrf, target, requestId) => {
    opIds.push(requestId)
    if (offline) return unknownError('network')
    return realGetOp(csrf, target, requestId)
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
  assert.equal(backend.confirmations.length, 1)
  assert.equal(state.week.version, 1)
})

test('确认冲突（版本已被他人推进）：载入最新版本并提示核对', async () => {
  const { backend, a, b } = await setupPair()
  a.controller.editDayField(0, 'morning_talk_topic', '甲的 v1')
  await a.controller.save()
  await b.controller.refresh()
  assert.equal(b.state.week.version, 1)

  a.controller.editDayField(1, 'morning_talk_topic', '甲的 v2')
  await a.controller.save()
  assert.equal(a.state.week.version, 2)

  await b.controller.confirm()
  assert.equal(confirmRequests(backend).length, 1)
  assert.equal(b.state.pending, null)
  assert.equal(b.state.week.version, 2)
  assert.equal(b.state.draft.days[0].morning_talk_topic, '甲的 v1')
  assert.equal(b.state.draft.days[1].morning_talk_topic, '甲的 v2')
  assert.equal(isDirty(b.state), false)
  assert.equal(b.state.conflict, null)
  assert.equal(backend.confirmations.length, 0)
  assert.match(b.state.notice.message, /确认未成功/)
  assert.equal(canConfirmNow(b.state), true)

  await b.controller.confirm()
  assert.equal(b.state.week.version, 2)
  assert.equal(b.state.week.confirmations.length, 1)
  assert.equal(b.state.week.confirmations[0].version, 2)
  assert.equal(b.state.week.confirmations[0].confirmed_by, '陈老师')
})

test('确认 409 且版本未变化（如请求编号冲突）：展示服务端原因，不误称已载入新版本', async () => {
  const backend = new FakeBackend()
  const { api, state, controller } = makeClient(backend)
  await controller.login('join-lin')
  controller.editDayField(0, 'morning_talk_topic', '请求编号冲突测试')
  await controller.save()
  const realConfirm = api.confirmWeek.bind(api)
  let calls = 0
  api.confirmWeek = async (csrf, target, body) => {
    calls += 1
    if (calls === 1) {
      return {
        ok: false,
        error: { kind: 'http', status: 409, message: '请求编号已被使用或请求内容不一致' },
      }
    }
    return realConfirm(csrf, target, body)
  }
  await controller.confirm()
  assert.equal(calls, 1)
  assert.equal(state.week.version, 1)
  assert.equal(state.week.confirmations.length, 0)
  assert.equal(state.notice.kind, 'error')
  assert.match(state.notice.message, /请求编号已被使用/)
  assert.equal(canConfirmNow(state), true)

  await controller.confirm()
  assert.equal(calls, 2)
  assert.equal(state.week.confirmations.length, 1)
})

test('确认冲突（该版本已被对方确认）：服务端返回已有快照时不重复生成', async () => {
  const { backend, a, b } = await setupPair()
  a.controller.editDayField(0, 'morning_talk_topic', '先保存再确认')
  await a.controller.save()
  await b.controller.refresh()
  assert.equal(b.state.week.version, 1)
  assert.equal(b.state.week.confirmations.length, 0)
  await a.controller.confirm()
  assert.equal(backend.confirmations.length, 1)
  const firstId = a.state.week.confirmations[0].confirmation_id

  // 乙未刷新直接确认同一 v1：上游返回已有确认快照，不重复生成
  await b.controller.confirm()
  assert.equal(backend.confirmations.length, 1)
  assert.equal(b.state.week.version, 1)
  assert.equal(b.state.week.confirmations.length, 1)
  assert.equal(b.state.week.confirmations[0].confirmation_id, firstId)
  assert.equal(b.state.lastConfirmed.id, firstId)
  assert.equal(isVersionConfirmed(b.state.week, 1), true)
  assert.equal(canConfirmNow(b.state), false)
})

test('确认期间继续输入：成功后新输入保留为未保存修改；冲突时进入差异处理', async () => {
  const { backend, a, b } = await setupPair()
  a.controller.editDayField(0, 'morning_talk_topic', 'v1 内容')
  await a.controller.save()
  await a.controller.refresh()

  const realConfirm = a.api.confirmWeek.bind(a.api)
  const gate = deferred()
  let confirmCalls = 0
  a.api.confirmWeek = async (csrf, target, body) => {
    confirmCalls += 1
    await gate.promise
    return realConfirm(csrf, target, body)
  }
  const pendingConfirm = a.controller.confirm()
  assert.equal(a.state.pending.kind, 'confirm')
  a.controller.editDayField(1, 'morning_talk_topic', '确认期间的新输入')
  await a.controller.confirm()
  assert.equal(confirmCalls, 1)
  gate.resolve()
  await pendingConfirm
  assert.equal(a.state.week.version, 1)
  assert.equal(a.state.week.confirmations.length, 1)
  assert.equal(a.state.week.confirmations[0].version, 1)
  assert.equal(a.state.draft.days[1].morning_talk_topic, '确认期间的新输入')
  assert.equal(isDirty(a.state), true)
  assert.equal(a.state.lastConfirmed.version, 1)

  // 情况二：确认请求期间对方保存了新版本，同时本地有新输入
  await b.controller.refresh()
  b.controller.editDayField(2, 'morning_talk_topic', '乙保存的 v2')
  await b.controller.save()
  assert.equal(b.state.week.version, 2)
  a.controller.discardDraft()
  await a.controller.refresh()
  assert.equal(isDirty(a.state), false)
  assert.equal(a.state.week.version, 2)
  assert.equal(isVersionConfirmed(a.state.week, 2), false)

  await b.controller.refresh()
  b.controller.editDayField(4, 'morning_talk_topic', '乙保存的 v3')
  const gate2 = deferred()
  a.api.confirmWeek = async (csrf, target, body) => {
    await gate2.promise
    return realConfirm(csrf, target, body)
  }
  const pendingConfirm2 = a.controller.confirm()
  a.controller.editDayField(3, 'morning_talk_topic', '甲在确认期间的输入')
  await b.controller.save()
  assert.equal(b.state.week.version, 3)
  gate2.resolve()
  await pendingConfirm2
  assert.equal(a.state.conflict.status, 'review')
  assert.equal(a.state.conflict.latest.version, 3)
  assert.equal(a.state.draft.days[3].morning_talk_topic, '甲在确认期间的输入')
  assert.equal(a.state.draft.days[2].morning_talk_topic, '乙保存的 v2')
  assert.equal(a.state.conflict.comparison.conflicts.length, 0)
  assert.equal(a.controller.applyConflictResolution(), true)
  assert.equal(a.state.week.version, 3)
  assert.equal(a.state.draft.days[3].morning_talk_topic, '甲在确认期间的输入')
  assert.equal(a.state.draft.days[4].morning_talk_topic, '乙保存的 v3')
  await a.controller.save()
  assert.equal(a.state.week.version, 4)
  assert.equal(backend.getWeekRecord({ class_id: FAKE.classes.pine.class_id, term_id: TERM1, week_start: WEEK }).version, 4)
})

test('各类确定失败（403/422/400）保留草稿并展示服务端信息，不进入冲突', async () => {
  const backend = new FakeBackend()
  const { api, state, controller } = makeClient(backend)
  await controller.login('join-lin')
  controller.editDayField(0, 'morning_talk_topic', '失败保留')
  const realSave = api.saveWeek.bind(api)
  const realConfirm = api.confirmWeek.bind(api)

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

  api.saveWeek = realSave
  api.confirmWeek = async () => ({ ok: false, error: { kind: 'http', status: 403, message: '无权确认' } })
  await controller.save()
  assert.equal(state.week.version, 1)
  await controller.confirm()
  assert.equal(state.pending, null)
  assert.equal(state.week.version, 1)
  assert.equal(state.week.confirmations.length, 0)
  assert.match(state.notice.message, /确认未成功/)
  assert.equal(isDirty(state), false)

  // 恢复真实确认后可正常确认
  api.confirmWeek = realConfirm
  await controller.confirm()
  assert.equal(state.week.confirmations.length, 1)
})

test('放弃草稿、保留未知结果期间不可放弃、快照视图与提示关闭', async () => {
  const backend = new FakeBackend()
  const { api, state, controller } = makeClient(backend)
  await controller.login('join-lin')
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
  await controller.login('join-lin')
  controller.editDayField(0, 'morning_talk_topic', '字'.repeat(2001))
  controller.editGameName('focus_area', '游'.repeat(201))
  await controller.save()
  assert.equal(saveRequests(backend).length, 0)
  assert.equal(state.pending, null)
  assert.equal(state.draft.days[0].morning_talk_topic.length, 2001)
  assert.equal(state.notice.kind, 'error')
  assert.ok(validationIssuesFor(state).length >= 2)
})
