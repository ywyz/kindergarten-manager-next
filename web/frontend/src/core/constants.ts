import type { DayField, GameKey, TeacherKey } from './types.ts'

export const API_BASE = '/api/web'

export const WEEK_PATH = '/classes/sun-1/weekly/autumn-26/2026-12-21'

export const WEEK_NUMBER = 17

export interface WeekDayInfo {
  date: string
  weekday: string
  shortDate: string
  monthDay: string
}

export const WEEK_DAYS: readonly WeekDayInfo[] = [
  { date: '2026-12-21', weekday: '周一', shortDate: '12.21', monthDay: '12月21日' },
  { date: '2026-12-22', weekday: '周二', shortDate: '12.22', monthDay: '12月22日' },
  { date: '2026-12-23', weekday: '周三', shortDate: '12.23', monthDay: '12月23日' },
  { date: '2026-12-24', weekday: '周四', shortDate: '12.24', monthDay: '12月24日' },
  { date: '2026-12-25', weekday: '周五', shortDate: '12.25', monthDay: '12月25日' },
]

export const WEEK_DATES: readonly string[] = WEEK_DAYS.map((d) => d.date)

export const DAY_LABELS: readonly string[] = WEEK_DAYS.map((d) => d.weekday)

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

export const SCHOOL_NAME = '向日葵幼儿园'
export const CLASS_NAME = '中一班'
export const TERM_LABEL = '2026 学年第一学期'

export interface TeacherProfile {
  key: TeacherKey
  name: string
  avatarChar: string
  tone: 'emerald' | 'apricot'
}

export const TEACHERS: Record<TeacherKey, TeacherProfile> = {
  a: { key: 'a', name: '林老师', avatarChar: '林', tone: 'emerald' },
  b: { key: 'b', name: '陈老师', avatarChar: '陈', tone: 'apricot' },
}

export const TEACHER_ORDER: readonly TeacherKey[] = ['a', 'b']

export function isTeacherKey(value: unknown): value is TeacherKey {
  return value === 'a' || value === 'b'
}

export function teacherName(key: TeacherKey | string): string {
  if (key === 'a') return TEACHERS.a.name
  if (key === 'b') return TEACHERS.b.name
  return String(key)
}

export function weekdayForDate(date: string | null | undefined): string {
  const info = WEEK_DAYS.find((d) => d.date === date)
  return info ? info.weekday : ''
}

export function shortDateFor(date: string | null | undefined): string {
  const info = WEEK_DAYS.find((d) => d.date === date)
  return info ? info.shortDate : ''
}
