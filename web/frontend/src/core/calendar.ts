import type { TargetSelection, TermOption } from './types.ts'

const ISO_RE = /^(\d{4})-(\d{2})-(\d{2})$/
const DAY_MS = 86_400_000

export const WEEKDAY_LABELS = ['周一', '周二', '周三', '周四', '周五', '周六', '周日'] as const

export interface WeekDayInfo {
  date: string
  weekday: string
  shortDate: string
  monthDay: string
}

function pad2(value: number): string {
  return String(value).padStart(2, '0')
}

/** 解析严格 YYYY-MM-DD，返回 UTC 零点毫秒；无效返回 null。 */
export function parseIsoDate(iso: string): number | null {
  if (typeof iso !== 'string') return null
  const match = ISO_RE.exec(iso)
  if (!match) return null
  const year = Number(match[1])
  const month = Number(match[2])
  const day = Number(match[3])
  if (month < 1 || month > 12 || day < 1 || day > 31) return null
  const ms = Date.UTC(year, month - 1, day)
  const date = new Date(ms)
  if (date.getUTCFullYear() !== year || date.getUTCMonth() !== month - 1 || date.getUTCDate() !== day) {
    return null
  }
  return ms
}

export function isIsoDate(value: unknown): value is string {
  return typeof value === 'string' && parseIsoDate(value) !== null
}

export function isoFromUtc(ms: number): string {
  const date = new Date(ms)
  return `${date.getUTCFullYear()}-${pad2(date.getUTCMonth() + 1)}-${pad2(date.getUTCDate())}`
}

export function addDays(iso: string, delta: number): string {
  const ms = parseIsoDate(iso)
  if (ms === null) return ''
  return isoFromUtc(ms + delta * DAY_MS)
}

/** 返回 0=周一 … 6=周日；无效日期返回 -1。 */
export function isoDayOfWeek(iso: string): number {
  const ms = parseIsoDate(iso)
  if (ms === null) return -1
  return (new Date(ms).getUTCDay() + 6) % 7
}

export function isMonday(iso: string): boolean {
  return isoDayOfWeek(iso) === 0
}

export function mondayOf(iso: string): string | null {
  const dow = isoDayOfWeek(iso)
  if (dow < 0) return null
  return addDays(iso, -dow)
}

export function daysBetween(fromIso: string, toIso: string): number {
  const from = parseIsoDate(fromIso)
  const to = parseIsoDate(toIso)
  if (from === null || to === null) return Number.NaN
  return Math.round((to - from) / DAY_MS)
}

export function weekdayLabel(iso: string): string {
  const dow = isoDayOfWeek(iso)
  return dow >= 0 ? WEEKDAY_LABELS[dow] : ''
}

export function formatMonthDay(iso: string): string {
  if (!isIsoDate(iso)) return iso
  const match = ISO_RE.exec(iso)!
  return `${Number(match[2])}月${Number(match[3])}日`
}

export function formatShortDate(iso: string): string {
  if (!isIsoDate(iso)) return ''
  const match = ISO_RE.exec(iso)!
  return `${match[2]}.${match[3]}`
}

export function dateRangeLabel(startIso: string, endIso: string): string {
  if (!isIsoDate(startIso) || !isIsoDate(endIso)) return ''
  if (startIso === endIso) return formatMonthDay(startIso)
  return `${formatMonthDay(startIso)} – ${formatMonthDay(endIso)}`
}

export function weekDaysFor(weekStart: string): WeekDayInfo[] | null {
  if (!isMonday(weekStart)) return null
  const days: WeekDayInfo[] = []
  for (let offset = 0; offset < 5; offset += 1) {
    const date = addDays(weekStart, offset)
    days.push({
      date,
      weekday: weekdayLabel(date),
      shortDate: formatShortDate(date),
      monthDay: formatMonthDay(date),
    })
  }
  return days
}

export function weekDatesFor(weekStart: string): string[] | null {
  const days = weekDaysFor(weekStart)
  return days ? days.map((day) => day.date) : null
}

export function weekRangeLabel(weekStart: string): string {
  if (!isMonday(weekStart)) return ''
  return dateRangeLabel(weekStart, addDays(weekStart, 4))
}

export function weekRangeFromDays(days: ReadonlyArray<{ date: string }>): string {
  if (!days || days.length === 0) return ''
  return dateRangeLabel(days[0].date, days[days.length - 1].date)
}

/** 学期内仅保留完整落在学期起止日期内的周一至周五工作周。 */
export function termWeekStarts(term: Pick<TermOption, 'start_date' | 'end_date'>): string[] {
  if (!isIsoDate(term.start_date) || !isIsoDate(term.end_date) || term.start_date > term.end_date) {
    return []
  }
  const firstMonday = mondayOf(term.start_date)
  if (!firstMonday) return []
  let start = firstMonday
  if (start < term.start_date) start = addDays(start, 7)
  const weeks: string[] = []
  let cursor = start
  while (cursor !== '' && addDays(cursor, 4) <= term.end_date) {
    weeks.push(cursor)
    cursor = addDays(cursor, 7)
  }
  return weeks
}

export function isWeekInTerm(term: Pick<TermOption, 'start_date' | 'end_date'>, weekStart: string): boolean {
  if (!isMonday(weekStart)) return false
  return termWeekStarts(term).includes(weekStart)
}

export function weekNumberInTerm(
  term: Pick<TermOption, 'start_date' | 'end_date'>,
  weekStart: string,
): number | null {
  const index = termWeekStarts(term).indexOf(weekStart)
  return index >= 0 ? index + 1 : null
}

/** 将候选周一收拢到学期内可用工作周；没有可用周返回 null。 */
export function clampWeekToTerm(
  term: Pick<TermOption, 'start_date' | 'end_date'>,
  candidateMonday: string | null,
): string | null {
  const weeks = termWeekStarts(term)
  if (weeks.length === 0) return null
  if (!candidateMonday) return weeks[0]
  if (candidateMonday <= weeks[0]) return weeks[0]
  const last = weeks[weeks.length - 1]
  if (candidateMonday >= last) return last
  return weeks.includes(candidateMonday) ? candidateMonday : weeks[0]
}

/** 默认选择包含当前日期的学期与本周；超出可用范围时选择可用邻近周/学期。 */
export function pickDefaultSelection(terms: TermOption[], todayIso: string): TargetSelection | null {
  if (!isIsoDate(todayIso)) return null
  const options = terms
    .map((term) => ({ term, weeks: termWeekStarts(term) }))
    .filter((entry) => entry.weeks.length > 0)
  if (options.length === 0) return null

  let chosen = options.find(
    (entry) => todayIso >= entry.term.start_date && todayIso <= entry.term.end_date,
  )
  if (!chosen) {
    let bestDistance = Number.POSITIVE_INFINITY
    for (const entry of options) {
      let distance = 0
      if (todayIso < entry.term.start_date) distance = daysBetween(todayIso, entry.term.start_date)
      else if (todayIso > entry.term.end_date) distance = daysBetween(entry.term.end_date, todayIso)
      if (distance < bestDistance) {
        bestDistance = distance
        chosen = entry
      }
    }
  }
  if (!chosen) return null
  const weekStart = clampWeekToTerm(chosen.term, mondayOf(todayIso))
  return weekStart ? { term_id: chosen.term.term_id, week_start: weekStart } : null
}

export function localTodayIso(now: Date = new Date()): string {
  return `${now.getFullYear()}-${pad2(now.getMonth() + 1)}-${pad2(now.getDate())}`
}
