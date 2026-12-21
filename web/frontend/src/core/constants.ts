import type { DayField, GameKey } from './types.ts'

export const API_BASE = '/api/web'

export const GAME_KEYS: readonly GameKey[] = [
  'collective_1',
  'collective_2',
  'free_choice_1',
  'focus_area',
]

export const GAME_LABELS: Record<GameKey, string> = {
  collective_1: '集体游戏一',
  collective_2: '集体游戏二',
  free_choice_1: '自选游戏',
  focus_area: '重点区域',
}

export const DAY_FIELD_LABELS: Record<DayField, string> = {
  morning_talk_topic: '晨谈话题',
  group_activity_theme: '集体活动主题',
}

export const LIMITS = {
  dayTextMax: 2000,
  gameNameMax: 200,
} as const

export const ISOLATION_LABEL = '隔离试用 · 仅使用模拟数据'

const UUID_LIKE_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i

/** 确认人只显示经验证的教师名；UUID、空值或缺失一律显示“搭班老师”。 */
export function confirmantName(value: unknown): string {
  const text = typeof value === 'string' ? value.trim() : ''
  if (text === '' || UUID_LIKE_RE.test(text)) return '搭班老师'
  return text
}
