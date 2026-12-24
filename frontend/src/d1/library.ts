/**
 * Typed client and pure projections for the school activity library.
 *
 * The desktop only talks to the existing authenticated local collaboration
 * proxy.  Share payloads use the five stable section codes and the publicly
 * agreed fields of ``adopted_content``; local group/game ids, raw lesson
 * plans, reflection, dates, classes and children's material never leave the
 * local archive.
 */

import { apiGet, apiPost, apiPut, pathSegment } from './client.ts'
import { buildAdoptedContent, type PlanContentForm } from '../daily-plan-content.ts'
import type { AdoptedContent } from '../types'
import type { GameLocation } from './types'

export const LIBRARY_BASE = '/api/local/collaboration/library/activities'
export const LIBRARY_CONTENT_SCHEMA_VERSION = 1

export type LibrarySectionCode =
  | 'morning_games'
  | 'morning_talk'
  | 'group_activity'
  | 'post_group_games'
  | 'afternoon_outdoor'

export type LibraryAgeBand = 'small' | 'middle' | 'large'

export interface LibrarySectionMeta {
  code: LibrarySectionCode
  label: string
  documentLabel: string
}

export const LIBRARY_SECTIONS: readonly LibrarySectionMeta[] = [
  { code: 'morning_games', label: '晨间活动', documentLabel: 'morning' },
  { code: 'morning_talk', label: '晨间谈话', documentLabel: 'talk' },
  { code: 'group_activity', label: '集体活动', documentLabel: 'group' },
  { code: 'post_group_games', label: '活动后游戏', documentLabel: 'post' },
  { code: 'afternoon_outdoor', label: '下午户外', documentLabel: 'afternoon' },
]

export const LIBRARY_SECTION_LABELS: Record<LibrarySectionCode, string> = {
  morning_games: '晨间活动',
  morning_talk: '晨间谈话',
  group_activity: '集体活动',
  post_group_games: '活动后游戏',
  afternoon_outdoor: '下午户外',
}

export const LIBRARY_GRADE_LABELS: Record<LibraryAgeBand, string> = {
  small: '小班',
  middle: '中班',
  large: '大班',
}

export interface LibraryGameContent {
  name: string
}

export interface LibraryMorningGroupContent {
  group_kind: 'collective' | 'free_choice'
  games: LibraryGameContent[]
  focus_guidance: string
  shared_objectives: string
  guidance_points: string
}

export interface LibraryMorningTalkContent {
  topic: string
  questions: string
}

export interface LibraryGroupActivityContent {
  theme: string
  objectives: string
  preparation: string
  key_points: string
  difficult_points: string
  process: string
}

export interface LibraryPostGroupContent {
  context_kind: 'area' | 'outdoor' | 'special_room'
  area: string
  games: LibraryGameContent[]
  focus_guidance: string
  objectives: string
  guidance: string
  support_strategy: string
}

export interface LibraryAfternoonContent {
  area: string
  games: LibraryGameContent[]
  observation_focus: string
  objectives: string
  guidance: string
  support_strategy: string
}

export type LibrarySectionContent =
  | LibraryMorningGroupContent[]
  | LibraryMorningTalkContent
  | LibraryGroupActivityContent
  | LibraryPostGroupContent[]
  | LibraryAfternoonContent

export interface LibraryActivitySummary {
  id: string
  version_no: number
  title: string
  age_band: LibraryAgeBand
  summary: string | null
  tags: string[]
  author_teacher_id: string | null
  author_name: string
  section_codes: LibrarySectionCode[]
  updated_at: string
  snippet: string
}

export interface LibraryActivitySection {
  section_code: LibrarySectionCode
  section_title: string
  content_schema_version: number
  content: LibrarySectionContent
}

export interface LibraryActivityDetail extends LibraryActivitySummary {
  teaching_tip: string | null
  sections: LibraryActivitySection[]
}

export interface LibrarySearchInput {
  q?: string
  age_band?: LibraryAgeBand
  section_code?: LibrarySectionCode
  offset?: number
  limit?: number
}

