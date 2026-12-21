export type TeacherKey = 'a' | 'b'

export interface SessionInfo {
  token: string
  teacher: TeacherKey
  name: string
  school: string
  class_name: string
}

export interface DayPlan {
  date: string
  morning_talk_topic: string
  group_activity_theme: string
}

export type DayField = 'morning_talk_topic' | 'group_activity_theme'

export type GameKey = 'collective_1' | 'collective_2' | 'free_choice_1' | 'focus_area'

export interface GameEntry {
  name: string
  date: string | null
}

export type GamesPlan = Record<GameKey, GameEntry | null>

export interface WeekContent {
  days: DayPlan[]
  games: GamesPlan
}

export interface ConfirmationSummary {
  confirmation_id: string
  confirmation_version: number
  version: number
  confirmed_by: string
  confirmed_at: string
}

export interface Week {
  class_id: string
  term_id: string
  week_start: string
  class_name: string
  term_name: string
  version: number
  content: WeekContent
  confirmations: ConfirmationSummary[]
}

export interface Snapshot extends ConfirmationSummary {
  content: WeekContent
}

export interface SaveRequestBody {
  request_id: string
  expected_version: number
  content: WeekContent
}

export interface ConfirmRequestBody {
  request_id: string
  expected_version: number
}

export type OperationResult =
  | { kind: 'save'; result: Week }
  | { kind: 'confirm'; result: Snapshot }
