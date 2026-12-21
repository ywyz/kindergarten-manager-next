import { weekDatesFor, weekDaysFor } from './calendar.ts'
import { GAME_KEYS, LIMITS, confirmantName } from './constants.ts'
import type {
  ConfirmationSummary,
  DayPlan,
  GameEntry,
  GameKey,
  GamesPlan,
  Snapshot,
  Week,
  WeekContent,
} from './types.ts'

export interface ValidationIssue {
  path: string
  message: string
}

function cloneGameEntry(entry: GameEntry | null | undefined): GameEntry | null {
  if (!entry) return null
  return { name: entry.name, date: entry.date ?? null }
}

function emptyGames(): GamesPlan {
  return {
    collective_1: null,
    collective_2: null,
    free_choice_1: null,
    focus_area: null,
  }
}

export function cloneContent(content: WeekContent): WeekContent {
  return {
    days: content.days.map((d) => ({
      date: d.date,
      morning_talk_topic: d.morning_talk_topic ?? '',
      group_activity_theme: d.group_activity_theme ?? '',
    })),
    games: {
      collective_1: cloneGameEntry(content.games?.collective_1),
      collective_2: cloneGameEntry(content.games?.collective_2),
      free_choice_1: cloneGameEntry(content.games?.free_choice_1),
      focus_area: cloneGameEntry(content.games?.focus_area),
    },
  }
}

export function cloneSummary(summary: ConfirmationSummary): ConfirmationSummary {
  return {
    confirmation_id: summary.confirmation_id,
    confirmation_version: summary.confirmation_version,
    version: summary.version,
    confirmed_by: confirmantName(summary.confirmed_by),
    confirmed_at: summary.confirmed_at,
  }
}

export function cloneWeek(week: Week): Week {
  return {
    class_id: week.class_id,
    term_id: week.term_id,
    week_start: week.week_start,
    class_name: week.class_name,
    term_name: week.term_name,
    version: week.version,
    content: cloneContent(week.content),
    confirmations: (week.confirmations ?? []).map(cloneSummary),
  }
}

export function cloneSnapshot(snapshot: Snapshot): Snapshot {
  return {
    ...cloneSummary(snapshot),
    content: cloneContent(snapshot.content),
  }
}

export function normalizeGameEntry(entry: GameEntry | null | undefined): GameEntry | null {
  if (!entry) return null
  const name = typeof entry.name === 'string' ? entry.name.trim() : ''
  const date = entry.date ?? null
  if (name === '' && date === null) return null
  return { name, date }
}

/** 将草稿整理为可提交的规范结构：去掉游戏名称首尾空白，空游戏归为 null。 */
export function normalizeContent(content: WeekContent): WeekContent {
  const days: DayPlan[] = (content.days ?? []).map((d) => ({
    date: d.date,
    morning_talk_topic: typeof d.morning_talk_topic === 'string' ? d.morning_talk_topic : '',
    group_activity_theme: typeof d.group_activity_theme === 'string' ? d.group_activity_theme : '',
  }))
  const games = emptyGames()
  for (const key of GAME_KEYS) {
    games[key] = normalizeGameEntry(content.games?.[key])
  }
  return { days, games }
}

export function gameEntryEquals(a: GameEntry | null, b: GameEntry | null): boolean {
  if (a === null || b === null) return a === b
  return a.name === b.name && a.date === b.date
}

export function contentEquals(a: WeekContent | null | undefined, b: WeekContent | null | undefined): boolean {
  if (!a || !b) return a === b
  const na = normalizeContent(a)
  const nb = normalizeContent(b)
  if (na.days.length !== nb.days.length) return false
  for (let i = 0; i < na.days.length; i += 1) {
    const da = na.days[i]
    const db = nb.days[i]
    if (da.date !== db.date) return false
    if (da.morning_talk_topic !== db.morning_talk_topic) return false
    if (da.group_activity_theme !== db.group_activity_theme) return false
  }
  for (const key of GAME_KEYS) {
    if (!gameEntryEquals(na.games[key], nb.games[key])) return false
  }
  return true
}