export interface LibraryListResult {
  items: LibraryActivitySummary[]
  total: number
}

export interface LibraryShareSectionInput {
  section_code: LibrarySectionCode
  content_schema_version: number
  content: LibrarySectionContent
}

export interface LibraryShareInput {
  title: string
  age_band: LibraryAgeBand
  summary: string | null
  tags: string[]
  teaching_tip: string | null
  sections: LibraryShareSectionInput[]
}

export interface LibraryUpdateInput extends LibraryShareInput {
  expected_version_no: number
}
/**
 * Idempotent daily-plan auto-share.  ``plan_id`` is the local plan id; the
 * collaboration service derives the stable share identity from the
 * authenticated teacher plus this id, so a retry/restart cannot create a
 * second activity.  ``share_rev`` is the saved content version.
 */
export interface LibraryAutoShareInput extends LibraryShareInput {
  plan_id: string
  share_rev: number
}

export interface ActivitySource {
  activity_id: string
  version_no: number
}

export interface ActivitySourceMap {
  [section: string]: ActivitySource | undefined
}

export interface LibraryApplySection {
  section_code: LibrarySectionCode
  content: LibrarySectionContent
}

export interface LibraryFacilityWarning {
  section_code: LibrarySectionCode
  group_index: number
  unmatched: string[]
  available: string[]
  message: string
}

export interface LibraryFacilityChoice {
  names: string[]
  available: string[]
  unmatched: string[]
}

export interface LibraryFacilityResult {
  content: LibrarySectionContent
  choices: LibraryFacilityChoice[]
  warnings: LibraryFacilityWarning[]
}

export interface LibraryApplyEvent {
  activity_id: string
  version_no: number
  title: string
  sections: LibraryApplySection[]
  replace: Partial<Record<LibrarySectionCode, boolean>>
  warnings: LibraryFacilityWarning[]
}

export interface LibraryApi {
  list(input?: LibrarySearchInput): Promise<LibraryListResult>
  detail(id: string, versionNo?: number): Promise<LibraryActivityDetail>
  create(input: LibraryShareInput): Promise<LibraryActivityDetail>
  update(id: string, input: LibraryUpdateInput): Promise<LibraryActivityDetail>
  autoShare(input: LibraryAutoShareInput): Promise<LibraryActivityDetail>
  withdraw(id: string): Promise<unknown>
}

export function isLibrarySectionCode(value: unknown): value is LibrarySectionCode {
  return typeof value === 'string' && value in LIBRARY_SECTION_LABELS
}

export function isLibraryAgeBand(value: unknown): value is LibraryAgeBand {
  return value === 'small' || value === 'middle' || value === 'large'
}

export function librarySectionLabel(code: string): string {
  return isLibrarySectionCode(code) ? LIBRARY_SECTION_LABELS[code] : code
}

/** Map the document's locate key to the library's stable section code. */
export function layoutSectionToLibrarySection(
  layout: string,
): LibrarySectionCode | null {
  const found = LIBRARY_SECTIONS.find((item) => item.documentLabel === layout)
  return found?.code ?? null
}

function text(value: unknown): string {
  return typeof value === 'string' ? value : ''
}

function objectValue(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {}
}

function arrayValue(value: unknown): unknown[] {
  return Array.isArray(value) ? value : []
}

function gameContents(value: unknown): LibraryGameContent[] {
  return arrayValue(value).map((game) => ({ name: text(objectValue(game).name) }))
}

/**
 * Project one adopted-content section onto the public library field subset.
 * Sender ids, ``_tmp`` keys and every private/local field are dropped.
 */
