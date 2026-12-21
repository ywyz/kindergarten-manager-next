import test from 'node:test'
import assert from 'node:assert/strict'
import {
  cloneContent,
  cloneSnapshot,
  cloneSummary,
  cloneWeek,
  contentEquals,
  contentStats,
  emptyWeekContent,
  gamesForDate,
  mergeConfirmations,
  normalizeContent,
  normalizeGameEntry,
  toWireContent,
  validateContent,
} from '../../frontend/src/core/content.ts'
import { clearGame, setDayField, setGameDate, setGameName } from '../../frontend/src/core/draft.ts'
import { extractErrorMessage } from '../../frontend/src/core/errors.ts'
import {
  dateRangeLabel,
  formatMonthDay,
  formatShortDate,
  gameDateLabel,
  gameEntrySummary,
  weekRangeLabel,
  weekdayLabel,
} from '../../frontend/src/core/format.ts'
import { confirmantName } from '../../frontend/src/core/constants.ts'
import { createRequestId, isUuid } from '../../frontend/src/core/id.ts'
import {
  makeInitialContent,
  makeInitialWeek,
  deepClone,
  weekDates,
  FAKE,
} from './fake-api.mjs'

test('空周与示例正文按目标周动态校验通过', () => {
  const empty = emptyWeekContent('2027-03-01')
  assert.equal(empty.days.length, 5)
  assert.deepEqual(empty.days.map((d) => d.date), weekDates('2027-03-01'))
  assert.equal(empty.games.collective_1, null)
  assert.deepEqual(validateContent(empty, '2027-03-01'), [])
  assert.equal(emptyWeekContent('2027-03-02'), null)

  const content = makeInitialContent('2027-03-01')
  assert.equal(content.days[0].date, '2027-03-01')
  assert.equal(content.days[4].date, '2027-03-05')
  assert.deepEqual(validateContent(normalizeContent(content), '2027-03-01'), [])
  // 同一份带 2027-03-01 日期的正文不能用于其他周
  assert.ok(validateContent(content, '2027-03-08').some((i) => i.path === 'days.0.date'))
})

test('正文校验：动态日期、长度、游戏日期与字段', () => {
  const weekStart = '2027-03-29'
  const content = makeInitialContent(weekStart)
  content.days[0].morning_talk_topic = '字'.repeat(2001)
  assert.match(validateContent(content, weekStart)[0].message, /2000/)
  content.days[0].morning_talk_topic = '字'.repeat(2000)
  assert.deepEqual(validateContent(content, weekStart), [])

  content.days[1].date = '2027-04-03'
  assert.ok(validateContent(content, weekStart).some((i) => i.path === 'days.1.date'))

  const badGame = makeInitialContent(weekStart)
  badGame.games.collective_2 = { name: '   ', date: '2027-03-31' }
  assert.ok(validateContent(badGame, weekStart).some((i) => i.path === 'games.collective_2.name'))

  badGame.games.collective_2 = { name: '雪球接力', date: '2027-04-05' }
  assert.ok(validateContent(badGame, weekStart).some((i) => i.path === 'games.collective_2.date'))

  badGame.games.collective_2 = { name: '雪球接力', date: '2027-04-02' }
  assert.deepEqual(validateContent(badGame, weekStart), [])

  badGame.games.collective_2 = { name: '雪'.repeat(201), date: null }
  assert.ok(validateContent(badGame, weekStart).some((i) => i.path === 'games.collective_2.name'))

  const badDays = makeInitialContent(weekStart)
  badDays.days.pop()
  assert.ok(validateContent(badDays, weekStart).some((i) => i.path === 'content.days'))

  assert.ok(validateContent(makeInitialContent(weekStart), '2027-03-30').some((i) => i.path === 'week_start'))
})

test('规范正文只保留合同字段，空游戏归一为 null，名称去除首尾空白', () => {
  const content = makeInitialContent('2027-04-05')
  content.games.collective_2 = { name: '  堆雪人  ', date: null }
  content.games.focus_area = { name: '   ', date: null }
  const wire = toWireContent(content)
  assert.deepEqual(Object.keys(wire), ['days', 'games'])
  assert.deepEqual(Object.keys(wire.days[0]), ['date', 'morning_talk_topic', 'group_activity_theme'])
  assert.deepEqual(Object.keys(wire.games), ['collective_1', 'collective_2', 'free_choice_1', 'focus_area'])
  assert.deepEqual(wire.games.collective_2, { name: '堆雪人', date: null })
  assert.equal(wire.games.focus_area, null)
  assert.deepEqual(normalizeGameEntry({ name: '  ', date: '2027-04-06' }), { name: '', date: '2027-04-06' })
  assert.equal(normalizeGameEntry({ name: '  ', date: null }), null)
})

