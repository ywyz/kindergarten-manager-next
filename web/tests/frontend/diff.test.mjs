import test from 'node:test'
import assert from 'node:assert/strict'
import { compareThreeWay, mergeThreeWay } from '../../frontend/src/core/diff.ts'
import { cloneContent } from '../../frontend/src/core/content.ts'
import { weekDates } from './fake-api.mjs'
import { makeInitialContent } from './fake-api.mjs'

const WEEK = '2027-03-29'

function scenario() {
  const base = makeInitialContent(WEEK)
  const mine = cloneContent(base)
  const theirs = cloneContent(base)
  return { base, mine, theirs }
}

test('双方修改不同字段：无真实冲突，自动合并且保留双方改动', () => {
  const { base, mine, theirs } = scenario()
  theirs.days[0].morning_talk_topic = '三月的风'
  theirs.games.collective_2 = { name: '寻宝游戏', date: '2027-04-01' }
  mine.days[1].group_activity_theme = '美术活动《手套创意画》'
  mine.games.collective_1 = { name: '小雪花飘飘', date: '2027-03-31' }

  const cmp = compareThreeWay(base, mine, theirs, WEEK)
  assert.equal(cmp.conflicts.length, 0)
  assert.deepEqual(cmp.localOnly.map((f) => f.id).sort(), ['day:1:group_activity_theme', 'game:collective_1'])
  assert.deepEqual(cmp.remoteOnly.map((f) => f.id).sort(), ['day:0:morning_talk_topic', 'game:collective_2'])

  const merged = mergeThreeWay(cmp, {}, WEEK)
  assert.deepEqual(merged.unresolved, [])
  assert.equal(merged.content.days[0].morning_talk_topic, '三月的风')
  assert.equal(merged.content.days[1].group_activity_theme, '美术活动《手套创意画》')
  assert.deepEqual(merged.content.games.collective_1, { name: '小雪花飘飘', date: '2027-03-31' })
  assert.deepEqual(merged.content.games.collective_2, { name: '寻宝游戏', date: '2027-04-01' })
  assert.deepEqual(merged.content.days.map((d) => d.date), weekDates(WEEK))
})

test('双方把同一字段改成相同内容：不算冲突', () => {
  const { base, mine, theirs } = scenario()
  theirs.days[0].morning_talk_topic = '三月的风'
  mine.days[0].morning_talk_topic = '三月的风'
  const cmp = compareThreeWay(base, mine, theirs, WEEK)
  assert.equal(cmp.conflicts.length, 0)
  const field = cmp.fields.find((f) => f.id === 'day:0:morning_talk_topic')
  assert.equal(field.status, 'same')
  const merged = mergeThreeWay(cmp, {}, WEEK)
  assert.equal(merged.content.days[0].morning_talk_topic, '三月的风')
})

test('双方把同一字段改成不同内容：真实冲突，标签与日期随周动态生成', () => {
  const { base, mine, theirs } = scenario()
  mine.days[0].morning_talk_topic = '我的晨谈：三月的阳光'
  theirs.days[0].morning_talk_topic = '对方的晨谈：三月的风'
  theirs.days[2].group_activity_theme = '社会活动《送给春天的信》'

  const cmp = compareThreeWay(base, mine, theirs, WEEK)
  assert.equal(cmp.conflicts.length, 1)
  assert.equal(cmp.conflicts[0].id, 'day:0:morning_talk_topic')
  assert.equal(cmp.conflicts[0].label, '周一 · 晨谈话题')
  assert.equal(cmp.conflicts[0].dayDate, '2027-03-29')
  assert.equal(cmp.remoteOnly.length, 1)
  assert.equal(cmp.conflicts[0].dayDate, weekDates(WEEK)[0])

  const unresolved = mergeThreeWay(cmp, {}, WEEK)
  assert.deepEqual(unresolved.unresolved, ['day:0:morning_talk_topic'])
  assert.equal(unresolved.content.days[0].morning_talk_topic, base.days[0].morning_talk_topic)
  assert.equal(unresolved.content.days[2].group_activity_theme, '社会活动《送给春天的信》')
  assert.deepEqual(unresolved.content.days.map((d) => d.date), weekDates(WEEK))

  const pickMine = mergeThreeWay(cmp, { 'day:0:morning_talk_topic': 'mine' }, WEEK)
  assert.deepEqual(pickMine.unresolved, [])
  assert.equal(pickMine.content.days[0].morning_talk_topic, '我的晨谈：三月的阳光')
  assert.equal(pickMine.content.days[2].group_activity_theme, '社会活动《送给春天的信》')

  const pickTheirs = mergeThreeWay(cmp, { 'day:0:morning_talk_topic': 'theirs' }, WEEK)
  assert.equal(pickTheirs.content.days[0].morning_talk_topic, '对方的晨谈：三月的风')
  assert.equal(pickTheirs.content.days[2].group_activity_theme, '社会活动《送给春天的信》')
})

