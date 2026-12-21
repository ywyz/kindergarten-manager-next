import test from 'node:test'
import assert from 'node:assert/strict'
import {
  addDays,
  clampWeekToTerm,
  dateRangeLabel,
  formatMonthDay,
  formatShortDate,
  isWeekInTerm,
  mondayOf,
  pickDefaultSelection,
  termWeekStarts,
  weekDatesFor,
  weekDaysFor,
  weekNumberInTerm,
  weekRangeFromDays,
  weekRangeLabel,
  weekdayLabel,
} from '../../frontend/src/core/calendar.ts'
import { FAKE } from './fake-api.mjs'

const first = FAKE.terms.first
const second = FAKE.terms.second

test('动态日期工具：跨月、跨年与非法日期', () => {
  assert.equal(addDays('2026-12-31', 1), '2027-01-01')
  assert.equal(addDays('2028-02-28', 1), '2028-02-29')
  assert.equal(mondayOf('2026-12-24'), '2026-12-21')
  assert.equal(mondayOf('not-a-date'), null)
  assert.equal(formatMonthDay('2027-03-01'), '3月1日')
  assert.equal(formatShortDate('2027-01-04'), '01.04')
  assert.equal(weekdayLabel('2027-03-01'), '周一')
  assert.equal(weekdayLabel('2027-03-06'), '周六')
  assert.equal(weekdayLabel('bad'), '')
  assert.equal(dateRangeLabel('2027-03-29', '2027-04-02'), '3月29日 – 4月2日')
  assert.equal(formatMonthDay('bad'), 'bad')
})

test('周一至周五按 week_start 动态生成，非周一或非法日期被拒绝', () => {
  const days = weekDaysFor('2026-12-21')
  assert.deepEqual(days.map((d) => d.date), ['2026-12-21', '2026-12-22', '2026-12-23', '2026-12-24', '2026-12-25'])
  assert.deepEqual(days.map((d) => d.weekday), ['周一', '周二', '周三', '周四', '周五'])
  assert.deepEqual(days.map((d) => d.shortDate), ['12.21', '12.22', '12.23', '12.24', '12.25'])
  assert.equal(days[0].monthDay, '12月21日')

  const crossMonth = weekDaysFor('2027-03-29')
  assert.deepEqual(crossMonth.map((d) => d.date), ['2027-03-29', '2027-03-30', '2027-03-31', '2027-04-01', '2027-04-02'])
  assert.equal(crossMonth[4].weekday, '周五')
  assert.equal(weekRangeLabel('2027-03-29'), '3月29日 – 4月2日')
  assert.equal(weekRangeFromDays(crossMonth), '3月29日 – 4月2日')
  assert.deepEqual(weekDatesFor('2027-03-29'), crossMonth.map((d) => d.date))

  assert.equal(weekDaysFor('2026-12-22'), null)
  assert.equal(weekDaysFor('2026-02-30'), null)
  assert.equal(weekRangeLabel('2026-12-22'), '')
})

test('两套合成学期仅取完整落在学期内的工作周，第一周为首个完整工作周', () => {
  const weeks1 = termWeekStarts(first)
  assert.equal(weeks1.length, 22)
  assert.equal(weeks1[0], '2026-08-31')
  assert.equal(weeks1[16], '2026-12-21')
  assert.equal(weeks1.at(-1), '2027-01-25')
  assert.equal(weekNumberInTerm(first, '2026-12-21'), 17)
  assert.equal(weekNumberInTerm(first, '2027-02-01'), null)

  const weeks2 = termWeekStarts(second)
  assert.equal(weeks2.length, 18)
  assert.equal(weeks2[0], '2027-02-22')
  assert.equal(weeks2[1], '2027-03-01')
  assert.equal(weeks2.at(-1), '2027-06-21')
  assert.equal(weekNumberInTerm(second, '2027-03-01'), 2)

  assert.equal(isWeekInTerm(first, '2026-12-21'), true)
  assert.equal(isWeekInTerm(first, '2026-12-22'), false)
  assert.equal(isWeekInTerm(second, '2027-02-22'), true)

  // 学期中段开始/结束：不完整的首尾周被排除
  const midWeekTerm = { start_date: '2026-09-02', end_date: '2026-09-23' }
  assert.deepEqual(termWeekStarts(midWeekTerm), ['2026-09-07', '2026-09-14'])
  const badTerm = { start_date: '2026-09-30', end_date: '2026-09-01' }
  assert.deepEqual(termWeekStarts(badTerm), [])
})

test('默认选择：包含今天的学期与本周，超出时取可用邻近周/学期', () => {
  const pick = (today) => pickDefaultSelection([first, second], today)
  assert.deepEqual(pick('2026-12-21'), { term_id: first.term_id, week_start: '2026-12-21' })
  assert.deepEqual(pick('2026-08-30'), { term_id: first.term_id, week_start: '2026-08-31' })
  assert.deepEqual(pick('2026-08-31'), { term_id: first.term_id, week_start: '2026-08-31' })
  assert.deepEqual(pick('2027-01-29'), { term_id: first.term_id, week_start: '2027-01-25' })
  assert.deepEqual(pick('2027-01-30'), { term_id: first.term_id, week_start: '2027-01-25' })
  assert.deepEqual(pick('2027-02-01'), { term_id: first.term_id, week_start: '2027-01-25' })
  assert.deepEqual(pick('2027-02-21'), { term_id: second.term_id, week_start: '2027-02-22' })
  assert.deepEqual(pick('2027-02-22'), { term_id: second.term_id, week_start: '2027-02-22' })
  assert.deepEqual(pick('2027-03-03'), { term_id: second.term_id, week_start: '2027-03-01' })
  assert.deepEqual(pick('2027-06-25'), { term_id: second.term_id, week_start: '2027-06-21' })
  assert.deepEqual(pick('2027-06-26'), { term_id: second.term_id, week_start: '2027-06-21' })
  assert.equal(pick('bad-date'), null)
  assert.equal(pickDefaultSelection([], '2026-12-21'), null)
  assert.equal(
    pickDefaultSelection([{ term_id: first.term_id, name: '空学期', start_date: '2027-03-03', end_date: '2027-03-04' }], '2027-03-03'),
    null,
  )
})

test('clampWeekToTerm 收拢候选周到学期可用范围', () => {
  assert.equal(clampWeekToTerm(first, '2026-08-24'), '2026-08-31')
  assert.equal(clampWeekToTerm(first, '2027-02-01'), '2027-01-25')
  assert.equal(clampWeekToTerm(first, '2026-12-21'), '2026-12-21')
  assert.equal(clampWeekToTerm(first, null), '2026-08-31')
  assert.equal(clampWeekToTerm({ start_date: '2027-03-03', end_date: '2027-03-04' }, '2027-03-01'), null)
})