test('正文与确认对象深拷贝互不影响', () => {
  const content = makeInitialContent('2027-03-01')
  const copy = cloneContent(content)
  copy.days[2].morning_talk_topic = '已修改'
  copy.games.collective_1.name = '已修改'
  assert.equal(content.days[2].morning_talk_topic, '今天你穿了几件衣服？')
  assert.equal(content.games.collective_1.name, '小雪花飘飘')

  const week = makeInitialWeek('2027-03-01', { term_id: FAKE.terms.second.term_id, class_name: '松果班' })
  const weekCopy = cloneWeek(week)
  weekCopy.confirmations.push({
    confirmation_id: '40000000-0000-4000-8000-000000000099',
    confirmation_version: 1,
    version: 1,
    confirmed_by: '林老师',
    confirmed_at: '2027-03-01T08:00:00+08:00',
  })
  assert.equal(week.confirmations.length, 0)

  const snap = {
    confirmation_id: '40000000-0000-4000-8000-000000000099',
    confirmation_version: 1,
    version: 1,
    confirmed_by: '林老师',
    confirmed_at: '2027-03-01T08:00:00+08:00',
    content: makeInitialContent('2027-03-01'),
  }
  const snapCopy = cloneSnapshot(snap)
  snapCopy.content.games.collective_1.name = '改动'
  assert.equal(snap.content.games.collective_1.name, '小雪花飘飘')
})

test('草稿操作：按天编辑、游戏名称/日期/清空与动态周', () => {
  const content = makeInitialContent('2027-03-01')
  const edited = setDayField(content, 0, 'morning_talk_topic', '三月的风')
  assert.equal(edited.days[0].morning_talk_topic, '三月的风')
  assert.equal(content.days[0].morning_talk_topic, '')
  assert.equal(edited.days[1], content.days[1])

  const named = setGameName(content, 'collective_2', '雪地寻宝')
  assert.deepEqual(named.games.collective_2, { name: '雪地寻宝', date: null })
  assert.equal(content.games.collective_2, null)

  const dated = setGameDate(named, 'collective_2', '2027-03-04')
  assert.deepEqual(dated.games.collective_2, { name: '雪地寻宝', date: '2027-03-04' })
  assert.deepEqual(named.games.collective_2, { name: '雪地寻宝', date: null })

  const cleared = clearGame(dated, 'collective_2')
  assert.equal(cleared.games.collective_2, null)
  assert.deepEqual(dated.games.collective_2, { name: '雪地寻宝', date: '2027-03-04' })

  const dateFirst = setGameDate(content, 'focus_area', '2027-03-03')
  assert.deepEqual(dateFirst.games.focus_area, { name: '', date: '2027-03-03' })
  assert.ok(validateContent(normalizeContent(dateFirst), '2027-03-01').some((i) => i.path === 'games.focus_area.name'))

  const stillNull = setGameDate(setGameName(content, 'focus_area', 'x'), 'focus_area', null)
  assert.deepEqual(stillNull.games.focus_area, { name: 'x', date: null })
  const blankName = setGameName(dateFirst, 'focus_area', '阅读角')
  assert.deepEqual(blankName.games.focus_area, { name: '阅读角', date: '2027-03-03' })
})

test('内容相等忽略游戏名称首尾空白与空壳，日期/文字差异可识别', () => {
  const a = makeInitialContent('2027-03-01')
  const b = makeInitialContent('2027-03-01')
  b.games.collective_2 = { name: '  ', date: null }
  b.games.collective_1 = { name: '  小雪花飘飘 ', date: '2027-03-02' }
  assert.equal(contentEquals(a, b), true)

  b.days[0].morning_talk_topic = ' '
  assert.equal(contentEquals(a, b), false)

  const c = makeInitialContent('2027-03-01')
  c.games.focus_area = { name: '', date: '2027-03-04' }
  assert.equal(contentEquals(a, c), false)
  assert.equal(contentEquals(null, a), false)
  assert.equal(contentEquals(a, a), true)
})