export function projectLibrarySectionContent(
  section: LibrarySectionCode,
  content: AdoptedContent | Record<string, unknown> | null | undefined,
): LibrarySectionContent {
  const root = objectValue(content)
  if (section === 'morning_games') {
    return arrayValue(root.morning_games).map((raw) => {
      const group = objectValue(raw)
      return {
        group_kind: group.group_kind === 'free_choice' ? 'free_choice' : 'collective',
        games: gameContents(group.games),
        focus_guidance: text(group.focus_guidance),
        shared_objectives: text(group.shared_objectives),
        guidance_points: text(group.guidance_points),
      }
    })
  }
  if (section === 'morning_talk') {
    const talk = objectValue(root.morning_talk)
    return { topic: text(talk.topic), questions: text(talk.questions) }
  }
  if (section === 'group_activity') {
    const activity = objectValue(root.group_activity)
    return {
      theme: text(activity.theme),
      objectives: text(activity.objectives),
      preparation: text(activity.preparation),
      key_points: text(activity.key_points),
      difficult_points: text(activity.difficult_points),
      process: text(activity.process),
    }
  }
  if (section === 'post_group_games') {
    return arrayValue(root.post_group_games).map((raw) => {
      const group = objectValue(raw)
      const kind = group.context_kind
      const contextKind: LibraryPostGroupContent['context_kind'] =
        kind === 'outdoor' || kind === 'special_room' ? kind : 'area'
      return {
        context_kind: contextKind,
        area: text(group.area),
        games: gameContents(group.games),
        focus_guidance: text(group.focus_guidance),
        objectives: text(group.objectives),
        guidance: text(group.guidance),
        support_strategy: text(group.support_strategy),
      }
    })
  }
  const afternoon = objectValue(root.afternoon_outdoor)
  return {
    area: text(afternoon.area),
    games: gameContents(afternoon.games),
    observation_focus: text(afternoon.observation_focus),
    objectives: text(afternoon.objectives),
    guidance: text(afternoon.guidance),
    support_strategy: text(afternoon.support_strategy),
  }
}

export function projectLibrarySectionFromForm(
  section: LibrarySectionCode,
  form: PlanContentForm,
): LibrarySectionContent {
  return projectLibrarySectionContent(section, buildAdoptedContent(form))
}

/** Whether a projected section carries real teacher-visible content. */
export function librarySectionHasContent(
  section: LibrarySectionCode,
  content: LibrarySectionContent | null | undefined,
): boolean {
  if (section === 'morning_games' || section === 'post_group_games') {
    return Array.isArray(content) && content.length > 0
  }
  if (!content || typeof content !== 'object' || Array.isArray(content)) {
    return false
  }
  if (section === 'morning_talk') {
    const value = content as LibraryMorningTalkContent
    return value.topic.trim() !== '' || value.questions.trim() !== ''
  }
  if (section === 'group_activity') {
    const value = content as LibraryGroupActivityContent
    return [
      value.theme,
      value.objectives,
      value.preparation,
      value.key_points,
      value.difficult_points,
      value.process,
    ].some((item) => item.trim() !== '')
  }
  const value = content as LibraryAfternoonContent
  return (
    value.games.length > 0
    || [
      value.area,
      value.observation_focus,
      value.objectives,
      value.guidance,
      value.support_strategy,
    ].some((item) => item.trim() !== '')
  )
}

export function parseLibraryTags(value: string): string[] {
  const seen = new Set<string>()
  const result: string[] = []
  for (const raw of value.split(/[\n,，、;；]+/)) {
    const tag = raw.trim()
    if (!tag || seen.has(tag)) continue
    seen.add(tag)
    result.push(tag)
  }
  return result
}

export function libraryTagsText(tags: string[] | null | undefined): string {
  return (tags ?? []).join('、')
}

export function parseNameList(value: string): string[] {
  const seen = new Set<string>()
  const names: string[] = []
  for (const raw of value.split(/[\n,，、;；]+/)) {
    const name = raw.trim()
    if (!name || seen.has(name)) continue
    seen.add(name)
    names.push(name)
  }
  return names
}

