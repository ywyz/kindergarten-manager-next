import test from 'node:test'
import assert from 'node:assert/strict'
import {
  cloneContent,
  cloneSnapshot,
  cloneWeek,
  contentEquals,
  contentStats,
  gamesForDate,
  mergeConfirmations,
  normalizeContent,
  normalizeGameEntry,
  toWireContent,
  validateContent,
} from '../../frontend/src/core/content.ts'
import { clearGame, setDayField, setGameDate, setGameName } from '../../frontend/src/core/draft.ts'
import { extractErrorMessage } from '../../frontend/src/core/errors.ts'
import { gameDateLabel, gameEntrySummary, weekRangeLabel } from '../../frontend/src/core/format.ts'
import { createRequestId, isUuid } from '../../frontend/src/core/id.ts'
import { makeInitialContent, makeInitialWeek, deepClone } from './fake-api.mjs'

test('初始示例正文通过校验，空白晨谈允许', () => {
  const content = makeInitialContent()
  assert.equal(content.days[0].morning_talk_topic, '')
  assert.deepEqual(validateContent(normalizeContent(content)), [])
})

test('正文校验：长度、日期、非空游戏名称与字段', () => {
  const content = makeInitialContent()
  content.days[0].morning_talk_topic = '字'.repeat(2001)
  assert.match(validateContent(content)[0].message, /2000/)
  content.days[0].morning_talk_topic = '字'.repeat(2000)
  assert.deepEqual(validateContent(content), [])

  content.days[1].date = '2026-12-26'
  assert.ok(validateContent(content).some((i) => i.path === 'days.1.date'))

  const badGame = makeInitialContent()
  badGame.games.collective_2 = { name: '   ', date: '2026-12-23' }
  assert.ok(validateContent(badGame).some((i) => i.path === 'games.collective_2.name'))

  badGame.games.collective_2 = { name: '雪球接力', date: '2026-12-26' }
  assert.ok(validateContent(badGame).some((i) => i.path === 'games.collective_2.date'))

  badGame.games.collective_2 = { name: '雪球接力', date: null }
  assert.deepEqual(validateContent(badGame), [])

  badGame.games.collective_2 = { name: '雪'.repeat(201), date: null }
  assert.ok(validateContent(badGame).some((i) => i.path === 'games.collective_2.name'))

  const badDays = makeInitialContent()
  badDays.days.pop()
  assert.ok(validateContent(badDays).some((i) => i.path === 'content.days'))
})

test('规范正文只保留合同字段，空游戏归一为 null，名称去除首尾空白', () => {
  const content = makeInitialContent()
  content.games.collective_2 = { name: '  堆雪人  ', date: null }
  content.games.focus_area = { name: '   ', date: null }
  const wire = toWireContent(content)
  assert.deepEqual(Object.keys(wire), ['days', 'games'])
  assert.deepEqual(Object.keys(wire.days[0]), ['date', 'morning_talk_topic', 'group_activity_theme'])
  assert.deepEqual(Object.keys(wire.games), ['collective_1', 'collective_2', 'free_choice_1', 'focus_area'])
  assert.deepEqual(wire.games.collective_2, { name: '堆雪人', date: null })
  assert.equal(wire.games.focus_area, null)
  assert.deepEqual(normalizeGameEntry({ name: '  ', date: '2026-12-24' }), { name: '', date: '2026-12-24' })
  assert.equal(normalizeGameEntry({ name: '  ', date: null }), null)
})

test('正文深拷贝互不影响，草稿编辑不修改原对象', () => {
  const content = makeInitialContent()
  const copy = cloneContent(content)
  copy.days[2].morning_talk_topic = '已修改'
  copy.games.collective_1.name = '已修改'
  assert.equal(content.days[2].morning_talk_topic, '今天你穿了几件衣服？')
  assert.equal(content.games.collective_1.name, '小雪花飘飘')

  const week = makeInitialWeek()
  const weekCopy = cloneWeek(week)
  weekCopy.confirmations.push({
    confirmation_id: 'c1',
    confirmation_version: 1,
    version: 1,
    confirmed_by: '林老师',
    confirmed_at: '2026-12-21T08:00:00+08:00',
  })
  assert.equal(week.confirmations.length, 0)

  const snap = {
    confirmation_id: 'c1',
    confirmation_version: 1,
    version: 1,
    confirmed_by: '林老师',
    confirmed_at: '2026-12-21T08:00:00+08:00',
    content: makeInitialContent(),
  }
  const snapCopy = cloneSnapshot(snap)
  snapCopy.content.games.collective_1.name = '改动'
  assert.equal(snap.content.games.collective_1.name, '小雪花飘飘')
})