test('游戏按日期汇总、内容统计与确认摘要合并', () => {
  const content = makeInitialContent('2027-03-01')
  const tue = gamesForDate(content, '2027-03-02')
  assert.equal(tue.length, 1)
  assert.equal(tue[0].entry.name, '小雪花飘飘')
  assert.equal(gamesForDate(content, '2027-03-01').length, 0)
  const stats = contentStats(content)
  assert.equal(stats.totalDayFields, 10)
  assert.equal(stats.filledDayFields, 8)
  assert.equal(stats.filledGames, 2)

  const merged = mergeConfirmations(
    [
      { confirmation_id: 'c1', confirmation_version: 1, version: 2, confirmed_by: '林老师', confirmed_at: '2027-03-01T08:00:00+08:00' },
    ],
    [
      { confirmation_id: 'c2', confirmation_version: 2, version: 3, confirmed_by: '陈老师', confirmed_at: '2027-03-01T08:01:00+08:00' },
      { confirmation_id: 'c1', confirmation_version: 1, version: 2, confirmed_by: '林老师', confirmed_at: '2027-03-01T08:00:00+08:00' },
    ],
  )
  assert.deepEqual(merged.map((c) => c.confirmation_id), ['c2', 'c1'])
})

test('确认人名称：UUID、空值与缺失显示搭班老师，教师名保留', () => {
  assert.equal(confirmantName('11111111-0000-4000-8000-000000000001'), '搭班老师')
  assert.equal(confirmantName(null), '搭班老师')
  assert.equal(confirmantName(''), '搭班老师')
  assert.equal(confirmantName(' 陈老师 '), '陈老师')
  assert.equal(confirmantName('林老师'), '林老师')

  const summary = cloneSummary({
    confirmation_id: '40000000-0000-4000-8000-000000000001',
    confirmation_version: 1,
    version: 1,
    confirmed_by: '11111111-0000-4000-8000-000000000001',
    confirmed_at: '2027-03-01T08:00:00+08:00',
  })
  assert.equal(summary.confirmed_by, '搭班老师')
})

test('错误消息解析：字符串 detail、验证数组与默认文案', () => {
  assert.equal(extractErrorMessage({ detail: '版本冲突' }, '默认'), '版本冲突')
  assert.equal(
    extractErrorMessage({ detail: [{ loc: ['body', 'content'], msg: '字段无效' }] }, '默认'),
    'body.content：字段无效',
  )
  assert.equal(extractErrorMessage({ detail: [{ msg: '错误一' }, { msg: '错误二' }] }, '默认'), '错误一；错误二')
  assert.equal(extractErrorMessage(null, '默认'), '默认')
  assert.equal(extractErrorMessage('', '默认'), '默认')
})

test('日期与时间展示工具动态适配跨月/跨年', () => {
  assert.equal(weekRangeLabel('2027-03-29'), '3月29日 – 4月2日')
  assert.equal(dateRangeLabel('2026-12-28', '2027-01-01'), '12月28日 – 1月1日')
  assert.equal(weekdayLabel('2027-03-01'), '周一')
  assert.equal(formatMonthDay('2027-04-02'), '4月2日')
  assert.equal(formatShortDate('2027-01-04'), '01.04')
  assert.equal(gameDateLabel('2027-03-04'), '周四 · 3月4日')
  assert.equal(gameDateLabel(null), '日期未定')
  assert.equal(gameEntrySummary(null), '未安排')
  assert.equal(gameEntrySummary({ name: '小雪人', date: '2027-03-05' }), '小雪人 · 周五 · 3月5日')
  assert.match(gameEntrySummary({ name: '', date: '2027-03-05' }), /待填写名称/)
})

test('请求编号为 UUID，且每次不同', () => {
  const ids = new Set()
  for (let i = 0; i < 20; i += 1) {
    const id = createRequestId()
    assert.equal(isUuid(id), true)
    ids.add(id)
  }
  assert.equal(ids.size, 20)
  assert.equal(isUuid('not-a-uuid'), false)
})

test('示例数据深拷贝工具', () => {
  const week = makeInitialWeek('2027-03-01')
  const copy = deepClone(week)
  copy.content.games.collective_1.name = 'X'
  assert.equal(week.content.games.collective_1.name, '小雪花飘飘')
})
