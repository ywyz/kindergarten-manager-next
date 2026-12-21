import test from 'node:test'
import assert from 'node:assert/strict'
import {
  parseContext,
  parseOperationResult,
  parseSnapshot,
  parseSummary,
  parseWeek,
  parseWeekContent,
} from '../../frontend/src/core/parse.ts'
import { FAKE, emptyContent, makeInitialContent, makeInitialWeek } from './fake-api.mjs'

const TARGET = {
  class_id: FAKE.classes.pine.class_id,
  term_id: FAKE.terms.first.term_id,
  week_start: '2027-03-01',
}

function contextRaw(overrides = {}) {
  return {
    teacher_id: FAKE.teachers.lin.teacher_id,
    name: '林老师',
    school: '青松幼儿园',
    class_id: FAKE.classes.pine.class_id,
    class_name: '松果班',
    classes: [
      { class_id: FAKE.classes.pine.class_id, display_name: '松果班' },
      { class_id: FAKE.classes.maple.class_id, display_name: '枫叶班' },
    ],
    terms: [FAKE.terms.first, FAKE.terms.second],
    csrf: 'csrf-value',
    ...overrides,
  }
}

test('parseContext：完整 Context 与未绑班形态', () => {
  const bound = parseContext(contextRaw())
  assert.ok(bound)
  assert.equal(bound.class_id, FAKE.classes.pine.class_id)
  assert.equal(bound.terms.length, 2)
  assert.equal(bound.classes.length, 2)
  assert.equal(bound.csrf, 'csrf-value')

  const unbound = parseContext(
    contextRaw({ class_id: null, class_name: null, terms: [] }),
  )
  assert.ok(unbound)
  assert.equal(unbound.class_id, null)
  assert.equal(unbound.class_name, null)
  assert.deepEqual(unbound.terms, [])

  assert.equal(parseContext(contextRaw({ class_id: null, class_name: null, terms: [FAKE.terms.first] })), null)
  assert.equal(parseContext(contextRaw({ class_id: null, class_name: '松果班', terms: [] })), null)
  assert.equal(parseContext(contextRaw({ class_name: null })), null)
  assert.equal(parseContext(contextRaw({ teacher_id: 'not-uuid' })), null)
  assert.equal(parseContext(contextRaw({ csrf: '' })), null)
  assert.equal(parseContext(contextRaw({ name: '  ' })), null)
  assert.equal(parseContext(contextRaw({ terms: [{ ...FAKE.terms.first, start_date: '2027-01-30' }] })), null)
  assert.equal(parseContext(contextRaw({ terms: [{ ...FAKE.terms.first, end_date: '2026-08-01' }] })), null)
  assert.equal(parseContext(contextRaw({ classes: [{ class_id: 'x', display_name: '班' }] })), null)
  assert.equal(parseContext(null), null)
})

test('parseWeekContent：补齐五天与四槽、null 文本转空串、非连续日期按序补齐', () => {
  const sparse = parseWeekContent(
    {
      days: [
        { date: '2027-03-04', morning_talk_topic: null, group_activity_theme: '音乐活动《春雨》' },
        { date: '2027-03-01', morning_talk_topic: '三月的风' },
      ],
      games: {
        collective_2: { name: '寻宝', date: null },
        focus_area: null,
      },
    },
    '2027-03-01',
  )
  assert.ok(sparse)
  assert.deepEqual(sparse.days.map((d) => d.date), [
    '2027-03-01',
    '2027-03-02',
    '2027-03-03',
    '2027-03-04',
    '2027-03-05',
  ])
  assert.equal(sparse.days[0].morning_talk_topic, '三月的风')
  assert.equal(sparse.days[0].group_activity_theme, '')
  assert.equal(sparse.days[1].morning_talk_topic, '')
  assert.equal(sparse.days[3].morning_talk_topic, '')
  assert.equal(sparse.days[3].group_activity_theme, '音乐活动《春雨》')
  assert.deepEqual(sparse.games, {
    collective_1: null,
    collective_2: { name: '寻宝', date: null },
    free_choice_1: null,
    focus_area: null,
  })

  const empty = parseWeekContent({ days: [], games: {} }, '2027-03-01')
  assert.ok(empty)
  assert.equal(empty.days.length, 5)
  assert.equal(empty.days.every((d) => d.morning_talk_topic === '' && d.group_activity_theme === ''), true)
  assert.equal(Object.values(empty.games).every((entry) => entry === null), true)

  const missing = parseWeekContent({}, '2027-03-01')
  assert.ok(missing)
  assert.equal(missing.days.length, 5)
})

