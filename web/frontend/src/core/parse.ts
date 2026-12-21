import { isIsoDate, parseIsoDate, weekDatesFor } from './calendar.ts'
import { GAME_KEYS, LIMITS, confirmantName } from './constants.ts'
import type {
  ClassOption,
  ConfirmationSummary,
  Context,
  DayPlan,
  GamesPlan,
  OperationResult,
  Snapshot,
  TermOption,
  Week,
  WeekContent,
  WeekTarget,
} from './types.ts'

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i
const DAY_KEYS = ['date', 'morning_talk_topic', 'group_activity_theme']
const GAME_ENTRY_KEYS = ['name', 'date']

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}

function isUuidString(value: unknown): value is string {
  return typeof value === 'string' && UUID_RE.test(value)
}

function isNonEmptyText(value: unknown): value is string {
  return typeof value === 'string' && value.trim() !== ''
}

function isInt(value: unknown, min: number): value is number {
  return typeof value === 'number' && Number.isInteger(value) && value >= min
}

function onlyKeys(record: Record<string, unknown>, allowed: readonly string[]): boolean {
  return Object.keys(record).every((key) => allowed.includes(key))
}

function parseClassOption(raw: unknown): ClassOption | null {
  if (!isRecord(raw)) return null
  if (!isUuidString(raw.class_id) || !isNonEmptyText(raw.display_name)) return null
  return { class_id: raw.class_id, display_name: raw.display_name }
}

function parseTermOption(raw: unknown): TermOption | null {
  if (!isRecord(raw)) return null
  if (!isUuidString(raw.term_id) || !isNonEmptyText(raw.name)) return null
  if (!isIsoDate(raw.start_date) || !isIsoDate(raw.end_date)) return null
  if (raw.start_date > raw.end_date) return null
  return {
    term_id: raw.term_id,
    name: raw.name,
    start_date: raw.start_date,
    end_date: raw.end_date,
  }
}

export function parseContext(raw: unknown): Context | null {
  if (!isRecord(raw)) return null
  if (!isUuidString(raw.teacher_id)) return null
  if (!isNonEmptyText(raw.name) || !isNonEmptyText(raw.school)) return null
  if (!isNonEmptyText(raw.csrf)) return null
  if (!Array.isArray(raw.classes) || !Array.isArray(raw.terms)) return null

  const classes: ClassOption[] = []
  for (const item of raw.classes) {
    const parsed = parseClassOption(item)
    if (!parsed) return null
    classes.push(parsed)
  }
  const terms: TermOption[] = []
  for (const item of raw.terms) {
    const parsed = parseTermOption(item)
    if (!parsed) return null
    terms.push(parsed)
  }

  if (raw.class_id === null) {
    if (raw.class_name !== null) return null
    if (terms.length !== 0) return null
    return {
      teacher_id: raw.teacher_id,
      name: raw.name,
      school: raw.school,
      class_id: null,
      class_name: null,
      classes,
      terms,
      csrf: raw.csrf,
    }
  }
  if (!isUuidString(raw.class_id)) return null
  if (!isNonEmptyText(raw.class_name)) return null
  return {
    teacher_id: raw.teacher_id,
    name: raw.name,
    school: raw.school,
    class_id: raw.class_id,
    class_name: raw.class_name,
    classes,
    terms,
    csrf: raw.csrf,
  }
}

function parseOptionalDayText(value: unknown): string | null {
  if (value === null || value === undefined) return ''
  if (typeof value !== 'string') return null
  if (value.length > LIMITS.dayTextMax) return null
  return value
}

/**
 * 解析服务返回的正文：补齐周一至周五五天和四个游戏槽位，
 * null 文本转为空串；拒绝未知字段、越界日期与超长内容，避免静默丢数据。
 */