function redactValue(value: unknown, names: string[]): unknown {
  if (typeof value === 'string') {
    let output = value
    for (const name of names) {
      if (!name) continue
      output = output.split(name).join('某某')
    }
    return output
  }
  if (Array.isArray(value)) return value.map((item) => redactValue(item, names))
  if (value && typeof value === 'object') {
    const output: Record<string, unknown> = {}
    for (const [key, item] of Object.entries(value as Record<string, unknown>)) {
      output[key] = redactValue(item, names)
    }
    return output
  }
  return value
}

/** Replace teacher-supplied names in every text field of a projected section. */
export function redactLibrarySectionNames(
  content: LibrarySectionContent,
  names: string[],
): LibrarySectionContent {
  return redactValue(content, names) as LibrarySectionContent
}

function firstGameName(content: unknown): string {
  for (const entry of arrayValue(content)) {
    const object = objectValue(entry)
    const direct = text(object.name).trim()
    if (direct) return direct
    for (const game of arrayValue(object.games)) {
      const name = text(objectValue(game).name).trim()
      if (name) return name
    }
  }
  return ''
}

/**
 * Derive a public title suggestion from ONLY the selected projected sections.
 *
 * The teacher's local date, ids, raw lesson, reflection, activity status and
 * unselected columns are never inspected.  Falls back to the neutral
 * ``园本活动`` instead of inventing a date.
 */
export function libraryTitleFromSelectedSections(
  sections: Array<{
    section_code: LibrarySectionCode
    content: LibrarySectionContent
  }>,
): string {
  const byCode = new Map(sections.map((section) => [section.section_code, section.content]))
  const activity = byCode.get('group_activity') as
    | LibraryGroupActivityContent
    | undefined
  if (activity?.theme?.trim()) return activity.theme.trim().slice(0, 100)
  const talk = byCode.get('morning_talk') as LibraryMorningTalkContent | undefined
  if (talk?.topic?.trim()) return talk.topic.trim().slice(0, 100)
  const morningGame = firstGameName(byCode.get('morning_games'))
  if (morningGame) return morningGame.slice(0, 100)
  const post = byCode.get('post_group_games') as
    | LibraryPostGroupContent[]
    | undefined
  const postGame = firstGameName(post)
  if (postGame) return postGame.slice(0, 100)
  const postArea = Array.isArray(post)
    ? post.map((group) => group.area.trim()).find(Boolean) ?? ''
    : ''
  if (postArea) return postArea.slice(0, 100)
  const afternoon = byCode.get('afternoon_outdoor') as
    | LibraryAfternoonContent
    | undefined
  const afternoonGame = firstGameName(afternoon?.games)
  if (afternoonGame) return afternoonGame.slice(0, 100)
  if (afternoon?.area?.trim()) return afternoon.area.trim().slice(0, 100)
  return '园本活动'
}

export function defaultLibraryTitle(
  content: AdoptedContent | null | undefined,
): string {
  return libraryTitleFromSelectedSections(
    LIBRARY_SECTIONS.map((meta) => ({
      section_code: meta.code,
      content: projectLibrarySectionContent(meta.code, content),
    })),
  )
}

export function formatLibraryTime(value: string | null | undefined): string {
  if (!value) return ''
  const normalized = value.replace('T', ' ')
  return normalized.length > 16 ? normalized.slice(0, 16) : normalized
}

/**
 * Apply one imported section to a cloned form.  Only that section is replaced;
 * every other field, row id and unsaved input stays exactly as it was.  The
 * sender's group/game ids are intentionally not copied.
 */