test('parseWeekContent：拒绝未知字段、越界日期、重复日期与超长文本', () => {
  const base = emptyContent('2027-03-01')
  assert.ok(parseWeekContent(base, '2027-03-01'))

  const extraContent = { ...base, extra: true }
  assert.equal(parseWeekContent(extraContent, '2027-03-01'), null)

  const extraDay = emptyContent('2027-03-01')
  extraDay.days[0].note = '未知'
  assert.equal(parseWeekContent(extraDay, '2027-03-01'), null)

  const outOfWeek = emptyContent('2027-03-01')
  outOfWeek.days[0].date = '2027-03-08'
  assert.equal(parseWeekContent(outOfWeek, '2027-03-01'), null)

  const duplicate = emptyContent('2027-03-01')
  duplicate.days[1].date = '2027-03-01'
  assert.equal(parseWeekContent(duplicate, '2027-03-01'), null)

  const tooLong = emptyContent('2027-03-01')
  tooLong.days[0].morning_talk_topic = '字'.repeat(2001)
  assert.equal(parseWeekContent(tooLong, '2027-03-01'), null)

  const unknownGame = { days: [], games: { ...emptyContent('2027-03-01').games, extra_game: null } }
  assert.equal(parseWeekContent(unknownGame, '2027-03-01'), null)

  const extraGameEntry = {
    days: [],
    games: { collective_1: { name: '游戏', date: null, extra: 1 } },
  }
  assert.equal(parseWeekContent(extraGameEntry, '2027-03-01'), null)

  const badGameDate = {
    days: [],
    games: { collective_1: { name: '游戏', date: '2027-03-08' } },
  }
  assert.equal(parseWeekContent(badGameDate, '2027-03-01'), null)

  const tooLongName = {
    days: [],
    games: { collective_1: { name: '游'.repeat(201), date: null } },
  }
  assert.equal(parseWeekContent(tooLongName, '2027-03-01'), null)

  assert.equal(parseWeekContent(base, '2027-03-02'), null)
  assert.equal(parseWeekContent({ days: 'x', games: {} }, '2027-03-01'), null)
  assert.equal(parseWeekContent({ days: Array(6).fill(base.days[0]), games: {} }, '2027-03-01'), null)
})

test('parseWeek：校验目标一致、确认摘要，并把 UUID/缺失确认人归一为搭班老师', () => {
  const raw = {
    ...makeInitialWeek(TARGET.week_start, {
      term_id: TARGET.term_id,
      class_id: TARGET.class_id,
      version: 0,
      content: emptyContent(TARGET.week_start),
    }),
    confirmations: [
      {
        confirmation_id: '40000000-0000-4000-8000-000000000001',
        confirmation_version: 2,
        version: 3,
        confirmed_by: '陈老师',
        confirmed_at: '2027-03-01T08:00:00+08:00',
      },
      {
        confirmation_id: '40000000-0000-4000-8000-000000000002',
        confirmation_version: 1,
        version: 2,
        confirmed_by: FAKE.teachers.lin.teacher_id,
        confirmed_at: '2027-03-01T08:01:00+08:00',
      },
      {
        confirmation_id: '40000000-0000-4000-8000-000000000003',
        confirmation_version: 0 + 0,
        version: 1,
        confirmed_by: null,
        confirmed_at: '2027-03-01T08:02:00+08:00',
      },
    ],
  }
  // 第三条 confirmation_version 为 0 无效，应拒绝整个响应
  assert.equal(parseWeek(raw, TARGET), null)

  raw.confirmations[2].confirmation_version = 1
  raw.confirmations[2].confirmation_id = '40000000-0000-4000-8000-000000000003'
  const parsed = parseWeek(raw, TARGET)
  assert.ok(parsed)
  assert.equal(parsed.version, 0)
  assert.equal(parsed.confirmations[0].confirmed_by, '陈老师')
  assert.equal(parsed.confirmations[1].confirmed_by, '搭班老师')
  assert.equal(parsed.confirmations[2].confirmed_by, '搭班老师')
  assert.equal(parsed.content.days.length, 5)

  const mismatchClass = { ...raw, class_id: FAKE.classes.maple.class_id }
  assert.equal(parseWeek(mismatchClass, TARGET), null)
  const mismatchTerm = { ...raw, term_id: FAKE.terms.second.term_id }
  assert.equal(parseWeek(mismatchTerm, TARGET), null)
  const mismatchWeek = { ...raw, week_start: '2027-03-08' }
  assert.equal(parseWeek(mismatchWeek, TARGET), null)
  assert.equal(parseWeek({ ...raw, version: -1 }, TARGET), null)
  assert.equal(parseWeek({ ...raw, version: 1.5 }, TARGET), null)
  assert.equal(parseWeek({ ...raw, confirmations: undefined }, TARGET), null)
  assert.equal(parseWeek({ ...raw, term_name: '' }, TARGET), null)

  const badConfirmation = {
    ...raw,
    confirmations: [{ ...raw.confirmations[0], confirmation_id: 'bad-id' }],
  }
  assert.equal(parseWeek(badConfirmation, TARGET), null)
})