/** 按目标周的周一至周五校验正文；日期必须动态匹配当天。 */
export function validateContent(content: WeekContent, weekStart: string): ValidationIssue[] {
  const issues: ValidationIssue[] = []
  const dates = weekDatesFor(weekStart)
  if (!dates) {
    return [{ path: 'week_start', message: '周开始日期不是有效的 ISO 周一。' }]
  }
  if (!content || !Array.isArray(content.days)) {
    return [{ path: 'content.days', message: '周计划内容格式不正确。' }]
  }
  if (content.days.length !== dates.length) {
    issues.push({ path: 'content.days', message: '周计划必须包含周一至周五共五天。' })
  }
  content.days.forEach((day, index) => {
    if (!day || typeof day !== 'object') {
      issues.push({ path: `days.${index}`, message: '日期内容格式不正确。' })
      return
    }
    if (day.date !== dates[index]) {
      issues.push({ path: `days.${index}.date`, message: '日期顺序与本周不匹配。' })
    }
    if (typeof day.morning_talk_topic !== 'string') {
      issues.push({ path: `days.${index}.morning_talk_topic`, message: '晨谈话题必须是文字。' })
    } else if (day.morning_talk_topic.length > LIMITS.dayTextMax) {
      issues.push({
        path: `days.${index}.morning_talk_topic`,
        message: `晨谈话题不能超过 ${LIMITS.dayTextMax} 字。`,
      })
    }
    if (typeof day.group_activity_theme !== 'string') {
      issues.push({ path: `days.${index}.group_activity_theme`, message: '集体活动主题必须是文字。' })
    } else if (day.group_activity_theme.length > LIMITS.dayTextMax) {
      issues.push({
        path: `days.${index}.group_activity_theme`,
        message: `集体活动主题不能超过 ${LIMITS.dayTextMax} 字。`,
      })
    }
  })

  const games = content.games
  if (!games || typeof games !== 'object') {
    issues.push({ path: 'content.games', message: '游戏安排格式不正确。' })
    return issues
  }
  for (const key of GAME_KEYS) {
    const entry = games[key]
    if (entry === null || entry === undefined) continue
    if (typeof entry !== 'object') {
      issues.push({ path: `games.${key}`, message: '游戏安排格式不正确。' })
      continue
    }
    if (typeof entry.name !== 'string') {
      issues.push({ path: `games.${key}.name`, message: '游戏名称必须是文字。' })
    } else {
      const trimmed = entry.name.trim()
      if (trimmed.length === 0) {
        issues.push({ path: `games.${key}.name`, message: '请填写游戏名称，或清空此项。' })
      } else if (trimmed.length > LIMITS.gameNameMax) {
        issues.push({ path: `games.${key}.name`, message: `游戏名称不能超过 ${LIMITS.gameNameMax} 字。` })
      }
    }
    if (entry.date !== null && entry.date !== undefined) {
      if (typeof entry.date !== 'string' || !dates.includes(entry.date)) {
        issues.push({ path: `games.${key}.date`, message: '游戏日期必须在本周周一至周五内。' })
      }
    }
  }
  return issues
}

/** 构造提交给 POST save 的正文字段，只包含合同允许的字段。 */
export function toWireContent(content: WeekContent): WeekContent {
  const normalized = normalizeContent(content)
  return {
    days: normalized.days.map((d) => ({
      date: d.date,
      morning_talk_topic: d.morning_talk_topic,
      group_activity_theme: d.group_activity_theme,
    })),
    games: {
      collective_1: cloneGameEntry(normalized.games.collective_1),
      collective_2: cloneGameEntry(normalized.games.collective_2),
      free_choice_1: cloneGameEntry(normalized.games.free_choice_1),
      focus_area: cloneGameEntry(normalized.games.focus_area),
    },
  }
}

export function isGameVisiblyEmpty(entry: GameEntry | null | undefined): boolean {
  if (!entry) return true
  return entry.name.trim() === '' && (entry.date ?? null) === null
}

export function gamesForDate(content: WeekContent, date: string): Array<{ key: GameKey; entry: GameEntry }> {
  const result: Array<{ key: GameKey; entry: GameEntry }> = []
  for (const key of GAME_KEYS) {
    const entry = content.games[key]
    if (entry && entry.date === date && entry.name.trim() !== '') {
      result.push({ key, entry })
    }
  }
  return result
}

export interface ContentStats {
  filledDayFields: number
  totalDayFields: number
  filledGames: number
  totalGames: number
}

export function contentStats(content: WeekContent): ContentStats {
  const normalized = normalizeContent(content)
  let filledDayFields = 0
  for (const d of normalized.days) {
    if (d.morning_talk_topic.trim() !== '') filledDayFields += 1
    if (d.group_activity_theme.trim() !== '') filledDayFields += 1
  }
  let filledGames = 0
  for (const key of GAME_KEYS) {
    if (normalized.games[key]) filledGames += 1
  }
  return {
    filledDayFields,
    totalDayFields: normalized.days.length * 2,
    filledGames,
    totalGames: GAME_KEYS.length,
  }
}

export function summaryFromSnapshot(snapshot: Snapshot): ConfirmationSummary {
  return {
    confirmation_id: snapshot.confirmation_id,
    confirmation_version: snapshot.confirmation_version,
    version: snapshot.version,
    confirmed_by: confirmantName(snapshot.confirmed_by),
    confirmed_at: snapshot.confirmed_at,
  }
}

/** 将确认摘要按 confirmation_version 从新到旧去重合并。 */
export function mergeConfirmations(
  existing: ConfirmationSummary[],
  incoming: ConfirmationSummary[],
): ConfirmationSummary[] {
  const map = new Map<string, ConfirmationSummary>()
  for (const item of [...existing, ...incoming]) {
    if (!item || typeof item.confirmation_id !== 'string') continue
    map.set(item.confirmation_id, cloneSummary(item))
  }
  return [...map.values()].sort((a, b) => b.confirmation_version - a.confirmation_version)
}

export function upsertConfirmation(week: Week, summary: ConfirmationSummary): void {
  week.confirmations = mergeConfirmations(week.confirmations ?? [], [summary])
}

/** 仅用于界面需要列出五天时兜底；空列表表示周起始日无效。 */
export function emptyWeekContent(weekStart: string): WeekContent | null {
  const days = weekDaysFor(weekStart)
  if (!days) return null
  return {
    days: days.map((day) => ({
      date: day.date,
      morning_talk_topic: '',
      group_activity_theme: '',
    })),
    games: emptyGames(),
  }
}