test('草稿操作：按天编辑、游戏名称/日期/清空', () => {
  const content = makeInitialContent()
  const edited = setDayField(content, 0, 'morning_talk_topic', '冬天的太阳')
  assert.equal(edited.days[0].morning_talk_topic, '冬天的太阳')
  assert.equal(content.days[0].morning_talk_topic, '')
  assert.equal(edited.days[1], content.days[1])

  const named = setGameName(content, 'collective_2', '雪地寻宝')
  assert.deepEqual(named.games.collective_2, { name: '雪地寻宝', date: null })
  assert.equal(content.games.collective_2, null)

  const dated = setGameDate(named, 'collective_2', '2026-12-24')
  assert.deepEqual(dated.games.collective_2, { name: '雪地寻宝', date: '2026-12-24' })
  assert.deepEqual(named.games.collective_2, { name: '雪地寻宝', date: null })

  const cleared = clearGame(dated, 'collective_2')
  assert.equal(cleared.games.collective_2, null)
  assert.deepEqual(dated.games.collective_2, { name: '雪地寻宝', date: '2026-12-24' })

  const dateFirst = setGameDate(content, 'focus_area', '2026-12-23')
  assert.deepEqual(dateFirst.games.focus_area, { name: '', date: '2026-12-23' })
  assert.ok(validateContent(normalizeContent(dateFirst)).some((i) => i.path === 'games.focus_area.name'))

  const stillNull = setGameDate(setGameName(content, 'focus_area', 'x'), 'focus_area', null)
  assert.deepEqual(stillNull.games.focus_area, { name: 'x', date: null })
  const blankName = setGameName(dateFirst, 'focus_area', '阅读角')
  assert.deepEqual(blankName.games.focus_area, { name: '阅读角', date: '2026-12-23' })
})

test('内容相等忽略游戏名称首尾空白与空壳，日期/文字差异可识别', () => {
  const a = makeInitialContent()
  const b = makeInitialContent()
  b.games.collective_2 = { name: '  ', date: null }
  b.games.collective_1 = { name: '  小雪花飘飘 ', date: '2026-12-22' }
  assert.equal(contentEquals(a, b), true)

  b.days[0].morning_talk_topic = ' '
  assert.equal(contentEquals(a, b), false)

  const c = makeInitialContent()
  c.games.focus_area = { name: '', date: '2026-12-24' }
  assert.equal(contentEquals(a, c), false)
  assert.equal(contentEquals(null, a), false)
  assert.equal(contentEquals(a, a), true)
})

test('游戏按日期汇总、内容统计与确认摘要合并', () => {
  const content = makeInitialContent()
  const tue = gamesForDate(content, '2026-12-22')
  assert.equal(tue.length, 1)
  assert.equal(tue[0].entry.name, '小雪花飘飘')
  assert.equal(gamesForDate(content, '2026-12-21').length, 0)
  const stats = contentStats(content)
  assert.equal(stats.totalDayFields, 10)
  assert.equal(stats.filledDayFields, 8)
  assert.equal(stats.filledGames, 2)

  const merged = mergeConfirmations(
    [
      { confirmation_id: 'c1', confirmation_version: 1, version: 2, confirmed_by: '林老师', confirmed_at: 't1' },
    ],
    [
      { confirmation_id: 'c2', confirmation_version: 2, version: 3, confirmed_by: '陈老师', confirmed_at: 't2' },
      { confirmation_id: 'c1', confirmation_version: 1, version: 2, confirmed_by: '林老师', confirmed_at: 't1' },
    ],
  )
  assert.deepEqual(merged.map((c) => c.confirmation_id), ['c2', 'c1'])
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

test('日期与时间展示工具', () => {
  assert.equal(weekRangeLabel('2026-12-21', makeInitialContent().days), '12月21日 – 12月25日')
  assert.equal(gameDateLabel('2026-12-24'), '周四 · 12月24日')
  assert.equal(gameDateLabel(null), '日期未定')
  assert.equal(gameEntrySummary(null), '未安排')
  assert.equal(gameEntrySummary({ name: '小雪人', date: '2026-12-25' }), '小雪人 · 周五 · 12月25日')
  assert.match(gameEntrySummary({ name: '', date: '2026-12-25' }), /待填写名称/)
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
  const week = makeInitialWeek()
  const copy = deepClone(week)
  copy.content.games.collective_1.name = 'X'
  assert.equal(week.content.games.collective_1.name, '小雪花飘飘')
})
