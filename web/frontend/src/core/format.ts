import { GAME_LABELS, WEEK_DAYS, weekdayForDate } from './constants.ts'
import type { GameEntry, GameKey } from './types.ts'
import type { FieldComparison, FieldValue } from './diff.ts'

const dateFormatter = new Intl.DateTimeFormat('zh-CN', {
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
  hour: '2-digit',
  minute: '2-digit',
  hourCycle: 'h23',
})

export function formatDateTime(iso: string): string {
  if (!iso) return '时间未知'
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return iso
  try {
    const parts = dateFormatter.formatToParts(date)
    const get = (type: Intl.DateTimeFormatPartTypes): string => parts.find((p) => p.type === type)?.value ?? ''
    const year = get('year')
    const month = get('month')
    const day = get('day')
    const hour = get('hour')
    const minute = get('minute')
    if (year && month && day && hour && minute) {
      return `${year}年${month}月${day}日 ${hour}:${minute}`
    }
    return dateFormatter.format(date)
  } catch {
    return date.toLocaleString('zh-CN', { hour12: false })
  }
}

export function formatMonthDay(iso: string): string {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso)
  if (!match) return iso
  return `${Number(match[2])}月${Number(match[3])}日`
}

export function weekRangeLabel(weekStart: string | null | undefined, days?: Array<{ date: string }>): string {
  const first = days && days[0] ? days[0].date : weekStart || WEEK_DAYS[0].date
  const last = days && days[days.length - 1] ? days[days.length - 1].date : WEEK_DAYS[WEEK_DAYS.length - 1].date
  if (first === last) return formatMonthDay(first)
  return `${formatMonthDay(first)} – ${formatMonthDay(last)}`
}

export function gameDateLabel(date: string | null | undefined): string {
  if (!date) return '日期未定'
  const info = WEEK_DAYS.find((d) => d.date === date)
  if (!info) return date
  return `${info.weekday} · ${info.monthDay}`
}

export function gameEntrySummary(entry: GameEntry | null | undefined): string {
  if (!entry) return '未安排'
  const name = entry.name.trim()
  if (!name) return entry.date ? `（待填写名称）· ${gameDateLabel(entry.date)}` : '未安排'
  return `${name} · ${gameDateLabel(entry.date)}`
}

export function fieldValueText(field: Pick<FieldComparison, 'kind' | 'label'>, value: FieldValue): string {
  if (field.kind === 'day') {
    const text = String(value ?? '')
    return text.trim() === '' ? '（留空）' : text
  }
  return gameEntrySummary(value as GameEntry | null)
}

export function fieldValueShort(field: Pick<FieldComparison, 'kind' | 'gameKey'>, value: FieldValue): string {
  if (field.kind === 'day') {
    const text = String(value ?? '').trim()
    return text === '' ? '（留空）' : text
  }
  return gameEntrySummary(value as GameEntry | null)
}

export function gameLabel(key: GameKey): string {
  return GAME_LABELS[key]
}

export function weekdayOnly(date: string | null | undefined): string {
  return weekdayForDate(date) || ''
}

export function formatCharCount(value: string, max: number): string {
  return `${value.length} / ${max}`
}

export function daySummaryLine(weekday: string, labels: { morning: string; group: string }): string {
  return `${weekday}：晨谈「${labels.morning || '留空'}」，集体活动「${labels.group || '留空'}」`
}