test('parseSummary 与 parseSnapshot：严格字段与动态日期', () => {
  const summary = parseSummary({
    confirmation_id: '40000000-0000-4000-8000-000000000001',
    confirmation_version: 1,
    version: 1,
    confirmed_by: ' 林老师 ',
    confirmed_at: '2027-03-01T08:00:00+08:00',
  })
  assert.equal(summary.confirmed_by, '林老师')
  assert.equal(summary.confirmation_version, 1)

  const snapshotRaw = {
    confirmation_id: '40000000-0000-4000-8000-000000000001',
    confirmation_version: 1,
    version: 2,
    confirmed_by: '林老师',
    confirmed_at: '2027-03-01T08:00:00+08:00',
    content: makeInitialContent(TARGET.week_start),
    class_id: FAKE.classes.pine.class_id,
    extra_upstream_field: 'ignored',
  }
  const snapshot = parseSnapshot(snapshotRaw, TARGET)
  assert.ok(snapshot)
  assert.equal(snapshot.version, 2)
  assert.equal(snapshot.content.days[0].date, '2027-03-01')
  assert.equal('extra_upstream_field' in snapshot, false)

  assert.equal(parseSnapshot({ ...snapshotRaw, content: makeInitialContent('2027-03-08') }, TARGET), null)
  assert.equal(parseSnapshot({ ...snapshotRaw, confirmed_at: 'not-time' }, TARGET), null)
  assert.equal(parseSnapshot({ ...snapshotRaw, confirmation_version: 0 }, TARGET), null)
  assert.equal(parseSnapshot({ ...snapshotRaw, confirmation_id: 'x' }, TARGET), null)
})

test('parseOperationResult：只接受 save→Week 与 confirm→Snapshot，目标必须匹配', () => {
  const week = makeInitialWeek(TARGET.week_start, {
    class_id: TARGET.class_id,
    term_id: TARGET.term_id,
    content: emptyContent(TARGET.week_start),
    version: 1,
  })
  const snapshot = {
    confirmation_id: '40000000-0000-4000-8000-000000000001',
    confirmation_version: 1,
    version: 1,
    confirmed_by: '林老师',
    confirmed_at: '2027-03-01T08:00:00+08:00',
    content: emptyContent(TARGET.week_start),
  }
  const saveOp = parseOperationResult({ kind: 'save', request_id: 'ignored', result: week }, TARGET)
  assert.ok(saveOp)
  assert.equal(saveOp.kind, 'save')
  assert.equal(saveOp.result.version, 1)

  const confirmOp = parseOperationResult({ kind: 'confirm', result: snapshot }, TARGET)
  assert.ok(confirmOp)
  assert.equal(confirmOp.kind, 'confirm')

  assert.equal(parseOperationResult({ kind: 'other', result: snapshot }, TARGET), null)
  assert.equal(parseOperationResult({ kind: 'save', result: snapshot }, TARGET), null)
  assert.equal(parseOperationResult({ kind: 'confirm', result: week }, TARGET), null)
  assert.equal(
    parseOperationResult({ kind: 'save', result: { ...week, week_start: '2027-03-08' } }, TARGET),
    null,
  )
  assert.equal(parseOperationResult(null, TARGET), null)
})