export function applyLibrarySectionToForm(
  form: PlanContentForm,
  section: LibrarySectionCode,
  content: LibrarySectionContent,
): PlanContentForm {
  const next = JSON.parse(JSON.stringify(form)) as PlanContentForm
  if (section === 'morning_games') {
    next.morning_games = (content as LibraryMorningGroupContent[]).map(
      (group) => ({
        group_kind: group.group_kind,
        games: group.games.map((game) => ({ name: game.name })),
        focus_guidance: group.focus_guidance,
        shared_objectives: group.shared_objectives,
        guidance_points: group.guidance_points,
      }),
    )
    return next
  }
  if (section === 'morning_talk') {
    const talk = content as LibraryMorningTalkContent
    next.morning_talk = { topic: talk.topic, questions: talk.questions }
    return next
  }
  if (section === 'group_activity') {
    const activity = content as LibraryGroupActivityContent
    next.group_activity = {
      theme: activity.theme,
      objectives: activity.objectives,
      preparation: activity.preparation,
      key_points: activity.key_points,
      difficult_points: activity.difficult_points,
      process: activity.process,
    }
    return next
  }
  if (section === 'post_group_games') {
    next.post_group_games = (content as LibraryPostGroupContent[]).map(
      (group) => ({
        context_kind: group.context_kind,
        area: group.area,
        games: group.games.map((game) => ({ name: game.name })),
        focus_guidance: group.focus_guidance,
        objectives: group.objectives,
        guidance: group.guidance,
        support_strategy: group.support_strategy,
      }),
    )
    return next
  }
  const afternoon = content as LibraryAfternoonContent
  next.afternoon_outdoor = {
    area: afternoon.area,
    games: afternoon.games.map((game) => ({ name: game.name })),
    observation_focus: afternoon.observation_focus,
    objectives: afternoon.objectives,
    guidance: afternoon.guidance,
    support_strategy: afternoon.support_strategy,
  }
  return next
}

function splitFacilityNames(value: string): string[] {
  const seen = new Set<string>()
  const result: string[] = []
  for (const raw of value.split(/[\n,，、;；]+/)) {
    const name = raw.trim()
    if (!name || seen.has(name)) continue
    seen.add(name)
    result.push(name)
  }
  return result
}

function facilityOptions(
  locations: GameLocation[],
  kind: 'area' | 'outdoor' | 'special_room',
): string[] {
  const seen = new Set<string>()
  const result: string[] = []
  for (const location of locations) {
    if (location.kind !== kind) continue
    const name = (location.name ?? '').trim()
    if (!name || seen.has(name)) continue
    seen.add(name)
    result.push(name)
  }
  return result
}

const CONTEXT_KIND_LABELS: Record<string, string> = {
  area: '室内区域',
  outdoor: '户外',
  special_room: '专用室',
}

/**
 * Match imported facility text against the target class's current options.
 * Available options win; names the class does not offer are removed and
 * reported so the teacher can reselect.  When the class has no options of the
 * needed kind the original text is kept with an explicit warning rather than
 * silently deleting content.
 */
export function mapLibraryFacilities(
  section: LibrarySectionCode,
  content: LibrarySectionContent,
  locations: GameLocation[],
): LibraryFacilityResult {
  const clone = JSON.parse(JSON.stringify(content)) as LibrarySectionContent
  const warnings: LibraryFacilityWarning[] = []
  const choices: LibraryFacilityChoice[] = []
  if (section !== 'post_group_games' && section !== 'afternoon_outdoor') {
    return { content: clone, choices, warnings }
  }
  if (section === 'post_group_games') {
    const groups = clone as LibraryPostGroupContent[]
    for (let index = 0; index < groups.length; index += 1) {
      const group = groups[index]
      const available = facilityOptions(locations, group.context_kind)
      const names = splitFacilityNames(group.area)
      if (available.length === 0) {
        choices.push({ names, available, unmatched: [] })
        if (names.length) {
          warnings.push({
            section_code: section,
            group_index: index,
            unmatched: [],
            available,
            message: `本班暂无可选的${CONTEXT_KIND_LABELS[group.context_kind] ?? '场地'}，已保留原文，请在本班重新选取。`,
          })
        }
        continue
      }
      const matched = names.filter((name) => available.includes(name))
      const unmatched = names.filter((name) => !available.includes(name))
      group.area = matched.join('、')
      choices.push({ names: matched, available, unmatched })
      if (unmatched.length) {
        warnings.push({
          section_code: section,
          group_index: index,
          unmatched,
          available,
          message: `“${unmatched.join('、')}”不在本班可选场地中；已留空，请在本班重新选取。`,
        })
      }
    }
    return { content: clone, choices, warnings }
  }
  const afternoon = clone as LibraryAfternoonContent
  const available = facilityOptions(locations, 'outdoor')
  const names = splitFacilityNames(afternoon.area)
  if (available.length === 0) {
    choices.push({ names, available, unmatched: [] })
    if (names.length) {
      warnings.push({
        section_code: section,
        group_index: 0,
        unmatched: [],
        available,
        message: '本班暂无可选的户外场地，已保留原文，请在本班重新选取。',
      })
    }
    return { content: clone, choices, warnings }
  }
  const matched = names.filter((name) => available.includes(name))
  const unmatched = names.filter((name) => !available.includes(name))
  afternoon.area = matched.join('、')
  choices.push({ names: matched, available, unmatched })
  if (unmatched.length) {
    warnings.push({
      section_code: section,
      group_index: 0,
      unmatched,
      available,
      message: `“${unmatched.join('、')}”不在本班可选户外场地中；已留空，请在本班重新选取。`,
    })
  }
  return { content: clone, choices, warnings }
}