test('游戏字段冲突：名称/日期/清空按整个游戏条目比较', () => {
  const { base, mine, theirs } = scenario()
  // base: collective_1 = 小雪花飘飘 / 周二；free_choice_1 = 建构区：冬日小屋 / 日期未定
  mine.games.collective_1 = { name: '小雪花飘飘', date: '2027-03-31' }
  theirs.games.collective_1 = { name: '小雪花飘飘', date: '2027-04-01' }
  theirs.games.free_choice_1 = null
  mine.games.focus_area = { name: '科学区：冰块实验', date: '2027-03-31' }
  theirs.games.collective_2 = { name: '雪地寻宝', date: '2027-04-02' }

  const cmp = compareThreeWay(base, mine, theirs, WEEK)
  assert.deepEqual(cmp.conflicts.map((f) => f.id), ['game:collective_1'])
  assert.equal(cmp.fields.find((f) => f.id === 'game:free_choice_1').status, 'remote-only')
  assert.equal(cmp.fields.find((f) => f.id === 'game:focus_area').status, 'local-only')
  assert.equal(cmp.fields.find((f) => f.id === 'game:collective_2').status, 'remote-only')

  const merged = mergeThreeWay(cmp, { 'game:collective_1': 'mine' }, WEEK)
  assert.deepEqual(merged.content.games.collective_1, { name: '小雪花飘飘', date: '2027-03-31' })
  assert.equal(merged.content.games.free_choice_1, null)
  assert.deepEqual(merged.content.games.focus_area, { name: '科学区：冰块实验', date: '2027-03-31' })
  assert.deepEqual(merged.content.games.collective_2, { name: '雪地寻宝', date: '2027-04-02' })
})

test('游戏条目空壳与 null 等价，不产生虚假冲突', () => {
  const { base, mine, theirs } = scenario()
  mine.games.collective_1 = null
  theirs.games.collective_1 = null
  const cmp = compareThreeWay(base, mine, theirs, WEEK)
  assert.equal(cmp.conflicts.length, 0)
  const merged = mergeThreeWay(cmp, {}, WEEK)
  assert.equal(merged.content.games.collective_1, null)
})

test('草稿只改游戏名称空白：不视为本地修改', () => {
  const { base, mine, theirs } = scenario()
  mine.games.collective_2 = { name: '   ', date: null }
  theirs.games.collective_2 = { name: '雪地寻宝', date: null }
  const cmp = compareThreeWay(base, mine, theirs, WEEK)
  assert.equal(cmp.fields.find((f) => f.id === 'game:collective_2').status, 'remote-only')
  const merged = mergeThreeWay(cmp, {}, WEEK)
  assert.deepEqual(merged.content.games.collective_2, { name: '雪地寻宝', date: null })
})

test('合并结果与输入对象互不共享引用，另一周的标签/日期动态对应', () => {
  const { base, mine, theirs } = scenario()
  theirs.games.focus_area = { name: '阅读区：春天的故事', date: '2027-04-02' }
  const cmp = compareThreeWay(base, mine, theirs, WEEK)
  const merged = mergeThreeWay(cmp, {}, WEEK)
  merged.content.games.focus_area.name = '被改动'
  assert.equal(theirs.games.focus_area.name, '阅读区：春天的故事')
  assert.equal(cmp.fields.find((f) => f.id === 'game:focus_area').theirs.name, '阅读区：春天的故事')

  const otherWeek = '2027-06-21'
  const other = makeInitialContent(otherWeek)
  const mineOther = cloneContent(other)
  const theirsOther = cloneContent(other)
  mineOther.days[4].morning_talk_topic = '我的周五'
  theirsOther.days[4].morning_talk_topic = '对方的周五'
  const cmpOther = compareThreeWay(other, mineOther, theirsOther, otherWeek)
  assert.equal(cmpOther.conflicts[0].label, '周五 · 晨谈话题')
  assert.equal(cmpOther.conflicts[0].dayDate, '2027-06-25')
})
