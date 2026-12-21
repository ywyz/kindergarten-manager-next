import { cloneContent } from './content.ts'
import type { DayField, GameEntry, GameKey, WeekContent } from './types.ts'

function withGames(content: WeekContent, key: GameKey, entry: GameEntry | null): WeekContent {
  return {
    days: content.days,
    games: {
      ...content.games,
      [key]: entry,
    },
  }
}

export function setDayField(content: WeekContent, index: number, field: DayField, value: string): WeekContent {
  if (index < 0 || index >= content.days.length) return content
  return {
    days: content.days.map((day, i) => (i === index ? { ...day, [field]: value } : day)),
    games: content.games,
  }
}

export function setGameEntry(content: WeekContent, key: GameKey, entry: GameEntry | null): WeekContent {
  return withGames(content, key, entry ? { name: entry.name, date: entry.date ?? null } : null)
}

export function setGameName(content: WeekContent, key: GameKey, name: string): WeekContent {
  const current = content.games[key]
  if (!current) {
    if (name === '') return content
    return withGames(content, key, { name, date: null })
  }
  if (name === '' && (current.date ?? null) === null) {
    return withGames(content, key, null)
  }
  return withGames(content, key, { name, date: current.date ?? null })
}

export function setGameDate(content: WeekContent, key: GameKey, date: string | null): WeekContent {
  const current = content.games[key]
  if (!current) {
    if (date === null) return content
    return withGames(content, key, { name: '', date })
  }
  return withGames(content, key, { name: current.name, date })
}

export function clearGame(content: WeekContent, key: GameKey): WeekContent {
  return withGames(content, key, null)
}

export function resetDraftContent(content: WeekContent): WeekContent {
  return cloneContent(content)
}