/** Rebuild the area text from the teacher's target-class selections. */
export function finalizeLibraryFacilityChoices(
  section: LibrarySectionCode,
  content: LibrarySectionContent,
  choices: LibraryFacilityChoice[],
): LibrarySectionContent {
  const clone = JSON.parse(JSON.stringify(content)) as LibrarySectionContent
  if (section === 'post_group_games') {
    const groups = clone as LibraryPostGroupContent[]
    groups.forEach((group, index) => {
      const choice = choices[index]
      if (choice) group.area = choice.names.join('、')
    })
    return clone
  }
  if (section === 'afternoon_outdoor') {
    const afternoon = clone as LibraryAfternoonContent
    if (choices[0]) afternoon.area = choices[0].names.join('、')
  }
  return clone
}

/** Human-readable compare text for the detail view (never a raw JSON dump). */
export function librarySectionPlainText(
  section: LibrarySectionCode,
  content: LibrarySectionContent,
): string {
  const lines: string[] = []
  const add = (label: string, value: string) => {
    if (value.trim() !== '') lines.push(`${label}：${value}`)
  }
  if (section === 'morning_games') {
    ;(content as LibraryMorningGroupContent[]).forEach((group, index) => {
      lines.push(
        `第${index + 1}组（${group.group_kind === 'free_choice' ? '自主游戏组' : '集体游戏组'}）`,
      )
      if (group.games.length) lines.push(`游戏：${group.games.map((game) => game.name).join('、')}`)
      add('重点指导', group.focus_guidance)
      add('共用目标', group.shared_objectives)
      add('指导要点', group.guidance_points)
    })
  } else if (section === 'morning_talk') {
    const talk = content as LibraryMorningTalkContent
    add('话题', talk.topic)
    add('问题设计', talk.questions)
  } else if (section === 'group_activity') {
    const activity = content as LibraryGroupActivityContent
    add('主题', activity.theme)
    add('目标', activity.objectives)
    add('准备', activity.preparation)
    add('重点', activity.key_points)
    add('难点', activity.difficult_points)
    add('过程', activity.process)
  } else if (section === 'post_group_games') {
    ;(content as LibraryPostGroupContent[]).forEach((group, index) => {
      lines.push(
        `第${index + 1}组（${CONTEXT_KIND_LABELS[group.context_kind] ?? group.context_kind}）`,
      )
      add('场地', group.area)
      if (group.games.length) lines.push(`游戏：${group.games.map((game) => game.name).join('、')}`)
      add('重点指导', group.focus_guidance)
      add('目标', group.objectives)
      add('指导', group.guidance)
      add('支持策略', group.support_strategy)
    })
  } else {
    const afternoon = content as LibraryAfternoonContent
    add('场地', afternoon.area)
    if (afternoon.games.length) lines.push(`游戏：${afternoon.games.map((game) => game.name).join('、')}`)
    add('重点观察', afternoon.observation_focus)
    add('目标', afternoon.objectives)
    add('指导', afternoon.guidance)
    add('支持策略', afternoon.support_strategy)
  }
  return lines.join('\n') || '（空）'
}