export function parseWeekContent(raw: unknown, weekStart: string): WeekContent | null {
  const dates = weekDatesFor(weekStart)
  if (!dates) return null
  if (!isRecord(raw)) return null
  if (!onlyKeys(raw, ['days', 'games'])) return null

  const rawDays = raw.days === undefined ? [] : raw.days
  if (!Array.isArray(rawDays) || rawDays.length > dates.length) return null
  const dayMap = new Map<string, { morning_talk_topic: string; group_activity_theme: string }>()
  for (const item of rawDays) {
    if (!isRecord(item)) return null
    if (!onlyKeys(item, DAY_KEYS)) return null
    if (typeof item.date !== 'string' || !dates.includes(item.date)) return null
    if (dayMap.has(item.date)) return null
    const morning = parseOptionalDayText(item.morning_talk_topic)
    const group = parseOptionalDayText(item.group_activity_theme)
    if (morning === null || group === null) return null
    dayMap.set(item.date, { morning_talk_topic: morning, group_activity_theme: group })
  }
  const days: DayPlan[] = dates.map((date) => {
    const existing = dayMap.get(date)
    return {
      date,
      morning_talk_topic: existing ? existing.morning_talk_topic : '',
      group_activity_theme: existing ? existing.group_activity_theme : '',
    }
  })

  const rawGames = raw.games === undefined ? {} : raw.games
  if (!isRecord(rawGames)) return null
  if (!onlyKeys(rawGames, GAME_KEYS)) return null
  const games: GamesPlan = {
    collective_1: null,
    collective_2: null,
    free_choice_1: null,
    focus_area: null,
  }
  for (const key of GAME_KEYS) {
    const entryRaw = rawGames[key]
    if (entryRaw === null || entryRaw === undefined) {
      games[key] = null
      continue
    }
    if (!isRecord(entryRaw) || !onlyKeys(entryRaw, GAME_ENTRY_KEYS)) return null
    let name = ''
    if (entryRaw.name !== null && entryRaw.name !== undefined) {
      if (typeof entryRaw.name !== 'string' || entryRaw.name.length > LIMITS.gameNameMax) return null
      name = entryRaw.name
    }
    let date: string | null = null
    if (entryRaw.date !== null && entryRaw.date !== undefined) {
      if (typeof entryRaw.date !== 'string' || !dates.includes(entryRaw.date)) return null
      date = entryRaw.date
    }
    games[key] = name.trim() === '' && date === null ? null : { name, date }
  }

  return { days, games }
}

export function parseSummary(raw: unknown): ConfirmationSummary | null {
  if (!isRecord(raw)) return null
  if (!isUuidString(raw.confirmation_id)) return null
  if (!isInt(raw.confirmation_version, 1)) return null
  if (!isInt(raw.version, 0)) return null
  if (typeof raw.confirmed_at !== 'string' || raw.confirmed_at.trim() === '') return null
  if (!Number.isFinite(Date.parse(raw.confirmed_at))) return null
  return {
    confirmation_id: raw.confirmation_id,
    confirmation_version: raw.confirmation_version,
    version: raw.version,
    confirmed_by: confirmantName(raw.confirmed_by),
    confirmed_at: raw.confirmed_at,
  }
}

export function parseWeek(raw: unknown, target: WeekTarget): Week | null {
  if (!isRecord(raw)) return null
  if (!isUuidString(raw.class_id) || raw.class_id !== target.class_id) return null
  if (!isUuidString(raw.term_id) || raw.term_id !== target.term_id) return null
  if (typeof raw.week_start !== 'string' || raw.week_start !== target.week_start) return null
  if (parseIsoDate(raw.week_start) === null) return null
  if (!isNonEmptyText(raw.class_name) || !isNonEmptyText(raw.term_name)) return null
  if (!isInt(raw.version, 0)) return null
  const content = parseWeekContent(raw.content, target.week_start)
  if (!content) return null
  if (!Array.isArray(raw.confirmations)) return null
  const confirmations: ConfirmationSummary[] = []
  for (const item of raw.confirmations) {
    const parsed = parseSummary(item)
    if (!parsed) return null
    confirmations.push(parsed)
  }
  return {
    class_id: raw.class_id,
    term_id: raw.term_id,
    week_start: raw.week_start,
    class_name: raw.class_name,
    term_name: raw.term_name,
    version: raw.version,
    content,
    confirmations,
  }
}

export function parseSnapshot(raw: unknown, target: WeekTarget): Snapshot | null {
  if (!isRecord(raw)) return null
  const summary = parseSummary(raw)
  if (!summary) return null
  const content = parseWeekContent(raw.content, target.week_start)
  if (!content) return null
  return { ...summary, content }
}

export function parseOperationResult(raw: unknown, target: WeekTarget): OperationResult | null {
  if (!isRecord(raw)) return null
  if (raw.kind === 'save') {
    const result = parseWeek(raw.result, target)
    return result ? { kind: 'save', result } : null
  }
  if (raw.kind === 'confirm') {
    const result = parseSnapshot(raw.result, target)
    return result ? { kind: 'confirm', result } : null
  }
  return null
}
