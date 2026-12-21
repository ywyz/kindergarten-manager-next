import { weekDaysFor } from './calendar.ts'
import { DAY_FIELD_LABELS, GAME_KEYS, GAME_LABELS } from './constants.ts'
import { gameEntryEquals, normalizeGameEntry } from './content.ts'
import type { DayField, GameEntry, GameKey, WeekContent } from './types.ts'

export type FieldValue = string | GameEntry | null
export type FieldStatus = 'unchanged' | 'same' | 'local-only' | 'remote-only' | 'conflict'

export interface FieldComparison {
  id: string
  kind: 'day' | 'game'
  label: string
  dayIndex: number | null
  dayDate: string | null
  dayField: DayField | null
  gameKey: GameKey | null
  base: FieldValue
  mine: FieldValue
  theirs: FieldValue
  mineChanged: boolean
  theirsChanged: boolean
  status: FieldStatus
}

export interface ThreeWayComparison {
  fields: FieldComparison[]
  conflicts: FieldComparison[]
  localOnly: FieldComparison[]
  remoteOnly: FieldComparison[]
  /** 双方改成同一内容或都未改的字段，无需处理 */
  aligned: FieldComparison[]
}

export function dayFieldId(index: number, field: DayField): string {
  return `day:${index}:${field}`
}

export function gameFieldId(key: GameKey): string {
  return `game:${key}`
}

function valueEquals(kind: 'day' | 'game', a: FieldValue, b: FieldValue): boolean {
  if (kind === 'day') return (a as string) === (b as string)
  return gameEntryEquals(a as GameEntry | null, b as GameEntry | null)
}

function classify(
  kind: 'day' | 'game',
  base: FieldValue,
  mine: FieldValue,
  theirs: FieldValue,
): { status: FieldStatus; mineChanged: boolean; theirsChanged: boolean } {
  const mineChanged = !valueEquals(kind, base, mine)
  const theirsChanged = !valueEquals(kind, base, theirs)
  if (valueEquals(kind, mine, theirs)) {
    return { status: mineChanged ? 'same' : 'unchanged', mineChanged, theirsChanged }
  }
  if (!mineChanged && theirsChanged) return { status: 'remote-only', mineChanged, theirsChanged }
  if (mineChanged && !theirsChanged) return { status: 'local-only', mineChanged, theirsChanged }
  if (!mineChanged && !theirsChanged) return { status: 'unchanged', mineChanged, theirsChanged }
  return { status: 'conflict', mineChanged, theirsChanged }
}

/**
 * 三方比较：base 为双方共同起点，mine 为本人草稿，theirs 为对方已保存的最新版本。
 * 只有双方把同一字段改成不同内容时才视为真实冲突；日期与星期由 weekStart 动态推导。
 */
export function compareThreeWay(
  base: WeekContent,
  mine: WeekContent,
  theirs: WeekContent,
  weekStart: string,
): ThreeWayComparison {
  const fields: FieldComparison[] = []
  const dayInfos = weekDaysFor(weekStart) ?? []

  for (let index = 0; index < 5; index += 1) {
    const info = dayInfos[index]
    const baseDay = base.days[index]
    const mineDay = mine.days[index]
    const theirsDay = theirs.days[index]
    for (const field of ['morning_talk_topic', 'group_activity_theme'] as DayField[]) {
      const baseVal = baseDay?.[field] ?? ''
      const mineVal = mineDay?.[field] ?? ''
      const theirsVal = theirsDay?.[field] ?? ''
      const result = classify('day', baseVal, mineVal, theirsVal)
      fields.push({
        id: dayFieldId(index, field),
        kind: 'day',
        label: `${info?.weekday ?? ''} · ${DAY_FIELD_LABELS[field]}`,
        dayIndex: index,
        dayDate: info?.date ?? null,
        dayField: field,
        gameKey: null,
        base: baseVal,
        mine: mineVal,
        theirs: theirsVal,
        ...result,
      })
    }
  }

  for (const key of GAME_KEYS) {
    const baseVal = normalizeGameEntry(base.games[key])
    const mineVal = normalizeGameEntry(mine.games[key])
    const theirsVal = normalizeGameEntry(theirs.games[key])
    const result = classify('game', baseVal, mineVal, theirsVal)
    fields.push({
      id: gameFieldId(key),
      kind: 'game',
      label: GAME_LABELS[key],
      dayIndex: null,
      dayDate: null,
      dayField: null,
      gameKey: key,
      base: baseVal,
      mine: mineVal,
      theirs: theirsVal,
      ...result,
    })
  }

  return {
    fields,
    conflicts: fields.filter((f) => f.status === 'conflict'),
    localOnly: fields.filter((f) => f.status === 'local-only'),
    remoteOnly: fields.filter((f) => f.status === 'remote-only'),
    aligned: fields.filter((f) => f.status === 'same' || f.status === 'unchanged'),
  }
}

function cloneFieldValue(kind: 'day' | 'game', value: FieldValue): FieldValue {
  if (kind === 'day') return value as string
  const entry = value as GameEntry | null
  return entry ? { name: entry.name, date: entry.date ?? null } : null
}

function applyValue(content: WeekContent, field: FieldComparison, value: FieldValue): void {
  if (field.kind === 'day' && field.dayIndex !== null && field.dayField) {
    const day = content.days[field.dayIndex]
    if (day) day[field.dayField] = value as string
    return
  }
  if (field.kind === 'game' && field.gameKey) {
    content.games[field.gameKey] = cloneFieldValue('game', value) as GameEntry | null
  }
}

export interface MergeResult {
  content: WeekContent
  unresolved: string[]
}

/**
 * 按三方比较与用户选择生成合并结果：
 * - 未改动的对方更新（remote-only）自动采用最新版本
 * - 仅本人修改（local-only）保留本人内容
 * - 双方改成相同内容（same）直接采用
 * - 真实冲突（conflict）按 choices 选择，未选择则计入 unresolved 并暂留 base 内容
 */
export function mergeThreeWay(
  comparison: ThreeWayComparison,
  choices: Record<string, 'mine' | 'theirs'> = {},
  weekStart: string,
): MergeResult {
  const dayInfos = weekDaysFor(weekStart) ?? []
  const content: WeekContent = {
    days: dayInfos.map((info) => ({
      date: info.date,
      morning_talk_topic: '',
      group_activity_theme: '',
    })),
    games: {
      collective_1: null,
      collective_2: null,
      free_choice_1: null,
      focus_area: null,
    },
  }
  // 先填入一个完整骨架：优先使用最新版本内容，再由各字段比较结果覆盖
  for (const field of comparison.fields) {
    if (field.status === 'remote-only' || field.status === 'same') {
      applyValue(content, field, cloneFieldValue(field.kind, field.theirs))
    } else if (field.status === 'local-only') {
      applyValue(content, field, cloneFieldValue(field.kind, field.mine))
    } else if (field.status === 'unchanged') {
      applyValue(content, field, cloneFieldValue(field.kind, field.theirs))
    } else {
      const choice = choices[field.id]
      if (choice === 'mine') applyValue(content, field, cloneFieldValue(field.kind, field.mine))
      else if (choice === 'theirs') applyValue(content, field, cloneFieldValue(field.kind, field.theirs))
      else applyValue(content, field, cloneFieldValue(field.kind, field.base))
    }
  }
  const unresolved = comparison.conflicts
    .filter((field) => choices[field.id] !== 'mine' && choices[field.id] !== 'theirs')
    .map((field) => field.id)
  return { content, unresolved }
}
