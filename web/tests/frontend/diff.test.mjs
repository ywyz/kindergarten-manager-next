import test from 'node:test'
import assert from 'node:assert/strict'
import { compareThreeWay, mergeThreeWay } from '../../frontend/src/core/diff.ts'
import { cloneContent } from '../../frontend/src/core/content.ts'
import { makeInitialContent } from './fake-api.mjs'

function scenario() {
  const base = makeInitialContent()
  const mine = cloneContent(base)
  const theirs = cloneContent(base)
  return { base, mine, theirs }
}

test('双方修改不同字段：无真实冲突，自动合并且保留双方改动', () => {
  const { base, mine, theirs } = scenario()
  mine.days[1].group_activity_theme = '美术活动《手套创意画》'
  mine.games.collective_2 = { name: '雪球接力', date: '2026-12-24' }
  theirs.days[0].morning_talk_topic = '冬天的太阳'
  theirs.games.focus_area = { name: '阅读区：冬天的故事', date: '2026-12-23' }

  const cmp = compareThreeWay(base, mine, theirs)
  assert.equal(cmp.conflicts.length, 0)
  assert.deepEqual(cmp.localOnly.map((f) => f.id).sort(), ['day:1:group_activity_theme', 'game:collective_2'])
  assert.deepEqual(cmp.remoteOnly.map((f) => f.id).sort(), ['day:0:morning_talk_topic', 'game:focus_area'])

  const merged = mergeThreeWay(cmp, {})
  assert.deepEqual(merged.unresolved, [])
  assert.equal(merged.content.days[0].morning_talk_topic, '冬天的太阳')
  assert.equal(merged.content.days[1].group_activity_theme, '美术活动《手套创意画》')
  assert.deepEqual(merged.content.games.collective_2, { name: '雪球接力', date: '2026-12-24' })
  assert.deepEqual(merged.content.games.focus_area, { name: '阅读区：冬天的故事', date: '2026-12-23' })
  // 未修改字段保持原样，并且不共享草稿引用
  assert.equal(merged.content.days[2].morning_talk_topic, base.days[2].morning_talk_topic)
})

test('双方把同一字段改成相同内容：不算冲突', () => {
  const { base, mine, theirs } = scenario()
  mine.days[0].morning_talk_topic = '冬天的太阳'
  theirs.days[0].morning_talk_topic = '冬天的太阳'
  const cmp = compareThreeWay(base, mine, theirs)
  assert.equal(cmp.conflicts.length, 0)
  const field = cmp.fields.find((f) => f.id === 'day:0:morning_talk_topic')
  assert.equal(field.status, 'same')
  const merged = mergeThreeWay(cmp, {})
  assert.equal(merged.content.days[0].morning_talk_topic, '冬天的太阳')
})

test('双方把同一字段改成不同内容：真实冲突，需明确选择', () => {
  const { base, mine, theirs } = scenario()
  mine.days[0].morning_talk_topic = '我的晨谈：冬天的阳光'
  theirs.days[0].morning_talk_topic = '对方的晨谈：冬天的风'
  theirs.days[2].group_activity_theme = '社会活动《送给冬天的话》'

  const cmp = compareThreeWay(base, mine, theirs)
  assert.equal(cmp.conflicts.length, 1)
  assert.equal(cmp.conflicts[0].id, 'day:0:morning_talk_topic')
  assert.equal(cmp.conflicts[0].label, '周一 · 晨谈话题')
  assert.equal(cmp.remoteOnly.length, 1)

  const unresolved = mergeThreeWay(cmp, {})
  assert.deepEqual(unresolved.unresolved, ['day:0:morning_talk_topic'])
  assert.equal(unresolved.content.days[0].morning_talk_topic, base.days[0].morning_talk_topic)
  assert.equal(unresolved.content.days[2].group_activity_theme, '社会活动《送给冬天的话》')

  const pickMine = mergeThreeWay(cmp, { 'day:0:morning_talk_topic': 'mine' })
  assert.deepEqual(pickMine.unresolved, [])
  assert.equal(pickMine.content.days[0].morning_talk_topic, '我的晨谈：冬天的阳光')
  // 对方的未冲突改动仍应保留
  assert.equal(pickMine.content.days[2].group_activity_theme, '社会活动《送给冬天的话》')

  const pickTheirs = mergeThreeWay(cmp, { 'day:0:morning_talk_topic': 'theirs' })
  assert.equal(pickTheirs.content.days[0].morning_talk_topic, '对方的晨谈：冬天的风')
  assert.equal(pickTheirs.content.days[2].group_activity_theme, '社会活动《送给冬天的话》')
})