/**
 * Build the save overlay for the sections actually brought in this edit.
 * Empty final sections are omitted so a source never survives after the
 * teacher cleared the section.
 */
export function activitySourcesForSave(
  form: PlanContentForm,
  sources: ActivitySourceMap,
): Record<string, ActivitySource> {
  const adopted = buildAdoptedContent(form)
  const result: Record<string, ActivitySource> = {}
  for (const section of LIBRARY_SECTIONS) {
    const source = sources[section.code]
    if (!source) continue
    const content = projectLibrarySectionContent(section.code, adopted)
    if (!librarySectionHasContent(section.code, content)) continue
    result[section.code] = {
      activity_id: source.activity_id,
      version_no: source.version_no,
    }
  }
  return result
}

/**
 * Client-side guard for the documented publish limits that would otherwise
 * only surface as a proxy 422.  Game rows must have a name; a teacher who
 * wants to delete one must use the delete control (or leave the row empty and
 * remove it) instead of publishing a nameless game.
 */
export function libraryShareContentError(
  section: LibrarySectionCode,
  content: LibrarySectionContent,
): string | null {
  if (section === 'morning_games' || section === 'post_group_games') {
    const groups = content as Array<{ games?: LibraryGameContent[] }>
    if (groups.length > 4) return '每个游戏栏目最多分享 4 组'
    for (const group of groups) {
      const games = group.games ?? []
      if (games.length > 20) return '每组最多分享 20 个游戏'
      if (games.some((game) => game.name.trim() === '')) {
        return '游戏名称不能为空：请填写，或删除该游戏行后再发布'
      }
    }
    return null
  }
  if (section === 'afternoon_outdoor') {
    const afternoon = content as LibraryAfternoonContent
    if (afternoon.games.length > 20) return '每组最多分享 20 个游戏'
    if (afternoon.games.some((game) => game.name.trim() === '')) {
      return '游戏名称不能为空：请填写，或删除该游戏行后再发布'
    }
  }
  return null
}

export function libraryErrorMessage(err: unknown, fallback: string): string {
  const candidate = err as { status?: number; message?: string }
  if (candidate && typeof candidate.status === 'number') {
    if (candidate.status === 0) return '网络请求异常，请稍后重试'
    return candidate.message || fallback
  }
  return candidate?.message || fallback
}

function listQuery(input: LibrarySearchInput): string {
  const params = new URLSearchParams()
  if (input.q && input.q.trim()) params.set('q', input.q.trim())
  if (input.age_band) params.set('age_band', input.age_band)
  if (input.section_code) params.set('section_code', input.section_code)
  params.set('offset', String(input.offset ?? 0))
  params.set('limit', String(input.limit ?? 20))
  return params.toString()
}

export function createLibraryApi(): LibraryApi {
  return {
    list: (input = {}) =>
      apiGet<LibraryListResult>(`${LIBRARY_BASE}?${listQuery(input)}`),
    detail: (id, versionNo) =>
      apiGet<LibraryActivityDetail>(
        `${LIBRARY_BASE}/${pathSegment(id)}${versionNo ? `?version_no=${versionNo}` : ''}`,
      ),
    create: (input) =>
      apiPost<LibraryActivityDetail>(LIBRARY_BASE, input),
    update: (id, input) =>
      apiPut<LibraryActivityDetail>(`${LIBRARY_BASE}/${pathSegment(id)}`, input),
    autoShare: (input) =>
      apiPost<LibraryActivityDetail>(`${LIBRARY_BASE}/auto-share`, input),
    withdraw: (id) =>
      apiPost<unknown>(`${LIBRARY_BASE}/${pathSegment(id)}/withdraw`, {}),
  }
}