test('游戏字段冲突：名称/日期/清空按整个游戏条目比较', () => {
  const { base, mine, theirs } = scenario()
  // base: collective_1 = 小雪花飘飘 / 周二；free_choice_1 = 建构区：冬日小屋 / 日期未定
  mine.games.collective_1 = { name: '小雪花飘飘', date: '2026-12-23' }
  theirs.games.collective_1 = { name: '小雪花飘飘', date: '2026-12-24' }
  theirs.games.free_choice_1 = null // 对方清空，自己未改 -> 自动采用线上清空
  mine.games.focus_area = { name: '科学区：冰块实验', date: '2026-12-23' }
  theirs.games.collective_2 = { name: '雪地寻宝', date: '2026-12-25' }

  const cmp = compareThreeWay(base, mine, theirs)
  assert.deepEqual(cmp.conflicts.map((f) => f.id), ['game:collective_1'])
  assert.equal(cmp.fields.find((f) => f.id === 'game:free_choice_1').status, 'remote-only')
  assert.equal(cmp.fields.find((f) => f.id === 'game:focus_area').status, 'local-only')
  assert.equal(cmp.fields.find((f) => f.id === 'game:collective_2').status, 'remote-only')

  const merged = mergeThreeWay(cmp, { 'game:collective_1': 'mine' })
  assert.deepEqual(merged.content.games.collective_1, { name: '小雪花飘飘', date: '2026-12-23' })
  assert.equal(merged.content.games.free_choice_1, null)
  assert.deepEqual(merged.content.games.focus_area, { name: '科学区：冰块实验', date: '2026-12-23' })
  assert.deepEqual(merged.content.games.collective_2, { name: '雪地寻宝', date: '2026-12-25' })
})

test('游戏条目空壳与 null 等价，不产生虚假冲突', () => {
  const { base, mine, theirs } = scenario()
  // 双方都清空同一项不等于冲突
  mine.games.collective_1 = null
  theirs.games.collective_1 = null
  const cmp = compareThreeWay(base, mine, theirs)
  assert.equal(cmp.conflicts.length, 0)
  const merged = mergeThreeWay(cmp, {})
  assert.equal(merged.content.games.collective_1, null)
})

test('草稿只改游戏名称空白：不视为本地修改', () => {
  const { base, mine, theirs } = scenario()
  mine.games.collective_2 = { name: '   ', date: null }
  theirs.games.collective_2 = { name: '雪地寻宝', date: null }
  const cmp = compareThreeWay(base, mine, theirs)
  assert.equal(cmp.fields.find((f) => f.id === 'game:collective_2').status, 'remote-only')
  const merged = mergeThreeWay(cmp, {})
  assert.deepEqual(merged.content.games.collective_2, { name: '雪地寻宝', date: null })
})

test('合并结果与输入对象互不共享引用', () => {
  const { base, mine, theirs } = scenario()
  theirs.games.focus_area = { name: '阅读区：冬天的故事', date: '2026-12-23' }
  const cmp = compareThreeWay(base, mine, theirs)
  const merged = mergeThreeWay(cmp, {})
  merged.content.games.focus_area.name = '被改动'
  assert.equal(theirs.games.focus_area.name, '阅读区：冬天的故事')
  assert.equal(cmp.fields.find((f) => f.id === 'game:focus_area').theirs.name, '阅读区：冬天的故事')
})
