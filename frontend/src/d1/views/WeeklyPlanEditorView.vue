<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ElMessageBox } from 'element-plus'
import type { BlockingDraft, LeaveEditor, SaveOutcome } from '../leave'
import type { HostApi } from '../bridge'
import {
  createWeeklyApi,
  fetchWeeklySourceDate,
  formatFrozenWeeklyTarget,
  formatWeeklyFact,
  weeklyFrozenSourceDates,
  weeklyAdjacentAnchor,
  weeklyWeekDates,
  newWeeklyRequestId,
  projectWeeklyError,
  weeklyErrorFieldLabel,
  type ConfirmationSnapshotV1,
  type ISODate,
  type WeeklyApi,
  type WeeklyConfirmationPreview,
  type WeeklyConfirmationSummary,
  type WeeklyConfirmationHistory,
  type WeeklyDetail,
  type WeeklyDraftContent,
  type WeeklyDay,
  type WeeklyFocusArea,
  type WeeklyFocusChoice,
  type WeeklyGameChoice,
  type WeeklyDailyGame,
  type WeeklyManualGame,
  type WeeklyRefreshPreview,
  type WeeklySlot,
  type WeeklySourceCandidate,
  type WeeklyColumnKey,
  type WeeklyActivityDomain,
  weeklyTitleDomain,
  weeklyTitleWithDomain,
} from '../weekly'
import { WEEKLY_AI_COLUMNS, missingWeeklyAiContent, weeklyThemeNeedsInput, type WeeklyAiColumn } from '../weekly-ai'
import {
  WEEKLY_COLUMN_KEYS,
  WEEKLY_COLUMN_LABELS,
  WEEKLY_GAME_SLOTS,
  WEEKLY_SECTIONS,
  WEEKLY_SLOT_LABELS,
  weeklyColumnsSignature,
  weeklyDailySourceLabel,
  weeklyDailySourceDetail,
  weeklyDisplay,
  weeklyFocusRows,
  weeklyFocusSignature,
  weeklyFocusSourceLabel,
  weeklyGameRows,
  weeklyGameSignature,
  weeklyGameSourceLabel,
  weeklyMaterialsSignature,
  weeklyOverviewSignature,
  weeklyOverviewValues,
  weeklySectionInfo,
  weeklySectionSignature,
  weeklySummary,
  type WeeklyDailyValues,
  type WeeklySectionKey,
} from '../weekly-layout-sections'
import { WeeklyEditorController, weeklySaveNotice } from '../weekly-editor'
import WeeklyExportDialog from './WeeklyExportDialog.vue'
import WeeklyCurrentExportDialog from './WeeklyCurrentExportDialog.vue'
import WeeklyAiPanel from './WeeklyAiPanel.vue'
import WeeklyCollaborationPanel from './WeeklyCollaborationPanel.vue'
import WeeklyHistoryPanel from './WeeklyHistoryPanel.vue'
import DirectionalRevisionDialog from '../components/DirectionalRevisionDialog.vue'
import {
  buildDirectionalRevisionBody,
  createDirectionalRevision,
  directionalReasonLabel,
  directionalTaskIsLive,
  getDirectionalRevision,
  newDirectionalRequestId,
  wholeDirectionalSelection,
  type DirectionalAdoptPayload,
  type DirectionalApplyResult,
  type DirectionalOpenRequest,
  type DirectionalScope,
  type DirectionalTask,
} from '../directional-revision'

const props = withDefaults(defineProps<{
  planId: string
  disabled?: boolean
  profileEpoch?: number
  host?: HostApi | null
  sessionEpoch?: number
  /** Stable App-owned left navigation rail; absent keeps the local column. */
  navigationTarget?: string
}>(), { disabled: false, profileEpoch: 0, sessionEpoch: 0, host: null })
const emit = defineEmits<{
  (e: 'register-editor', bridge: LeaveEditor | null): void
  (e: 'busy', payload: { identity: string; busy: boolean }): void
  (e: 'back'): void
  /** Ask the shell to save/guard and open or preview the adjacent week. */
  (e: 'navigate-week', payload: { anchor: ISODate; termId: string }): void
}>()

const api: WeeklyApi = createWeeklyApi()
let alive = true
let loadEpoch = 0
let editorEpoch = 0
let controller: WeeklyEditorController | null = null
let bridge: LeaveEditor | null = null
let unsubscribe: (() => void) | null = null
let compositionWaiters: Array<() => void> = []

const detail = ref<WeeklyDetail | null>(null)
const content = ref<WeeklyDraftContent | null>(null)
const loading = ref(false)
const loadError = ref('')
const notice = ref('')
let draftAutoSaveTimer: ReturnType<typeof setTimeout> | null = null
let draftAutoSavePending = false
const weeklyUndoStack: WeeklyDraftContent[] = []
let weeklyUndoApplying = false
const DRAFT_AUTO_SAVE_MS = 2500
interface WeeklyFailureLocation {
  path: string
  label: string
  section: WeeklySectionKey | null
}
const failureLocation = ref<WeeklyFailureLocation | null>(null)
const dirty = ref(false)
const unknown = ref(false)
const busy = ref(false)
const exportBusy = ref(false)
const aiBusy = ref(false)
const themeGateBusy = ref(false)
let themeGatePromise: Promise<boolean> | null = null
const aiBlocking = ref<BlockingDraft | null>(null)
const aiStatus = ref<{ text: string; tone: 'info' | 'success' | 'warning' | 'error' } | null>(null)
const blocking = ref<BlockingDraft | null>(null)
const composing = ref(false)
const refreshPreviewData = ref<WeeklyRefreshPreview | null>(null)
const refreshPreviewMeta = ref<{ identity: string; revision: number; sequence: number } | null>(null)
const sharedOpen = ref(false)
const sharedBusy = ref(false)
const sharedBlocking = ref<BlockingDraft | null>(null)
const historyOpen = ref(false)
const reissueSource = ref<WeeklyConfirmationHistory | null>(null)
const reissuePending = ref(false)
let reissueGeneration = 0
const confirmOpen = ref(false)
const confirmPreview = ref<WeeklyConfirmationPreview | null>(null)
const confirmNote = ref('')
const exportOpen = ref(false)
const historyExportOpen = ref(false)
const exportConfirmation = ref<WeeklyConfirmationSummary | null>(null)
const selectedAiColumns = ref<WeeklyAiColumn[]>([...WEEKLY_AI_COLUMNS])
const aiPanel = ref<{
  startGames: (scope?: string) => Promise<void>
  startColumns: (fields?: WeeklyAiColumn[]) => Promise<void>
  startMaterials: () => Promise<void>
  generateMissing: (request: { games: string[]; focusArea: boolean; columns: WeeklyAiColumn[]; materials: boolean }, report?: (text: string) => void) => Promise<{ ok: boolean; message: string }>
  oneClickProgress: (mode: 'begin' | 'update' | 'success' | 'failure', text: string) => void
} | null>(null)
const allAiConfirmOpen = ref(false)
const allAiBusy = ref(false)
const allAiNotice = ref('')
const allAiNoticeTone = ref<'info' | 'success' | 'warning'>('info')
let allAiNoticeTimer: ReturnType<typeof setTimeout> | null = null
let aiStatusTimer: ReturnType<typeof setTimeout> | null = null
function clearAllAiNoticeTimer(): void {
  if (allAiNoticeTimer !== null) {
    clearTimeout(allAiNoticeTimer)
    allAiNoticeTimer = null
  }
}
function clearAiStatusTimer(): void {
  if (aiStatusTimer !== null) {
    clearTimeout(aiStatusTimer)
    aiStatusTimer = null
  }
}
function clearAllAiNotice(): void {
  clearAllAiNoticeTimer()
  allAiNotice.value = ''
  allAiNoticeTone.value = 'info'
}
function showAllAiNotice(
  text: string,
  tone: 'info' | 'success' | 'warning',
  hideAfterMs: number | null = null,
): void {
  clearAllAiNoticeTimer()
  allAiNotice.value = text
  allAiNoticeTone.value = tone
  if (hideAfterMs !== null) {
    allAiNoticeTimer = setTimeout(() => {
      allAiNoticeTimer = null
      allAiNotice.value = ''
      allAiNoticeTone.value = 'info'
    }, hideAfterMs)
  }
}
const materialNotice = ref('')
const currentDirectionalOpen = ref(false)
const currentDirectionalBusy = ref(false)
const currentDirectionalRequest = ref<DirectionalOpenRequest | null>(null)
const currentDirectionalNotice = ref('')
const morningTalkOpen = ref(false)
const morningTalkBusy = ref(false)
const morningTalkRequest = ref<DirectionalOpenRequest | null>(null)
const morningTalkDate = ref('')
const morningTalkVersion = ref(0)
const morningTalkTheme = ref('')
const MORNING_TALK_INSTRUCTION =
  '根据上面的集体活动生成一条适龄、可用于晨间谈话的简短话题或引导；只输出可填正文。'
const focusCard = ref<HTMLElement | null>(null)
const weeklyHost = computed<HostApi | null>(() => props.host)
const sourceCandidates = computed(() => detail.value?.source_candidates ?? [])
const weekDateRange = computed(() => {
  const anchor = detail.value?.plan.week_anchor_date
  const dates = anchor ? weeklyWeekDates(anchor) : []
  if (dates.length !== 7) return { start: anchor ?? '', end: anchor ?? '' }
  return { start: dates[0], end: dates[6] }
})
const weekTermBounds = computed(() => {
  const plan = detail.value?.plan
  if (plan?.term_start && plan.term_end) {
    return { start: plan.term_start, end: plan.term_end }
  }
  const basis = detail.value?.draft.content.calendar_basis
  return basis ? { start: basis.term_start, end: basis.term_end } : null
})
function adjacentWeekAnchor(delta: -7 | 7): ISODate | null {
  const plan = detail.value?.plan
  const bounds = weekTermBounds.value
  if (!plan || !bounds) return null
  return weeklyAdjacentAnchor(plan.week_anchor_date, bounds.start, bounds.end, delta)
}
const previousWeekAnchor = computed(() => adjacentWeekAnchor(-7))
const nextWeekAnchor = computed(() => adjacentWeekAnchor(7))
function navigateAdjacentWeek(delta: -7 | 7): void {
  if (props.disabled || loading.value || !detail.value) return
  const anchor = adjacentWeekAnchor(delta)
  if (!anchor) return
  emit('navigate-week', { anchor, termId: detail.value.plan.term_id })
}
const factsPending = ref(false)
const factsStale = ref(false)
const currentSourceDates = computed(() => {
  const map = content.value ? weeklyFrozenSourceDates(content.value) : {}
  for (const candidate of sourceCandidates.value) {
    if (!map[candidate.daily_plan_id]) map[candidate.daily_plan_id] = candidate.date
  }
  return map
})
const confirmSourceDates = ref<Record<string, string>>({})
const confirmDateLoading = ref(false)
const confirmDateNotice = ref('')
let confirmDateGeneration = 0

// -- left directory + independent section-edit copy ---------------------------
interface WeeklyManualDraft {
  name: string
  shared_objectives: string
  guidance_points: string
  focus_guidance: string
}
interface WeeklyGameDraft {
  slot: WeeklySlot
  mode: 'keep' | 'clear' | 'manual' | 'choice'
  manual: WeeklyManualDraft
  choice: WeeklyGameChoice | null
  manualItemId: string | null
  clientKey: string | null
}
interface WeeklyFocusDraft {
  mode: 'keep' | 'clear' | 'choice'
  choice: WeeklyFocusChoice | null
}
interface WeeklySectionModal {
  key: WeeklySectionKey
  planId: string
  identity: string
  generation: number
  sessionEpoch: number
  profileEpoch: number
  baseline: string
  revision: number
  focusTarget: HTMLElement | null
  overview: { theme: string; days: WeeklyDailyValues[] }
  game: WeeklyGameDraft
  focusArea: WeeklyFocusDraft
  columns: WeeklyDraftContent['weekly_columns']
  materials: string | null
}

const activeSection = ref<WeeklySectionKey>('overview')
const sectionDialogOpen = ref(false)
const sectionModal = ref<WeeklySectionModal | null>(null)
const sectionConflict = ref(false)
/** Exact draft-section signature the teacher acknowledged at the last warning. */
const sectionConflictSignature = ref<string | null>(null)
const modalComposing = ref(false)
const sectionApplying = ref(false)
const controllerBusy = ref(false)
let sectionModalSeq = 0
let modalCompositionWaiters: Array<() => void> = []

function releaseModalComposition(): void {
  modalComposing.value = false
  const waiters = modalCompositionWaiters.splice(0)
  for (const resolve of waiters) resolve()
}
function onSectionCompositionStart(): void { modalComposing.value = true }
function onSectionCompositionEnd(): void {
  modalComposing.value = false
  void nextTick().then(() => {
    const waiters = modalCompositionWaiters.splice(0)
    for (const resolve of waiters) resolve()
  })
}
async function settleModalComposition(): Promise<void> {
  if (modalComposing.value) {
    await new Promise<void>((resolve) => { modalCompositionWaiters.push(resolve) })
  }
  await nextTick()
}
watch(modalComposing, () => syncState())

const activeSectionInfo = computed(() => weeklySectionInfo(activeSection.value))
const activeSectionEditable = computed(() => activeSectionInfo.value.editable)

function weeklySectionBadge(key: WeeklySectionKey): string {
  const draft = content.value
  if (!draft) return ''
  if (key === 'overview') return `已存 v${detail.value?.plan.current_draft_version ?? '—'}`
  if (key === 'collective_1' || key === 'collective_2' || key === 'free_choice_1') {
    const game = draft.outdoor_game_slots[key]
    return game ? gameSourceLabel(game) : '未选择'
  }
  if (key === 'focus') {
    return draft.focus_area ? focusSourceLabel(draft.focus_area) : '未选择'
  }
  if (key === 'columns') {
    const filled = WEEKLY_COLUMN_KEYS.filter((field) => (draft.weekly_columns[field] ?? '').trim()).length
    return `已填 ${filled}/4`
  }
  if (key === 'materials') return draft.materials === null ? '未采用' : '已采用'
  if (key === 'sources') {
    const missing = detail.value?.facts.missing.length ?? 0
    const stale = detail.value?.facts.stale_sources.length ?? 0
    return missing || stale ? `缺 ${missing} · 变 ${stale}` : '无变化'
  }
  // The single auxiliary "任务" section carries the current plan's AI tasks
  // and its confirmed-version history; the badge reflects both.
  if (aiBusy.value) return 'AI 进行中'
  const confirmed = detail.value?.plan.current_confirmed_version ?? null
  return confirmed ? `已确认 v${confirmed}` : '尚未确认'
}

const weeklySectionNav = computed(() => WEEKLY_SECTIONS
  .filter((section) => section.navigation !== false)
  .map((section) => ({
    ...section,
    badge: weeklySectionBadge(section.key),
  })))
const activeGameSlot = computed<WeeklySlot | null>(() => {
  if (activeSection.value === 'collective_1') return 'collective_1'
  if (activeSection.value === 'collective_2') return 'collective_2'
  if (activeSection.value === 'free_choice_1') return 'free_choice_1'
  return null
})
const activeGame = computed<WeeklyGameChoice | null>(() => (
  activeGameSlot.value ? content.value?.outdoor_game_slots[activeGameSlot.value] ?? null : null
))

/** Source dates are frozen in the saved weekly content, never re-guessed from a name. */
function sourcePlanDate(dailyPlanId: string, fallback?: string | null): string {
  return currentSourceDates.value[dailyPlanId] ?? fallback ?? ''
}

function gameSourceLabel(game: WeeklyGameChoice, fallback?: string | null): string {
  return weeklyGameSourceLabel(
    game,
    game.source_kind === 'daily_plan'
      ? sourcePlanDate(game.daily_plan_id, fallback)
      : null,
  )
}

function gameSourceDetail(game: WeeklyGameChoice, fallback?: string | null): string {
  if (game.source_kind !== 'daily_plan') return gameSourceLabel(game, fallback)
  return weeklyDailySourceDetail(
    sourcePlanDate(game.daily_plan_id, fallback),
    game.content_version,
  )
}

function focusSourceLabel(focus: WeeklyFocusChoice): string {
  return weeklyFocusSourceLabel(
    focus,
    focus.source_kind === 'daily_plan'
      ? sourcePlanDate(focus.daily_plan_id)
      : null,
  )
}

function focusSourceDetail(focus: WeeklyFocusChoice): string {
  if (focus.source_kind !== 'daily_plan') return focusSourceLabel(focus)
  return weeklyDailySourceDetail(
    sourcePlanDate(focus.daily_plan_id),
    focus.content_version,
  )
}

function dailySourceLabel(day: WeeklyDay): string {
  if (!day.source) return ''
  const date = sourcePlanDate(day.source.daily_plan_id, day.date)
  return weeklyDailySourceLabel(date)
}

function dailySourceDetail(day: WeeklyDay): string {
  if (!day.source) return ''
  const date = sourcePlanDate(day.source.daily_plan_id, day.date)
  return weeklyDailySourceDetail(date, day.source.content_version)
}

function gameHasDailySource(slot: WeeklySlot): boolean {
  return content.value?.outdoor_game_slots[slot]?.source_kind === 'daily_plan'
}

function focusHasDailySource(): boolean {
  return content.value?.focus_area?.source_kind === 'daily_plan'
}

function openSources(): void {
  if (props.disabled) return
  activeSection.value = 'sources'
}

function columnSummary(key: WeeklyColumnKey): string {
  return weeklySummary(content.value?.weekly_columns[key] ?? '')
}

function materialsSummary(): string {
  const materials = content.value?.materials
  if (materials === null || materials === undefined) return '尚未采用材料候选'
  if (materials.trim() === '') return '已明确采用空材料'
  return weeklySummary(materials)
}

function frameworkGameSummary(slot: WeeklySlot): string {
  const game = content.value?.outdoor_game_slots[slot] ?? null
  if (!game) return '未选择'
  return `${weeklyDisplay(game.name)} · ${gameSourceLabel(game)}`
}

function frameworkFocusSummary(): string {
  const focus = content.value?.focus_area ?? null
  if (!focus) return '未选择重点区域'
  return `${focus.area || '未填区域'} · ${weeklyDisplay(focus.name)} · ${focusSourceLabel(focus)}`
}
const sectionModalTitle = computed(() => (
  sectionModal.value ? `编辑本栏 · ${weeklySectionInfo(sectionModal.value.key).label}` : '编辑本栏'
))

function manualChoiceFromDraft(draft: WeeklyGameDraft): WeeklyManualGame {
  return {
    source_kind: 'manual',
    manual_item_id: draft.manualItemId,
    client_key: draft.manualItemId ? undefined : (draft.clientKey ?? undefined),
    daily_plan_id: null,
    content_id: null,
    content_version: null,
    content_hash: null,
    section: null,
    group_id: null,
    game_id: null,
    name: draft.manual.name,
    shared_objectives: draft.manual.shared_objectives,
    guidance_points: draft.manual.guidance_points,
    focus_guidance: draft.manual.focus_guidance,
  }
}

/** One stable client key per modal copy; never regenerated on every render. */
function ensureManualClientKey(): void {
  const modal = sectionModal.value
  if (!modal) return
  if (modal.game.manualItemId || modal.game.clientKey) return
  modal.game.clientKey = `manual-${modal.game.slot}-${Date.now().toString(36)}`
}

function gameForModal(modal: WeeklySectionModal): WeeklyGameChoice | null {
  if (modal.game.mode === 'clear') return null
  if (modal.game.mode === 'manual') return manualChoiceFromDraft(modal.game)
  if (modal.game.mode === 'choice') return modal.game.choice
  return content.value?.outdoor_game_slots[modal.game.slot] ?? null
}

function focusForModal(modal: WeeklySectionModal): WeeklyFocusChoice | null {
  if (modal.focusArea.mode === 'clear') return null
  if (modal.focusArea.mode === 'choice') return modal.focusArea.choice
  return content.value?.focus_area ?? null
}

const sectionModalDirty = computed(() => {
  const modal = sectionModal.value
  const current = content.value
  if (!modal || !current) return false
  if (modal.key === 'overview') {
    return weeklyOverviewSignature(modal.overview) !== weeklyOverviewSignature(weeklyOverviewValues(current))
  }
  if (modal.key === 'collective_1' || modal.key === 'collective_2' || modal.key === 'free_choice_1') {
    return weeklyGameSignature(modal.game.slot, gameForModal(modal))
      !== weeklyGameSignature(modal.game.slot, current.outdoor_game_slots[modal.game.slot] ?? null)
  }
  if (modal.key === 'focus') {
    return weeklyFocusSignature(focusForModal(modal)) !== weeklyFocusSignature(current.focus_area ?? null)
  }
  if (modal.key === 'columns') {
    return weeklyColumnsSignature(modal.columns) !== weeklyColumnsSignature(current.weekly_columns)
  }
  if (modal.key === 'materials') {
    return weeklyMaterialsSignature(modal.materials) !== weeklyMaterialsSignature(current.materials ?? null)
  }
  return false
})

watch(sectionModalDirty, () => syncState())
watch(sectionDialogOpen, (open) => {
  if (!open) closeSectionModal()
}, { flush: 'sync' })

function selectSection(key: WeeklySectionKey): void {
  if (sectionDialogOpen.value) return
  // Material editing lives with the focus area; a programmatic or stale
  // materials selection opens that same contextual frame.
  activeSection.value = key === 'materials' ? 'focus' : key
}

function openSectionModal(key: WeeklySectionKey, event?: MouseEvent): void {
  if (props.disabled || !controller || !content.value || sectionDialogOpen.value) return
  const info = weeklySectionInfo(key)
  if (!info.editable) return
  const source = content.value
  const gameSlot = (WEEKLY_GAME_SLOTS.find((slot) => slot === key) ?? 'collective_1') as WeeklySlot
  const currentGame = gameSlot === key ? source.outdoor_game_slots[gameSlot] : null
  const modal: WeeklySectionModal = {
    key,
    planId: props.planId,
    identity: controller.identity(),
    generation: sectionModalSeq + 1,
    sessionEpoch: props.sessionEpoch,
    profileEpoch: props.profileEpoch,
    baseline: weeklySectionSignature(key, source),
    revision: detail.value?.draft.version ?? 0,
    focusTarget: (event?.currentTarget as HTMLElement | null) ?? null,
    overview: {
      theme: source.theme,
      days: weeklyOverviewValues(source).days.map((day) => ({ ...day })),
    },
    game: {
      slot: gameSlot,
      mode: currentGame?.source_kind === 'manual' ? 'manual' : 'keep',
      manual: {
        name: currentGame?.name ?? '',
        shared_objectives: currentGame?.shared_objectives ?? '',
        guidance_points: currentGame?.guidance_points ?? '',
        focus_guidance: currentGame?.focus_guidance ?? '',
      },
      choice: null,
      manualItemId: currentGame?.source_kind === 'manual' ? currentGame.manual_item_id : null,
      clientKey: currentGame?.source_kind === 'manual' ? currentGame.client_key ?? null : null,
    },
    focusArea: { mode: 'keep', choice: null },
    columns: { ...source.weekly_columns },
    materials: source.materials,
  }
  releaseModalComposition()
  sectionModalSeq += 1
  sectionConflict.value = false
  sectionConflictSignature.value = null
  sectionModal.value = modal
  if (modal.game.mode === 'manual') ensureManualClientKey()
  sectionDialogOpen.value = true
}

function closeSectionModal(): void {
  const modal = sectionModal.value
  sectionModal.value = null
  sectionConflict.value = false
  sectionConflictSignature.value = null
  releaseModalComposition()
  sectionModalSeq += 1
  const target = modal?.focusTarget
  if (target && typeof target.focus === 'function') {
    void nextTick(() => {
      try { target.focus() } catch { /* detached node */ }
    })
  }
}

function cancelSectionModal(): void {
  sectionDialogOpen.value = false
}

function setSectionGameMode(mode: 'keep' | 'clear' | 'manual' | 'choice'): void {
  const modal = sectionModal.value
  if (!modal) return
  modal.game.mode = mode
  if (mode !== 'choice') modal.game.choice = null
  if (mode === 'manual') ensureManualClientKey()
}

function chooseSectionGame(candidate: WeeklySourceCandidate): void {
  const modal = sectionModal.value
  if (!modal) return
  const game = candidateGame(candidate)
  if (!game) return
  modal.game.choice = game
  modal.game.mode = 'choice'
}

function chooseSectionFocus(candidate: WeeklySourceCandidate): void {
  const modal = sectionModal.value
  if (!modal) return
  const focus = candidateFocus(candidate)
  if (!focus) return
  modal.focusArea.choice = focus
  modal.focusArea.mode = 'choice'
}

function useExistingManualGame(): void {
  const modal = sectionModal.value
  if (!modal) return
  modal.game.mode = 'manual'
  modal.game.choice = null
  ensureManualClientKey()
}

function setSectionMaterials(value: string): void {
  const modal = sectionModal.value
  if (!modal) return
  modal.materials = value
}

function setDailyFollow(index: number, field: 'morning' | 'group'): void {
  const modal = sectionModal.value
  if (!modal) return
  const day = modal.overview.days[index]
  if (!day) return
  if (field === 'morning') {
    day.follow_morning = true
    day.morning = day.effective_morning
  } else {
    day.follow_group = true
    day.group = day.effective_group
  }
}

function setDailyValue(index: number, field: 'morning' | 'group', value: string): void {
  const modal = sectionModal.value
  if (!modal) return
  const day = modal.overview.days[index]
  if (!day) return
  if (field === 'morning') {
    day.follow_morning = false
    day.morning = value
  } else {
    day.follow_group = false
    day.group = value
  }
}

async function applySectionModal(): Promise<void> {
  if (sectionApplying.value) return
  const initial = sectionModal.value
  if (!initial || props.disabled) return
  if (modalComposing.value) {
    sectionApplying.value = true
    const generation = initial.generation
    try {
      await settleModalComposition()
    } finally {
      sectionApplying.value = false
    }
    const current = sectionModal.value
    if (!current || current.generation !== generation || !sectionDialogOpen.value) return
  }
  // Runs synchronously when no composition was pending; after an awaited
  // composition it re-checks everything immediately before the merge.
  commitSectionModal()
}

function commitSectionModal(): void {
  const modal = sectionModal.value
  if (!modal || !controller || !content.value) return
  if (props.disabled) {
    notice.value = '当前页面暂不可编辑：弹窗内容未填回，请取消后重新打开本栏'
    return
  }
  if (modal.generation !== sectionModalSeq) return
  if (props.sessionEpoch !== modal.sessionEpoch || props.profileEpoch !== modal.profileEpoch) {
    notice.value = '页面会话已变化：弹窗内容未填回，请取消后重新打开本栏'
    return
  }
  if (controller.isBusy() || exportBusy.value) {
    notice.value = '当前还有保存、刷新或导出正在进行：请等待完成后再填回，弹窗内容已保留'
    return
  }
  if (modal.planId !== props.planId || modal.identity !== controller.identity()) {
    notice.value = '页面或编辑状态已变化：弹窗内容未填回，请取消后重新打开本栏'
    return
  }
  const loadedVersion = detail.value?.draft.version ?? 0
  if (loadedVersion !== modal.revision) {
    notice.value = '周计划版本已变化：弹窗内容未填回，请取消后重新打开本栏'
    return
  }
  const currentSignature = weeklySectionSignature(modal.key, content.value)
  if (sectionConflict.value) {
    if (sectionConflictSignature.value !== currentSignature) {
      sectionConflictSignature.value = currentSignature
      notice.value = '本栏内容又发生变化：请核对最新内容后再次点“仍然填回”'
      return
    }
  } else if (currentSignature !== modal.baseline) {
    sectionConflict.value = true
    sectionConflictSignature.value = currentSignature
    notice.value = '本栏内容在弹窗打开后已变化：请核对后再次点“仍然填回”'
    return
  }
  if (!sectionModalDirty.value) {
    sectionDialogOpen.value = false
    return
  }
  if (modal.key === 'materials' && !materialEditable.value) {
    notice.value = '材料正文尚不可编辑：请先生成并采用材料候选后再填回'
    return
  }
  if (modal.key === 'overview') {
    edit((draft) => {
      draft.theme = modal.overview.theme
      const byDate = new Map(modal.overview.days.map((day) => [day.date, day]))
      for (const day of draft.deterministic) {
        const next = byDate.get(day.date)
        if (!next) continue
        day.override.morning_talk_topic = next.follow_morning ? null : next.morning
        day.override.group_activity_theme = next.follow_group ? null : next.group
      }
    })
  } else if (modal.key === 'collective_1' || modal.key === 'collective_2' || modal.key === 'free_choice_1') {
    edit((draft) => {
      if (modal.game.mode === 'clear') draft.outdoor_game_slots[modal.game.slot] = emptyManualGame(modal.game.slot)
      else if (modal.game.mode === 'manual') draft.outdoor_game_slots[modal.game.slot] = manualChoiceFromDraft(modal.game)
      else if (modal.game.mode === 'choice' && modal.game.choice) draft.outdoor_game_slots[modal.game.slot] = modal.game.choice
    })
  } else if (modal.key === 'focus') {
    edit((draft) => {
      if (modal.focusArea.mode === 'clear') draft.focus_area = null
      else if (modal.focusArea.mode === 'choice' && modal.focusArea.choice) draft.focus_area = modal.focusArea.choice
    })
  } else if (modal.key === 'columns') {
    edit((draft) => {
      for (const key of WEEKLY_COLUMN_KEYS) draft.weekly_columns[key] = modal.columns[key]
    })
  } else if (modal.key === 'materials') {
    edit((draft) => { draft.materials = modal.materials })
    materialNotice.value = ''
  }
  sectionDialogOpen.value = false
  syncState()
  notice.value = '已填回草稿；保存仍由您点“保存”。'
}

const facts = computed(() => detail.value?.facts ?? { missing: [], stale_sources: [], warnings: [] })
const materialEditable = computed(() => Boolean(content.value?.materials_provenance))
const focusSelected = computed(() => Boolean(content.value?.focus_area))

function dailyCellValue(row: WeeklyDay, field: 'morning_talk_topic' | 'group_activity_theme'): string {
  const override = row.override[field]
  return override === null ? row.effective[field] : override
}
function dailyCellOverridden(row: WeeklyDay, field: 'morning_talk_topic' | 'group_activity_theme'): boolean {
  return row.override[field] !== null
}
function dailyCellStateLabel(row: WeeklyDay, field: 'morning_talk_topic' | 'group_activity_theme'): string {
  if (!dailyCellOverridden(row, field)) return '跟随日计划'
  return row.override[field] === '' ? '已明确清空' : '已明确覆盖'
}
function updateThemeValue(value: string): void {
  updateTheme(value)
}
/**
 * A typed title is the teacher's own text, never the automatic prefix.
 *
 * The input shows `projectedGroupTitle(...)`; when the teacher edits it the
 * same automatic domain prefix is stripped before the value becomes an explicit
 * override, so the stored text stays the title the teacher wrote while the cell
 * keeps showing the projected domain.
 */
function stripProjectedDomain(day: WeeklyDay, value: string): string {
  const state = activityDomainState.value[day.date]
  const domain = state?.domain
  if (!domain) return value
  const prefix = `${domain}：`
  return value.startsWith(prefix) ? value.slice(prefix.length) : value
}
function updateDayValue(index: number, field: 'morning_talk_topic' | 'group_activity_theme', value: string): void {
  if (field === 'group_activity_theme') {
    const day = content.value?.deterministic[index]
    updateOverride(index, field, day ? stripProjectedDomain(day, value) : value)
    return
  }
  updateOverride(index, field, value)
}
function followDayValue(index: number, field: 'morning_talk_topic' | 'group_activity_theme'): void {
  followDay(index, field)
}

function overviewMissingLabel(count: number | undefined): string {
  if (!count || count < 1) return ''
  return count === 1 ? '有一项未填写' : '多项未填写'
}
function overviewStaleLabel(count: number | undefined): string {
  return count && count > 0 ? '来源有变化' : ''
}

function releaseComposition(): void {
  composing.value = false
  const waiters = compositionWaiters.splice(0)
  for (const resolve of waiters) resolve()
}
async function settleComposition(): Promise<void> {
  if (composing.value) await new Promise<void>((resolve) => { compositionWaiters.push(resolve) })
  await nextTick()
}
function onCompositionStart(): void { composing.value = true }
function onCompositionEnd(): void {
  composing.value = false
  void nextTick().then(() => {
    const waiters = compositionWaiters.splice(0)
    for (const resolve of waiters) resolve()
  })
}

const sectionApplyBlocked = computed(() => (
  props.disabled || sectionApplying.value || controllerBusy.value || exportBusy.value
))

function syncState(): void {
  if (!alive || !controller) return
  content.value = controller.getContent()
  detail.value = controller.getDetail()
  dirty.value = controller.isDirty()
  unknown.value = controller.hasUnknown()
  factsPending.value = controller.isFactsPending()
  factsStale.value = controller.factsAreStale()
  controllerBusy.value = controller.isBusy()
  busy.value = controller.isBusy() || exportBusy.value || aiBusy.value || themeGateBusy.value || sharedBusy.value || currentDirectionalBusy.value || morningTalkBusy.value || allAiBusy.value
  blocking.value = controller.blockingDraft()
    ?? (themeGateBusy.value
      ? { kind: 'weekly', message: '正在填写并保存本周主题：请先完成或取消后再离开' }
      : null)
    ?? (allAiBusy.value
      ? { kind: 'weekly', message: '一键补齐正在生成或核对结果：请等待完成后再离开' }
      : null)
    ?? (currentDirectionalBusy.value
      ? { kind: 'weekly', message: '当前正文定向修改正在生成或结果待核对：请先处理后再离开' }
      : null)
    ?? (morningTalkBusy.value
      ? { kind: 'weekly', message: '晨间谈话生成正在处理或结果待核对：请先处理后再离开' }
      : null)
    ?? (sectionDialogOpen.value && modalComposing.value
      ? { kind: 'weekly', message: '栏目编辑弹窗正在输入（输入法组合中）：请完成输入后再离开' }
      : null)
    ?? (sectionModalDirty.value
      ? { kind: 'weekly', message: '栏目编辑弹窗尚有未填回的内容：请先填回草稿或取消后再离开' }
      : null)
    ?? aiBlocking.value
    ?? sharedBlocking.value
    ?? (exportBusy.value ? { kind: 'weekly', message: '周计划导出仍在进行，请等待结果后再离开' } : null)
  if (bridge) emit('busy', { identity: bridge.identity(), busy: busy.value })
  if (draftAutoSavePending && !draftAutoSaveBlocked()) {
    draftAutoSavePending = false
    scheduleDraftAutoSave()
  }
}
function makeBridge(): LeaveEditor {
  return {
    isDirty: () => controller?.isDirty() ?? false,
    identity: () => controller?.identity() ?? `${props.planId}:${editorEpoch}`,
    settle: () => settleComposition(),
    saveCurrent: (): Promise<SaveOutcome> => saveForLeave(),
    blockingDraft: () => blocking.value,
  }
}
function registerBridge(): void {
  bridge = makeBridge()
  emit('register-editor', bridge)
  syncState()
}

function viewContentFor(next: WeeklyDetail): WeeklyDraftContent | undefined {
  if (!next.daily_follow) return undefined
  return {
    ...next.draft.content,
    deterministic: next.daily_follow.deterministic,
  }
}

/** Deterministic, source-ordered distinct candidates (names deduped). */
function distinctSourceCandidates(
  candidates: WeeklySourceCandidate[],
  category: 'collective' | 'free_choice' | 'focus',
): WeeklySourceCandidate[] {
  const sorted = [...candidates]
    .filter((item) => item.category === category)
    .sort((left, right) =>
      left.date.localeCompare(right.date)
      || left.group_id.localeCompare(right.group_id)
      || left.game_id.localeCompare(right.game_id))
  const seen = new Set<string>()
  const result: WeeklySourceCandidate[] = []
  for (const candidate of sorted) {
    const name = (candidate.name ?? '').trim().toLocaleLowerCase()
    if (!name || seen.has(name)) continue
    seen.add(name)
    result.push(candidate)
  }
  return result
}

/**
 * A whole-document clear is represented by business content itself: every
 * teaching-day override is an explicit empty string, theme/columns/materials
 * are blank and no game/focus is selected.  In that state auto-import must not
 * silently recreate selections on reopen.  This is server-persisted content,
 * not browser origin storage (desktop ports change every launch).
 */
function isFullyClearedWeeklyDraft(draft: WeeklyDraftContent): boolean {
  const teaching = draft.deterministic.filter((day) => day.day_state === 'teaching')
  return teaching.length > 0
    && draft.theme.trim() === ''
    && teaching.every((day) =>
      day.override.morning_talk_topic === ''
      && day.override.group_activity_theme === '')
    && WEEKLY_GAME_SLOTS.every((slot) => draft.outdoor_game_slots[slot] === null)
    && draft.focus_area === null
    && WEEKLY_COLUMN_KEYS.every((key) => draft.weekly_columns[key].trim() === '')
    && (draft.materials === null || draft.materials.trim() === '')
}

/**
 * Fill only empty, not-explicitly-cleared weekly selections from saved daily
 * plans.  This runs for any draft version (including a previously saved v2+)
 * so a draft whose fields were empty when daily sources appeared can still be
 * imported.  Manual/AI/selected text is never overwritten; two collective
 * games are filled in date order with duplicate names removed.
 */
function autoFillUniqueSources(next: WeeklyDetail, current: WeeklyEditorController): boolean {
  const candidates = next.source_candidates ?? []
  const draft = current.getContent()
  if (isFullyClearedWeeklyDraft(draft)) return false
  let changed = false
  const normalizedName = (value: string | null | undefined): string =>
    (value ?? '').trim().toLocaleLowerCase()
  const usedNames = new Set<string>()
  for (const slot of WEEKLY_GAME_SLOTS) {
    const game = draft.outdoor_game_slots[slot]
    const name = normalizedName(game?.name)
    if (name) usedNames.add(name)
  }
  const fillSlot = (slot: WeeklySlot, source: WeeklySourceCandidate | undefined): void => {
    if (!source || draft.outdoor_game_slots[slot]) return
    const game = candidateGame(source)
    if (!game || usedNames.has(normalizedName(game.name))) return
    draft.outdoor_game_slots[slot] = game
    usedNames.add(normalizedName(game.name))
    changed = true
  }
  const collectives = distinctSourceCandidates(candidates, 'collective')
  for (const slot of ['collective_1', 'collective_2'] as const) {
    if (draft.outdoor_game_slots[slot]) continue
    const source = collectives.find(
      (candidate) => !usedNames.has(normalizedName(candidate.name)),
    )
    fillSlot(slot, source)
  }
  const freeChoices = distinctSourceCandidates(candidates, 'free_choice')
  if (freeChoices.length === 1) fillSlot('free_choice_1', freeChoices[0])

  /**
   * Repair an older saved daily source that kept the name but not the shared
   * group text.  Only empty fields are filled, and only for the exact frozen
   * daily content/group/game identity; a real teacher edit (non-empty text)
   * and every manual/AI item keep their value and source.
   */
  const repairDetails = (
    item: WeeklyGameChoice | WeeklyFocusChoice | null | undefined,
    section: 'morning_games' | 'post_group_games',
    fields: readonly string[],
  ): boolean => {
    if (!item || item.source_kind !== 'daily_plan') return false
    const candidate = candidates.find((row) =>
      row.section === section
      && row.daily_plan_id === item.daily_plan_id
      && row.content_id === item.content_id
      && row.content_version === item.content_version
      && row.content_hash === item.content_hash
      && row.group_id === item.group_id
      && row.game_id === item.game_id)
    if (!candidate) return false
    let filled = false
    const target = item as unknown as Record<string, unknown>
    for (const field of fields) {
      const stored = target[field]
      const source = (candidate as unknown as Record<string, unknown>)[field]
      // Only a historical missing field is repaired.  An explicit empty
      // string is the teacher's clear and must stay empty; the API preserves
      // that distinction for old drafts (validated nulls become "" only after
      // a real save).
      if ((stored === null || stored === undefined)
        && typeof source === 'string' && source.trim() !== '') {
        target[field] = source
        filled = true
      }
    }
    return filled
  }
  for (const slot of WEEKLY_GAME_SLOTS) {
    if (repairDetails(
      draft.outdoor_game_slots[slot],
      'morning_games',
      ['name', 'shared_objectives', 'guidance_points', 'focus_guidance'],
    )) changed = true
  }
  if (repairDetails(
    draft.focus_area,
    'post_group_games',
    ['name', 'objectives', 'guidance', 'support_strategy'],
  )) changed = true

  if (!draft.focus_area) {
    const focuses = candidates
      .filter((item) => item.section === 'post_group_games'
        && item.category === 'focus'
        && item.context_kind !== null)
      .sort((left, right) => left.date.localeCompare(right.date)
        || left.group_id.localeCompare(right.group_id)
        || left.game_id.localeCompare(right.game_id))
    const signatures = new Set(focuses.map((item) =>
      `${item.context_kind ?? ''}\u0000${item.area ?? ''}\u0000${item.name.trim()}`))
    if (focuses.length > 0 && signatures.size === 1) {
      const focus = candidateFocus(focuses[0])
      if (focus) {
        draft.focus_area = focus
        changed = true
      }
    }
  }
  if (changed) current.replaceContent(draft)
  return changed
}

/**
 * Domain state per teaching day for titles that omit their domain.
 *
 * A day whose title already carries a domain never appears here.  A cached
 * judgement is applied to the draft at once; a pending day starts exactly one
 * model judgement for that stable source, so reopening or re-importing the
 * same day never pays twice.
 */
const activityDomainState = ref<Record<string, WeeklyActivityDomain>>({})
const activityDomainRequested = new Set<string>()
let activityDomainGeneration = 0

function syncActivityDomains(next: WeeklyDetail): void {
  const rows = next.activity_domains ?? []
  const state: Record<string, WeeklyActivityDomain> = {}
  for (const row of rows) state[row.date] = row
  activityDomainState.value = state
}

/**
 * Display title for one day. The judged domain is a projection of that day source,
 * never a permanent teacher override, so a later change of the daily title
 * follows its new content instead of pinning the old name.
 */
function projectedGroupTitle(day: WeeklyDay, cell: string): string {
  const state = activityDomainState.value[day.date]
  if (!state?.domain) return cell
  if (weeklyTitleDomain(cell)) return cell
  return weeklyTitleWithDomain(cell, state.domain)
}

/** Ask the model once per stable source for each unlabelled title. */
async function requestMissingDomains(planId: string): Promise<void> {
  const generation = activityDomainGeneration
  for (const row of Object.values(activityDomainState.value)) {
    if (row.status !== "pending" || row.domain !== null) continue
    // A teacher-cleared or hand-written title never triggers a paid judgement.
    const day = content.value?.deterministic.find((item) => item.date === row.date)
    if (!day || day.override.group_activity_theme !== null) continue
    const key = [row.daily_plan_id, row.content_id, row.content_version, row.content_hash, row.title].join("|")
    if (activityDomainRequested.has(key)) continue
    activityDomainRequested.add(key)
    try {
      await api.activityDomain(planId, { date: row.date, request_id: newWeeklyRequestId() })
    } catch {
      activityDomainRequested.delete(key)
      return
    }
    if (!alive || generation !== activityDomainGeneration || props.planId !== planId) return
  }
}

/** Re-read domain state after a judgement; the projection updates itself. */
async function settleRequestedDomains(planId: string): Promise<void> {
  const generation = activityDomainGeneration
  for (let attempt = 0; attempt < 40; attempt += 1) {
    const pending = Object.values(activityDomainState.value).filter((row) => row.status === "pending")
    if (!pending.length) return
    await new Promise((resolve) => setTimeout(resolve, 1500))
    if (!alive || generation !== activityDomainGeneration || props.planId !== planId) return
    try {
      const next = await api.get(planId)
      if (!alive || generation !== activityDomainGeneration || props.planId !== planId) return
      syncActivityDomains(next)
    } catch {
      return
    }
  }
}

async function load(): Promise<void> {
  if (!alive) return
  const epoch = ++loadEpoch
  loading.value = true
  loadError.value = ''
  try {
    const next = await api.get(props.planId)
    if (!alive || epoch !== loadEpoch) return
    editorEpoch += 1
    detail.value = next
    unsubscribe?.()
    controller = new WeeklyEditorController({
      detail: next,
      api,
      editorEpoch,
      settle: () => settleComposition(),
      viewContent: viewContentFor(next),
    })
    unsubscribe = controller.subscribe(syncState)
    const autoFilled = autoFillUniqueSources(next, controller)
    syncActivityDomains(next)
    registerBridge()
    if (autoFilled) {
      syncState()
      scheduleDraftAutoSave()
      notice.value = '已自动带入可识别的本人日来源，正在自动保存；可核对或修改文本。'
    }
    // Unlabelled titles are judged by the model as part of the normal import.
    // Cached results were already applied; only truly unjudged days are sent.
    void requestMissingDomains(next.plan.id).then(() => settleRequestedDomains(next.plan.id))
  } catch (error) {
    if (alive && epoch === loadEpoch) loadError.value = projectWeeklyError(error).message
  } finally {
    if (alive && epoch === loadEpoch) loading.value = false
  }
}

function resetForContext(): void {
  weeklyUndoStack.length = 0
  themeGatePromise = null
  themeGateBusy.value = false
  generationEntryLock = false
  clearDraftAutoSaveTimer()
  draftAutoSavePending = false
  loadEpoch += 1
  editorEpoch += 1
  unsubscribe?.()
  unsubscribe = null
  if (controller) controller.resetForContext('restore', editorEpoch)
  controller = null
  bridge = null
  detail.value = null
  content.value = null
  dirty.value = false
  unknown.value = false
  busy.value = false
  exportBusy.value = false
  aiBusy.value = false
  aiBlocking.value = null
  aiStatus.value = null
  clearAiStatusTimer()
  clearAllAiNotice()
  allAiConfirmOpen.value = false
  allAiBusy.value = false
  sharedOpen.value = false
  sharedBusy.value = false
  sharedBlocking.value = null
  blocking.value = null
  refreshPreviewData.value = null
  refreshPreviewMeta.value = null
  historyOpen.value = false
  reissueSource.value = null
  reissuePending.value = false
  reissueGeneration += 1
  confirmOpen.value = false
  confirmPreview.value = null
  confirmDateGeneration += 1
  exportOpen.value = false
  historyExportOpen.value = false
  exportConfirmation.value = null
  selectedAiColumns.value = [...WEEKLY_AI_COLUMNS]
  aiPanel.value = null
  materialNotice.value = ''
  currentDirectionalOpen.value = false
  currentDirectionalBusy.value = false
  currentDirectionalRequest.value = null
  currentDirectionalNotice.value = ''
  morningTalkOpen.value = false
  morningTalkBusy.value = false
  morningTalkRequest.value = null
  morningTalkDate.value = ''
  morningTalkVersion.value = 0
  morningTalkTheme.value = ''
  sectionModal.value = null
  sectionDialogOpen.value = false
  sectionConflict.value = false
  sectionConflictSignature.value = null
  releaseModalComposition()
  sectionModalSeq += 1
  activeSection.value = 'overview'
  releaseComposition()
  loadError.value = ''
  emit('register-editor', null)
  emit('busy', { identity: `${props.planId}:${editorEpoch}`, busy: false })
}

watch(() => [props.planId, props.profileEpoch], () => { resetForContext(); void load() })
onMounted(() => {
  if (typeof window !== 'undefined') {
    if (typeof window.addEventListener === 'function') {
      window.addEventListener('kgm-request-undo', onWeeklyUndoShortcut)
    }
    ;(window as unknown as { __d1WeeklyEditor?: object }).__d1WeeklyEditor = {
      activeSection: () => activeSection.value,
      sections: () => WEEKLY_SECTIONS.map((section) => ({ ...section })),
      selectSection: (key: string) => selectSection(key as WeeklySectionKey),
      openSectionModal: (key: string) => openSectionModal(key as WeeklySectionKey),
      cancelSectionModal: () => cancelSectionModal(),
      applySectionModal: () => applySectionModal(),
      sectionOpen: () => sectionDialogOpen.value,
      sectionDirty: () => sectionModalDirty.value,
      sectionConflict: () => sectionConflict.value,
      sectionConflictSignature: () => sectionConflictSignature.value,
      sectionComposing: () => modalComposing.value,
      sectionApplying: () => sectionApplying.value,
      sectionApplyBlocked: () => sectionApplyBlocked.value,
      sectionKey: () => sectionModal.value?.key ?? null,
      notice: () => notice.value,
      blockingMessage: () => blocking.value?.message ?? null,
      content: () => content.value,
      columns: () => (content.value ? { ...content.value.weekly_columns } : null),
      autoSaveDraft: () => autoSaveDraft(),
      clearCurrentWeekly: () => clearCurrentWeekly(),
      undoLastEdit: () => undoWeeklyEdit(),
    }
  }
  void load()
})
onBeforeUnmount(() => {
  alive = false
  themeGatePromise = null
  themeGateBusy.value = false
  generationEntryLock = false
  clearDraftAutoSaveTimer()
  clearAiStatusTimer()
  clearAllAiNoticeTimer()
  if (controller) controller.resetForContext('retire', ++editorEpoch)
  controller = null
  unsubscribe?.()
  unsubscribe = null
  sectionModal.value = null
  sectionDialogOpen.value = false
  sectionConflict.value = false
  sectionConflictSignature.value = null
  releaseModalComposition()
  sectionModalSeq += 1
  if (typeof window !== 'undefined') {
    if (typeof window.removeEventListener === 'function') {
      window.removeEventListener('kgm-request-undo', onWeeklyUndoShortcut)
    }
    delete (window as unknown as { __d1WeeklyEditor?: object }).__d1WeeklyEditor
  }
  releaseComposition()
  emit('register-editor', null)
})

function clearDraftAutoSaveTimer(): void {
  if (draftAutoSaveTimer !== null) {
    clearTimeout(draftAutoSaveTimer)
    draftAutoSaveTimer = null
  }
}
function draftAutoSaveBlocked(): boolean {
  return props.disabled
    || !controller
    || !dirty.value
    || busy.value
    || unknown.value
    || sectionDialogOpen.value
    || confirmOpen.value
    || historyOpen.value
    || exportOpen.value
    || historyExportOpen.value
    || sharedOpen.value
    || currentDirectionalOpen.value
    || reissuePending.value
}
function scheduleDraftAutoSave(): void {
  if (props.disabled || !controller) return
  clearDraftAutoSaveTimer()
  draftAutoSaveTimer = setTimeout(() => {
    draftAutoSaveTimer = null
    void autoSaveDraft()
  }, DRAFT_AUTO_SAVE_MS)
}
async function autoSaveDraft(): Promise<void> {
  const current = controller
  if (!current || !dirty.value) return
  if (draftAutoSaveBlocked()) {
    if (!props.disabled && !unknown.value) draftAutoSavePending = true
    return
  }
  draftAutoSavePending = false
  const identity = current.identity()
  const outcome = await current.saveCurrent()
  if (!alive || controller !== current || current.identity() !== identity) return
  syncState()
  detail.value = current.getDetail()
  const failure = current.getLastFailure()
  if (outcome === 'saved' || outcome === 'unchanged') {
    notice.value = '已自动保存草稿'
    setFailureLocation(null)
  } else {
    notice.value = weeklySaveNotice(outcome, failure)
    setFailureLocation(failure)
  }
}
function edit(mutator: (draft: WeeklyDraftContent) => void): void {
  if (!controller || props.disabled) return
  if (!weeklyUndoApplying) {
    weeklyUndoStack.push(controller.getContent())
    if (weeklyUndoStack.length > 30) weeklyUndoStack.shift()
  }
  controller.updateContent(mutator)
  syncState()
  scheduleDraftAutoSave()
}
function updateColumn(key: keyof WeeklyDraftContent['weekly_columns'], value: string): void {
  edit((draft) => { draft.weekly_columns[key] = value })
}
function updateTheme(value: string): void {
  edit((draft) => { draft.theme = value })
}
function updateOverride(index: number, field: 'morning_talk_topic' | 'group_activity_theme', value: string): void {
  edit((draft) => { draft.deterministic[index].override[field] = value })
}
function followDay(index: number, field: 'morning_talk_topic' | 'group_activity_theme'): void {
  edit((draft) => { draft.deterministic[index].override[field] = null })
}
function setSlot(slot: WeeklySlot, source: WeeklyGameChoice): void {
  edit((draft) => { draft.outdoor_game_slots[slot] = source })
}
function clearSlot(slot: WeeklySlot): void {
  // Keep an explicit, server-persisted blank item so auto-import cannot refill
  // a game the teacher cleared when the app reopens on a new localhost port.
  edit((draft) => { draft.outdoor_game_slots[slot] = emptyManualGame(slot) })
}
function emptyManualGame(slot: WeeklySlot): WeeklyGameChoice {
  return {
    source_kind: 'manual', manual_item_id: null,
    client_key: `manual-${slot}-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`,
    daily_plan_id: null, content_id: null, content_version: null, content_hash: null,
    section: null, group_id: null, game_id: null, name: '', shared_objectives: '',
    guidance_points: '', focus_guidance: '',
  }
}
function newManual(slot: WeeklySlot): void {
  edit((draft) => { draft.outdoor_game_slots[slot] = emptyManualGame(slot) })
}
function updateManual(slot: WeeklySlot, field: 'name' | 'shared_objectives' | 'guidance_points' | 'focus_guidance', value: string): void {
  edit((draft) => {
    const game = draft.outdoor_game_slots[slot]
    if (game?.source_kind === 'manual') game[field] = value
  })
}
function updateMaterials(value: string): void {
  if (!materialEditable.value) return
  edit((draft) => { draft.materials = value })
  materialNotice.value = ''
}
async function saveMaterials(): Promise<void> {
  if (!controller || props.disabled || !materialEditable.value) return
  const current = controller
  const identity = current.identity()
  const outcome = await current.saveCurrent()
  if (controller !== current || current.identity() !== identity) return
  syncState()
  materialNotice.value = outcome === 'saved' || outcome === 'unchanged'
    ? '材料正文已保存'
    : weeklySaveNotice(outcome, current.getLastFailure())
}
function requestFocusArea(): void {
  if (props.disabled) return
  activeSection.value = 'focus'
  void nextTick(() => {
    const element = focusCard.value
    if (!element) return
    element.scrollIntoView?.({ block: 'center' })
    element.focus?.()
  })
}
/**
 * Synchronous entry lock shared by every weekly generation button.  It closes
 * the async gap before the theme gate/panel starts so double clicks and two
 * different entry points cannot launch parallel generation chains.
 */
let generationEntryLock = false
async function withGenerationEntry(task: () => Promise<void>): Promise<void> {
  if (generationEntryLock) {
    notice.value = '已有生成操作正在发起：请等待当前操作完成或取消后再试'
    return
  }
  generationEntryLock = true
  try {
    await task()
  } finally {
    generationEntryLock = false
  }
}

/**
 * Prompt once for the weekly theme that every generation entry shares.
 *
 * The dialog is intentionally explicit: cancel never generates, confirm saves
 * the theme through the normal draft save path, and only a confirmed save
 * returns true so the caller continues its original operation.  A pending gate
 * rejects re-entry instead of stacking prompts or starting a second request.
 */
async function promptWeeklyTheme(): Promise<string | null> {
  try {
    const result = await ElMessageBox.prompt(
      '本周主题是周计划 AI 生成的基础依据。填写并保存后将继续刚才的生成操作；取消则不会发起生成。',
      '请先填写本周主题',
      {
        confirmButtonText: '保存并继续',
        cancelButtonText: '取消',
        inputValue: content.value?.theme ?? '',
        inputPlaceholder: '例如：秋天的树叶',
        inputValidator: (value: string) =>
          value.trim() ? true : '请填写本周主题',
        closeOnClickModal: false,
      },
    )
    return String((result as { value?: unknown }).value ?? '')
  } catch {
    return null
  }
}

async function ensureWeeklyThemeForGeneration(): Promise<boolean> {
  if (!weeklyThemeNeedsInput(content.value)) return true
  if (themeGatePromise) return false
  const current = controller
  if (!current || props.disabled) {
    notice.value = '当前周计划不可用，未发起生成'
    return false
  }
  themeGateBusy.value = true
  syncState()
  const task = (async () => {
    const value = await promptWeeklyTheme()
    if (value === null) {
      notice.value = '已取消：未填写并保存本周主题，未发起生成'
      return false
    }
    const theme = value.trim()
    if (!theme) {
      notice.value = '本周主题不能为空，未发起生成'
      return false
    }
    if (!alive || controller !== current || props.disabled) {
      notice.value = '页面或档案已变化，本次未发起生成'
      return false
    }
    const identity = current.identity()
    current.updateContent((draft) => { draft.theme = theme })
    syncState()
    const outcome = await current.saveCurrent()
    if (!alive || controller !== current || current.identity() !== identity) {
      notice.value = '保存期间周计划页面或草稿已变化：本次未发起生成，请重新进入后重试'
      return false
    }
    syncState()
    const failure = current.getLastFailure()
    if (outcome !== 'saved' && outcome !== 'unchanged') {
      setFailureLocation(failure)
      notice.value = `本周主题保存未完成：${failure?.message ?? weeklySaveNotice(outcome, failure)}；未发起生成，请先保存主题后重试`
      return false
    }
    setFailureLocation(null)
    notice.value = '本周主题已保存，正在继续原生成操作…'
    return true
  })()
  themeGatePromise = task
  try {
    return await task
  } finally {
    if (themeGatePromise === task) themeGatePromise = null
    themeGateBusy.value = false
    syncState()
  }
}

async function startAiLocked(
  kind: 'games' | 'columns' | 'materials',
  columns?: WeeklyAiColumn[],
): Promise<void> {
  if (props.disabled) {
    notice.value = '当前页面不可用，未发起 AI 生成'
    return
  }
  if (!aiPanel.value) {
    notice.value = 'AI 面板尚未就绪，未发起生成；请稍后重试或从“任务”入口查看'
    return
  }
  if (sectionDialogOpen.value) {
    notice.value = '栏目编辑弹窗尚未关闭：请先确定或取消后再发起 AI 生成'
    return
  }
  if (allAiBusy.value) {
    notice.value = '一键补齐正在进行：请等待完成或查看右下角 AI 状态'
    return
  }
  if (aiBusy.value) {
    notice.value = '已有 AI 任务正在处理：请等待完成或核对原任务后再发起新的生成'
    return
  }
  if (!(await ensureWeeklyThemeForGeneration())) return
  clearAllAiNotice()
  clearAiStatusTimer()
  aiStatus.value = null
  // Keep the teacher's current column on screen. The panel reports live
  // progress in the page-level inline card; the AI pane opens only when the
  // teacher explicitly asks to review a generated candidate.
  try {
    if (kind === 'games') await aiPanel.value.startGames()
    else if (kind === 'columns') await aiPanel.value.startColumns(columns)
    else await aiPanel.value.startMaterials()
  } catch (error) {
    notice.value = `AI 生成未发起：${projectWeeklyError(error).message}`
  }
}

async function startAi(
  kind: 'games' | 'columns' | 'materials',
  columns?: WeeklyAiColumn[],
): Promise<void> {
  await withGenerationEntry(() => startAiLocked(kind, columns))
}

/** Scoped game generation: only the current slot or focus area. */
async function startScopedGameLocked(scope: string): Promise<void> {
  if (props.disabled || !aiPanel.value || sectionDialogOpen.value || allAiBusy.value) return
  if (aiBusy.value) {
    notice.value = '已有 AI 任务正在处理：请等待完成或核对原任务后再发起新的生成'
    return
  }
  if (!(await ensureWeeklyThemeForGeneration())) return
  if (!alive || !aiPanel.value || props.disabled) return
  clearAllAiNotice()
  clearAiStatusTimer()
  aiStatus.value = null
  try {
    await aiPanel.value.startGames(scope)
  } catch (error) {
    notice.value = `AI 生成未发起：${projectWeeklyError(error).message}`
  }
}

async function startScopedGame(scope: string): Promise<void> {
  await withGenerationEntry(() => startScopedGameLocked(scope))
}

function showWeeklyAiCandidates(): void {
  activeSection.value = 'ai'
}

function openCurrentDirectional(
  field: string,
  label: string,
  text: string,
): void {
  if (props.disabled || !controller || !text.trim()) return
  const saved = controller.savedDraftRef()
  const scope: DirectionalScope = {
    kind: 'weekly_record',
    record_id: props.planId,
    version: saved.version,
    field,
  }
  currentDirectionalRequest.value = {
    scope,
    fieldText: text,
    selection: wholeDirectionalSelection(text),
    sourceLabel: `周计划 · ${label}（当前草稿正文）`,
    sourceLines: [
      `草稿 v${saved.version}`,
      controller.isDirty() ? '含未保存修改；采用后仅写入草稿' : '与已保存草稿一致',
      label,
    ],
  }
  currentDirectionalOpen.value = true
}

function applyCurrentDirectional(
  payload: DirectionalAdoptPayload,
): DirectionalApplyResult {
  const request = currentDirectionalRequest.value
  if (!request || payload.snapshot.scope.kind !== 'weekly_record') {
    return { ok: false, message: '当前周计划定向目标已失效，请重新选择' }
  }
  if (!controller || !content.value) {
    return { ok: false, message: '周计划已变化，请重新选择' }
  }
  const saved = controller.savedDraftRef()
  if (
    payload.snapshot.scope.record_id !== props.planId
    || payload.snapshot.scope.version !== saved.version
    || payload.snapshot.scope.field !== request.scope.field
    || payload.snapshot.profileEpoch !== props.profileEpoch
  ) {
    return { ok: false, message: '周计划、档案或字段版本已变化，请重新选择' }
  }
  const field = String(request.scope.field)
  if (liveFieldValue(field) !== payload.snapshot.fieldText) {
    return { ok: false, message: '当前正文已发生变化：请保留候选并重新选择本栏正文' }
  }
  const value = payload.fieldAfter
  if (field.startsWith('column.')) {
    const key = field.slice('column.'.length)
    if (!(WEEKLY_COLUMN_KEYS as readonly string[]).includes(key)) {
      return { ok: false, message: '当前栏目已变化，请重新选择' }
    }
    edit((draft) => { draft.weekly_columns[key as WeeklyColumnKey] = value })
  } else if (field === 'materials.text') {
    if (!materialEditable.value) {
      return { ok: false, message: '材料尚未采用，不能定向修改' }
    }
    edit((draft) => { draft.materials = value })
  } else if (field.startsWith('slot.')) {
    const rest = field.slice('slot.'.length)
    const dot = rest.lastIndexOf('.')
    const slot = rest.slice(0, dot) as WeeklySlot
    const gameField = rest.slice(dot + 1)
    const game = content.value.outdoor_game_slots[slot]
    if (
      !game ||
      game.source_kind === 'daily_plan' ||
      !GAME_DIRECTION_FIELDS.some((item) => item.key === gameField)
    ) {
      return { ok: false, message: '当前游戏已变化，请重新选择' }
    }
    edit((draft) => {
      const current = draft.outdoor_game_slots[slot]
      if (current) draft.outdoor_game_slots[slot] = { ...current, [gameField]: value }
    })
  } else if (field.startsWith('focus.')) {
    const focusField = field.slice('focus.'.length)
    const focus = content.value.focus_area
    if (
      !focus ||
      focus.source_kind === 'daily_plan' ||
      !FOCUS_DIRECTION_FIELDS.some((item) => item.key === focusField)
    ) {
      return { ok: false, message: '当前重点区域已变化，请重新选择' }
    }
    edit((draft) => {
      if (draft.focus_area) {
        draft.focus_area = { ...draft.focus_area, [focusField]: value }
      }
    })
  } else {
    return { ok: false, message: '当前字段不支持定向修改' }
  }
  currentDirectionalOpen.value = false
  currentDirectionalNotice.value = 'AI 结果已写入草稿，尚未保存；请核对后点击“保存”。'
  return { ok: true }
}

function morningTalkBasisLines(context: {
  group_activity_theme: string | null
  group_activity_objectives: string | null
  group_activity_process: string | null
}): string[] {
  const lines = [`活动主题：${context.group_activity_theme?.trim() || '（空）'}`]
  if (context.group_activity_objectives?.trim()) {
    lines.push(`活动目标：${context.group_activity_objectives.trim()}`)
  }
  if (context.group_activity_process?.trim()) {
    lines.push(`活动过程：${context.group_activity_process.trim()}`)
  }
  return lines
}

/**
 * Generate one morning-talk topic from the same day's saved collective
 * activity.  This reuses the existing directional-revision task/lifecycle and
 * explicit preview; only the target day's morning-talk override is written.
 */
async function startMorningTalkLocked(day: WeeklyDay): Promise<void> {
  if (
    props.disabled
    || !controller
    || loading.value
    || busy.value
    || aiBusy.value
    || morningTalkBusy.value
    || sectionDialogOpen.value
  ) return
  if (day.day_state !== 'teaching') {
    notice.value = '非教学日不生成晨间谈话'
    return
  }
  if (day.effective.morning_talk_topic.trim()) {
    notice.value = '当日已有晨间谈话，未覆盖；如需 AI 建议请先明确保留现有内容'
    return
  }
  if (day.override.morning_talk_topic !== null) {
    notice.value = '当日晨间谈话已明确保留或清空，未自动覆盖'
    return
  }
  if (!(await ensureWeeklyThemeForGeneration())) return
  if (!alive || !controller || !content.value || props.disabled) {
    notice.value = '页面或档案已变化，未发起晨间谈话生成'
    return
  }
  const release = controller.beginExternalBusy('weekly-morning-talk')
  morningTalkBusy.value = true
  try {
    if (controller.isDirty()) {
      const outcome = await controller.saveCurrent()
      if (outcome !== 'saved' && outcome !== 'unchanged') {
        notice.value = weeklySaveNotice(outcome, controller.getLastFailure())
        return
      }
    }
    const context = await api.activityContext(props.planId, day.date)
    if (!context.can_generate) {
      notice.value = `未生成晨间谈话：${context.reason || '当日活动依据不完整'}`
      return
    }
    const lines = morningTalkBasisLines(context)
    const fieldText = lines.join('\n')
    const version = controller.savedDraftRef().version
    morningTalkDate.value = day.date
    morningTalkVersion.value = version
    morningTalkTheme.value = context.group_activity_theme?.trim() || ''
    morningTalkRequest.value = {
      scope: {
        kind: 'weekly_record',
        record_id: props.planId,
        version,
        field: `morning_talk.${day.date}`,
      },
      fieldText,
      selection: { start: 0, end: fieldText.length, text: fieldText },
      sourceLabel: `晨间谈话 · ${day.date} 集体活动依据`,
      sourceLines: [
        ...lines,
        '只写入当前本地周草稿；在线共享版的晨谈不会自动改写。',
      ],
      sourceStale: false,
    }
    morningTalkOpen.value = true
  } catch (error) {
    notice.value = `读取晨间谈话活动依据失败：${projectWeeklyError(error).message}`
  } finally {
    morningTalkBusy.value = false
    release()
  }
}

async function startMorningTalk(day: WeeklyDay): Promise<void> {
  await withGenerationEntry(() => startMorningTalkLocked(day))
}

async function applyMorningTalkAdoption(
  payload: DirectionalAdoptPayload,
): Promise<DirectionalApplyResult> {
  const request = morningTalkRequest.value
  if (!request || payload.snapshot.scope.kind !== 'weekly_record') {
    return { ok: false, message: '晨间谈话生成目标已失效，请重新选择' }
  }
  if (!controller || !content.value) {
    return { ok: false, message: '周计划已变化，请重新选择' }
  }
  const saved = controller.savedDraftRef()
  const date = morningTalkDate.value
  if (
    payload.snapshot.scope.record_id !== props.planId
    || payload.snapshot.scope.field !== `morning_talk.${date}`
    || payload.snapshot.scope.version !== morningTalkVersion.value
    || saved.version !== morningTalkVersion.value
    || payload.snapshot.profileEpoch !== props.profileEpoch
  ) {
    return { ok: false, message: '周计划、档案或草稿版本已变化，请重新选择并生成' }
  }
  const day = content.value.deterministic.find((row) => row.date === date)
  if (!day || day.day_state !== 'teaching') {
    return { ok: false, message: '目标教学日已变化，未写入晨间谈话' }
  }
  if (day.effective.group_activity_theme.trim() !== morningTalkTheme.value) {
    return { ok: false, message: '当日集体活动依据已变化，未写入晨间谈话；请重新生成' }
  }
  if (day.effective.morning_talk_topic.trim() || day.override.morning_talk_topic !== null) {
    return { ok: false, message: '目标日已有晨间谈话或已明确保留/清空，未覆盖' }
  }
  const replacement = payload.replacement.trim()
  if (!replacement) {
    return { ok: false, message: '生成结果为空，未写入晨间谈话' }
  }
  // The task result is only usable while the same saved activity basis is
  // still current.  Re-read it so a daily target/process edit (or a changed
  // weekly title) during model wait cannot be adopted as the new topic.
  let current
  try {
    current = await api.activityContext(props.planId, date)
  } catch {
    return { ok: false, message: '无法核对当日活动依据：未写入晨间谈话，请重试' }
  }
  if (
    morningTalkRequest.value !== request
    || !controller
    || controller.savedDraftRef().version !== morningTalkVersion.value
    || !content.value
  ) {
    return { ok: false, message: '周计划或草稿版本已变化，未写入晨间谈话' }
  }
  if (!current.can_generate) {
    return {
      ok: false,
      message: current.reason || '当日晨间谈话或活动依据已变化，未覆盖',
    }
  }
  const currentBasis = morningTalkBasisLines(current).join('\n')
  if (currentBasis !== request.fieldText) {
    return { ok: false, message: '当日集体活动依据已变化，未写入晨间谈话；请重新生成' }
  }
  const liveDay = content.value.deterministic.find((row) => row.date === date)
  if (
    !liveDay
    || liveDay.day_state !== 'teaching'
    || liveDay.effective.morning_talk_topic.trim()
    || liveDay.override.morning_talk_topic !== null
  ) {
    return { ok: false, message: '目标日已有晨间谈话或已明确保留/清空，未覆盖' }
  }
  edit((draft) => {
    const row = draft.deterministic.find((item) => item.date === date)
    if (row) row.override.morning_talk_topic = replacement
  })
  morningTalkOpen.value = false
  morningTalkRequest.value = null
  notice.value = '已按当日集体活动生成晨间谈话并写入当前草稿，尚未保存；请核对后保存。'
  return { ok: true }
}

async function startColumnAi(field: WeeklyColumnKey): Promise<void> {
  await startAi('columns', [field])
}

async function startAllColumnsAi(): Promise<void> {
  await startAi('columns', [...WEEKLY_AI_COLUMNS])
}

const MISSING_AI_GAME_LABELS: Record<string, string> = {
  collective_1: '集体游戏一',
  collective_2: '集体游戏二',
  free_choice_1: '自选游戏',
}

const missingAiSummary = computed(() => {
  const missing = missingWeeklyAiContent(content.value)
  const lines: string[] = []
  if (missing.games.length) lines.push(`户外游戏：${missing.games.map((slot) => MISSING_AI_GAME_LABELS[slot] ?? slot).join('、')}`)
  if (missing.focusArea) lines.push('本周重点区域')
  if (missing.talks.length) lines.push(`晨间谈话：${missing.talks.map((day) => day.date).join('、')}`)
  if (missing.columns.length) lines.push(`本周栏目：${missing.columns.map((key) => WEEKLY_COLUMN_LABELS[key]).join('、')}`)
  if (missing.materials) lines.push('材料准备')
  return { ...missing, lines }
})

async function openGenerateAllLocked(): Promise<void> {
  if (props.disabled || busy.value || !controller || !content.value) return
  if (!missingAiSummary.value.total) {
    showAllAiNotice('当前周计划没有可补齐的空白游戏、晨谈、本周栏目或材料', 'info', 10_000)
    return
  }
  if (!(await ensureWeeklyThemeForGeneration())) return
  if (!alive || props.disabled || !controller || !content.value) return
  clearAllAiNotice()
  allAiConfirmOpen.value = true
}

async function openGenerateAll(): Promise<void> {
  await withGenerationEntry(openGenerateAllLocked)
}

function delay(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms))
}

interface PendingMorningTalk {
  day: WeeklyDay
  task: DirectionalTask
  fieldText: string
  theme: string
}

/**
 * Fill only blank teaching-day morning talks from each day's saved collective
 * activity.  The same directional task and explicit result checks as the
 * individual "AI 生成晨谈" action are used; all tasks are created first, then
 * results are polled with a bound, and only still-blank days with the same
 * source basis are written.  Nothing is confirmed and an unknown/failed
 * request is never resent.
 */
async function generateMissingMorningTalks(
  days: WeeklyDay[],
  report?: (text: string) => void,
): Promise<{ ok: boolean; message: string }> {
  if (!days.length) return { ok: true, message: '' }
  const current = controller
  if (!current) return { ok: false, message: '周计划尚未就绪，未生成晨谈' }
  const savedVersion = current.savedDraftRef().version
  const pending: PendingMorningTalk[] = []
  for (const [index, day] of days.entries()) {
    if (!alive) return { ok: false, message: '页面已关闭，未继续生成晨谈' }
    const liveDay = content.value?.deterministic.find((row) => row.date === day.date)
    if (
      !liveDay
      || liveDay.day_state !== 'teaching'
      || liveDay.effective.morning_talk_topic.trim()
      || liveDay.override.morning_talk_topic !== null
    ) {
      report?.(`晨谈 ${day.date} 已有内容或已明确清空，保留不覆盖`)
      continue
    }
    report?.(`正在生成晨谈（${index + 1}/${days.length}）：${day.date}…`)
    let context
    try {
      context = await api.activityContext(props.planId, day.date)
    } catch (error) {
      return { ok: false, message: `${day.date} 晨谈依据读取失败：${projectWeeklyError(error).message}；未写入任何晨谈` }
    }
    if (!context.can_generate) {
      return {
        ok: false,
        message: `${day.date} 晨谈未生成：${context.reason || '当日活动依据不完整'}；未写入任何晨谈`,
      }
    }
    const lines = morningTalkBasisLines(context)
    const fieldText = lines.join('\n')
    const scope: DirectionalScope = {
      kind: 'weekly_record',
      record_id: props.planId,
      version: savedVersion,
      field: `morning_talk.${day.date}`,
    }
    try {
      const task = await createDirectionalRevision(buildDirectionalRevisionBody({
        requestId: newDirectionalRequestId(),
        scope,
        fieldText,
        selection: wholeDirectionalSelection(fieldText),
        instruction: MORNING_TALK_INSTRUCTION,
      }))
      pending.push({
        day,
        task,
        fieldText,
        theme: context.group_activity_theme?.trim() || '',
      })
    } catch (error) {
      return {
        ok: false,
        message: `${day.date} 晨谈提交结果未确认：${projectWeeklyError(error).message}；不会自动重发，请先核对原请求`,
      }
    }
  }
  if (!pending.length) return { ok: true, message: '' }

  report?.(`正在等待晨谈结果：${pending.length} 天…`)
  const latest = new Map<string, DirectionalTask>()
  for (const item of pending) latest.set(item.task.id, item.task)
  const deadline = Date.now() + 8 * 60 * 1000
  while (Date.now() < deadline) {
    if (!alive) return { ok: false, message: '页面已关闭；晨谈原任务保留，未写入草稿' }
    let live = false
    for (const item of pending) {
      const task = latest.get(item.task.id) ?? item.task
      if (!directionalTaskIsLive(task.status)) continue
      live = true
      try {
        latest.set(item.task.id, await getDirectionalRevision(item.task.id))
      } catch {
        // Keep the last known live state and retry only this read next tick.
      }
    }
    if (!live) break
    await delay(1500)
  }

  const failures: string[] = []
  const ready: Array<PendingMorningTalk & { replacement: string }> = []
  for (const item of pending) {
    const task = latest.get(item.task.id) ?? item.task
    if (task.status !== 'succeeded') {
      const why = task.status === 'outcome_unknown'
        ? '结果不明（可能已发送，不会自动重发）'
        : directionalReasonLabel(task.reason) || task.status
      failures.push(`${item.day.date}：${why}`)
      continue
    }
    if (task.candidate?.status !== 'proposed' || !task.candidate.replacement?.trim()) {
      const why = task.candidate?.question?.trim()
        || task.candidate?.notice?.trim()
        || (task.candidate?.status === 'no_change' ? 'AI 判断无需修改' : 'AI 未返回可用晨谈正文')
      failures.push(`${item.day.date}：${why}`)
      continue
    }
    ready.push({ ...item, replacement: task.candidate.replacement.trim() })
  }
  if (!ready.length) {
    return { ok: false, message: `晨谈未生成：${failures.join('；')}。不会自动重发` }
  }

  report?.(`正在核对晨谈来源：${ready.length} 天…`)
  const verified: typeof ready = []
  for (const item of ready) {
    if (!alive) return { ok: false, message: '页面已关闭；晨谈结果未写入' }
    let currentContext
    try {
      currentContext = await api.activityContext(props.planId, item.day.date)
    } catch (error) {
      failures.push(`${item.day.date}：晨谈依据读取失败（${projectWeeklyError(error).message}）`)
      continue
    }
    const currentBasis = currentContext.can_generate
      ? morningTalkBasisLines(currentContext).join('\n')
      : ''
    if (
      !currentContext.can_generate
      || currentBasis !== item.fieldText
      || (currentContext.group_activity_theme?.trim() || '') !== item.theme
    ) {
      failures.push(`${item.day.date}：当日晨谈依据已变化，未写入`)
      continue
    }
    verified.push(item)
  }
  if (!verified.length) {
    return { ok: false, message: `晨谈结果未写入：${failures.join('；')}` }
  }

  if (current.savedDraftRef().version !== savedVersion) {
    return { ok: false, message: '晨谈生成期间草稿已保存或变化，结果未写入；请核对后重新生成' }
  }
  const liveContent = content.value
  if (!liveContent) return { ok: false, message: '周计划内容已变化，晨谈结果未写入' }
  const writable: typeof verified = []
  for (const item of verified) {
    const liveDay = liveContent.deterministic.find((row) => row.date === item.day.date)
    if (
      !liveDay
      || liveDay.day_state !== 'teaching'
      || liveDay.effective.morning_talk_topic.trim()
      || liveDay.override.morning_talk_topic !== null
      || liveDay.effective.group_activity_theme.trim() !== item.theme
    ) {
      failures.push(`${item.day.date}：当日晨谈或集体活动依据已变化，未覆盖`)
      continue
    }
    writable.push(item)
  }
  if (!writable.length) {
    return { ok: false, message: `晨谈结果未写入：${failures.join('；')}` }
  }
  report?.(`正在写入晨谈：${writable.length} 天…`)
  edit((draft) => {
    for (const item of writable) {
      const row = draft.deterministic.find((value) => value.date === item.day.date)
      if (row) row.override.morning_talk_topic = item.replacement
    }
  })
  const outcome = await current.saveCurrent()
  if (outcome !== 'saved' && outcome !== 'unchanged') {
    return {
      ok: false,
      message: `晨谈已生成但保存未完成：${current.getLastFailure()?.message ?? weeklySaveNotice(outcome, current.getLastFailure())}`,
    }
  }
  report?.(`已写入晨谈：${writable.length} 天`)
  return {
    ok: failures.length === 0,
    message: failures.length
      ? `已写入 ${writable.length} 条晨谈；未生成：${failures.join('；')}`
      : `已写入 ${writable.length} 条晨谈。`,
  }
}

async function confirmGenerateAllLocked(): Promise<void> {
  const current = controller
  const panel = aiPanel.value
  if (props.disabled || !current || !panel || allAiBusy.value || aiBusy.value) return
  const missing = missingAiSummary.value
  if (!missing.total) {
    allAiConfirmOpen.value = false
    notice.value = '当前周计划没有可补齐的空白内容'
    return
  }
  allAiConfirmOpen.value = false
  if (!(await ensureWeeklyThemeForGeneration())) return
  if (!alive || controller !== current || aiPanel.value !== panel || props.disabled) {
    notice.value = '页面或档案已变化，本次未发起一键补齐'
    return
  }
  showAllAiNotice('正在核对空白并保存当前草稿…', 'info')
  panel.oneClickProgress('begin', allAiNotice.value)
  aiStatus.value = null
  clearAiStatusTimer()
  allAiBusy.value = true
  const release = current.beginExternalBusy('weekly-ai-all')
  syncState()
  try {
    if (current.isDirty()) {
      const outcome = await current.saveCurrent()
      if (outcome !== 'saved' && outcome !== 'unchanged') {
        const message = `一键补齐前的保存未完成：${current.getLastFailure()?.message ?? weeklySaveNotice(outcome, current.getLastFailure())}；未发起 AI`
        showAllAiNotice(message, 'warning')
        panel.oneClickProgress('failure', message)
        return
      }
    }
    const weeklyRequest = {
      games: missing.games as string[],
      focusArea: missing.focusArea,
      columns: missing.columns,
      materials: missing.materials,
    }
    const hasWeeklyAi = weeklyRequest.games.length > 0
      || weeklyRequest.focusArea
      || weeklyRequest.columns.length > 0
      || weeklyRequest.materials
    if (hasWeeklyAi) {
      const result = await panel.generateMissing(
        weeklyRequest,
        (text) => {
          showAllAiNotice(text, 'info')
          panel.oneClickProgress('update', text)
        },
      )
      if (!result.ok) {
        showAllAiNotice(result.message, 'warning')
        panel.oneClickProgress('failure', result.message)
        return
      }
    }
    const talkResult = await generateMissingMorningTalks(
      missing.talks,
      (text) => {
        showAllAiNotice(text, 'info')
        panel.oneClickProgress('update', text)
      },
    )
    if (!talkResult.ok) {
      const prefix = hasWeeklyAi
        ? '游戏、本周栏目或材料已按空白补齐；'
        : ''
      const message = prefix + talkResult.message
      showAllAiNotice(message, 'warning')
      panel.oneClickProgress('failure', message)
      return
    }
    const summary = [
      hasWeeklyAi
        ? '游戏、本周栏目或材料已按空白补齐'
        : '',
      missing.talks.length ? `晨谈已补齐 ${missing.talks.length} 天` : '',
    ].filter(Boolean).join('；')
    const message = `${summary || '没有需要补齐的内容'}。尚未确认版本，请核对后保存或确认。`
    showAllAiNotice(message, 'success', 10_000)
    panel.oneClickProgress('success', message)
  } catch (error) {
    const message = `一键补齐失败：${projectWeeklyError(error).message}；原内容已保留`
    showAllAiNotice(message, 'warning')
    panel.oneClickProgress('failure', message)
  } finally {
    allAiBusy.value = false
    release()
    syncState()
  }
}

async function confirmGenerateAll(): Promise<void> {
  await withGenerationEntry(confirmGenerateAllLocked)
}

function candidateGame(candidate: WeeklySourceCandidate): WeeklyDailyGame | null {
  if (candidate.section !== 'morning_games' || (candidate.category !== 'collective' && candidate.category !== 'free_choice')) return null
  return {
    source_kind: 'daily_plan', manual_item_id: null,
    daily_plan_id: candidate.daily_plan_id, content_id: candidate.content_id,
    content_version: candidate.content_version, content_hash: candidate.content_hash,
    section: 'morning_games', group_id: candidate.group_id, game_id: candidate.game_id,
    name: candidate.name, shared_objectives: candidate.shared_objectives,
    guidance_points: candidate.guidance_points, focus_guidance: candidate.focus_guidance,
  }
}
function candidateFocus(candidate: WeeklySourceCandidate): WeeklyFocusArea | null {
  if (candidate.section !== 'post_group_games' || candidate.category !== 'focus' || !candidate.context_kind) return null
  return {
    source_kind: 'daily_plan', manual_item_id: null,
    daily_plan_id: candidate.daily_plan_id, content_id: candidate.content_id,
    content_version: candidate.content_version, content_hash: candidate.content_hash,
    section: 'post_group_games', group_id: candidate.group_id, game_id: candidate.game_id,
    context_kind: candidate.context_kind, area: candidate.area, name: candidate.name,
    objectives: candidate.objectives, guidance: candidate.guidance,
    support_strategy: candidate.support_strategy,
  }
}
function setFocus(focus: WeeklyFocusArea): void {
  edit((draft) => { draft.focus_area = focus })
}
function clearFocus(): void {
  edit((draft) => { draft.focus_area = null })
}
function applyFocusCandidate(candidate: WeeklySourceCandidate): void {
  const focus = candidateFocus(candidate)
  if (focus) setFocus(focus)
}

function updateGameText(
  slot: WeeklySlot,
  field: 'name' | 'shared_objectives' | 'guidance_points' | 'focus_guidance',
  value: string,
): void {
  edit((draft) => {
    const game = draft.outdoor_game_slots[slot]
    if (!game) return
    ;(game as unknown as Record<string, string | null>)[field] = value
  })
}
function updateFocusValue(
  field: 'context_kind' | 'area' | 'name' | 'objectives' | 'guidance' | 'support_strategy',
  value: string,
): void {
  edit((draft) => {
    const focus = draft.focus_area
    if (!focus) return
    if (field === 'context_kind') {
      focus.context_kind = value as 'area' | 'outdoor' | 'special_room'
    } else {
      ;(focus as unknown as Record<string, string | null>)[field] = value
    }
  })
}
function inlineGameCandidates(slot: WeeklySlot): WeeklySourceCandidate[] {
  const otherNames = new Set(
    WEEKLY_GAME_SLOTS
      .filter((key) => key !== slot)
      .map((key) => (content.value?.outdoor_game_slots[key]?.name ?? '').trim().toLocaleLowerCase())
      .filter(Boolean),
  )
  const seen = new Set<string>()
  return candidatesFor(slot).filter((candidate) => {
    const name = candidate.name.trim().toLocaleLowerCase()
    if (!name || otherNames.has(name) || seen.has(name)) return false
    seen.add(name)
    return true
  })
}

function overviewGameAssignments(): Array<{ slot: WeeklySlot; candidate: WeeklySourceCandidate }> {
  const draft = content.value
  if (!draft) return []
  const usedNames = new Set<string>()
  for (const slot of WEEKLY_GAME_SLOTS) {
    const name = (draft.outdoor_game_slots[slot]?.name ?? "").trim().toLocaleLowerCase()
    if (name) usedNames.add(name)
  }
  const assignments: Array<{ slot: WeeklySlot; candidate: WeeklySourceCandidate }> = []
  for (const slot of ["collective_1", "collective_2"] as const) {
    if (draft.outdoor_game_slots[slot]) continue
    const candidate = distinctSourceCandidates(sourceCandidates.value, "collective")
      .find((item) => !usedNames.has((item.name ?? "").trim().toLocaleLowerCase()))
    if (!candidate) continue
    usedNames.add((candidate.name ?? "").trim().toLocaleLowerCase())
    assignments.push({ slot, candidate })
  }
  if (!draft.outdoor_game_slots.free_choice_1) {
    const freeChoices = distinctSourceCandidates(sourceCandidates.value, "free_choice")
      .filter((item) => !usedNames.has((item.name ?? "").trim().toLocaleLowerCase()))
    if (freeChoices.length === 1) assignments.push({ slot: "free_choice_1", candidate: freeChoices[0] })
  }
  return assignments
}
/** The candidate the single per-slot button would import for this slot. */
function overviewSlotCandidate(slot: WeeklySlot): WeeklySourceCandidate | null {
  return overviewGameAssignments().find((item) => item.slot === slot)?.candidate ?? null
}
function overviewFocusCandidate(): WeeklySourceCandidate | null {
  if (content.value?.focus_area) return null
  const focuses = focusCandidates().slice().sort((left, right) =>
    left.date.localeCompare(right.date)
    || left.group_id.localeCompare(right.group_id)
    || left.game_id.localeCompare(right.game_id))
  const signatures = new Set(focuses.map((item) =>
    [item.context_kind ?? "", item.area ?? "", item.name.trim()].join("|")))
  return focuses.length > 0 && signatures.size === 1 ? focuses[0] : null
}


/** Which slots/focus the block-level import would fill right now. */
const overviewImportPlan = computed(() => {
  const draft = content.value
  if (!draft) return { games: [] as WeeklySlot[], focus: false, assignments: [] }
  const assignments = overviewGameAssignments()
  return {
    games: assignments.map((item) => item.slot),
    focus: Boolean(overviewFocusCandidate()),
    assignments,
  }
})

/**
 * One-click block import for the whole "周游戏与重点区域" card.
 *
 * Only empty slots are filled, and only when a single unambiguous source
 * exists for them; manual/AI/selected content and explicit clears keep the
 * existing protection rules and are never overwritten.
 */
function importOverviewSources(): void {
  if (props.disabled || busy.value) return
  const plan = overviewImportPlan.value
  if (!plan.assignments.length && !plan.focus) return
  const chosen = new Map<WeeklySlot, WeeklySourceCandidate>()
  for (const { slot, candidate } of plan.assignments) chosen.set(slot, candidate)
  const focus = plan.focus ? overviewFocusCandidate() : null
  edit((draft) => {
    for (const [slot, candidate] of chosen) {
      const game = candidateGame(candidate)
      if (game && !draft.outdoor_game_slots[slot]) draft.outdoor_game_slots[slot] = game
    }
    const focusValue = focus ? candidateFocus(focus) : null
    if (focusValue && !draft.focus_area) draft.focus_area = focusValue
  })
  notice.value = `已带入 ${chosen.size + (focus ? 1 : 0)} 项本周可用来源；其余仍可从各栏候选选择或手工填写。`
}

function importGameCandidate(slot: WeeklySlot, candidate: WeeklySourceCandidate): void {
  const game = candidateGame(candidate)
  if (!game) return
  setSlot(slot, game)
  notice.value = '已带入该日本来源；修改文字会保留来源并自动保存。'
}
function importFocusCandidate(candidate: WeeklySourceCandidate): void {
  const focus = candidateFocus(candidate)
  if (!focus) return
  setFocus(focus)
  notice.value = '已带入该重点区域来源；修改文字会保留来源并自动保存。'
}
function startManualGameInline(slot: WeeklySlot): void {
  newManual(slot)
  notice.value = '已新建手工游戏；填写文字会自动保存。'
}
function updateMaterialsInline(value: string): void {
  if (!materialEditable.value) return
  edit((draft) => { draft.materials = value })
}
function updateGameField(slot: WeeklySlot, field: string, value: string): void {
  updateGameText(slot, field as 'name' | 'shared_objectives' | 'guidance_points' | 'focus_guidance', value)
}

const GAME_DIRECTION_FIELDS = [
  { key: 'name', label: '名称' },
  { key: 'shared_objectives', label: '共享目标' },
  { key: 'guidance_points', label: '指导' },
  { key: 'focus_guidance', label: '重点指导' },
] as const
const FOCUS_DIRECTION_FIELDS = [
  { key: 'name', label: '名称' },
  { key: 'objectives', label: '目标' },
  { key: 'guidance', label: '指导' },
  { key: 'support_strategy', label: '支持策略' },
] as const

function liveFieldValue(field: string): string {
  if (!content.value) return ''
  if (field === 'materials.text') return content.value.materials ?? ''
  if (field.startsWith('column.')) {
    const key = field.slice('column.'.length) as WeeklyColumnKey
    return content.value.weekly_columns[key] ?? ''
  }
  if (field.startsWith('slot.')) {
    const rest = field.slice('slot.'.length)
    const dot = rest.lastIndexOf('.')
    const slot = rest.slice(0, dot) as WeeklySlot
    const key = rest.slice(dot + 1)
    return String((content.value.outdoor_game_slots[slot] as Record<string, unknown> | null)?.[key] ?? '')
  }
  if (field.startsWith('focus.')) {
    const key = field.slice('focus.'.length)
    return String((content.value.focus_area as Record<string, unknown> | null)?.[key] ?? '')
  }
  return ''
}

function openGameFieldDirectional(field: (typeof GAME_DIRECTION_FIELDS)[number]['key'], label: string): void {
  if (!activeGameSlot.value || !activeGame.value) return
  const value = String((activeGame.value as unknown as Record<string, unknown>)[field] ?? '')
  if (!value.trim()) return
  openCurrentDirectional(`slot.${activeGameSlot.value}.${field}`, `${WEEKLY_SLOT_LABELS[activeGameSlot.value]}·${label}`, value)
}

function openFocusFieldDirectional(field: typeof FOCUS_DIRECTION_FIELDS[number]['key'], label: string): void {
  const focus = content.value?.focus_area
  if (!focus) return
  const value = String((focus as Record<string, unknown>)[field] ?? '')
  if (!value.trim()) return
  openCurrentDirectional(`focus.${field}`, `重点区域·${label}`, value)
}
const outdoorSlots: WeeklySlot[] = ['collective_1', 'collective_2', 'free_choice_1']
function candidatesFor(slot: WeeklySlot): WeeklySourceCandidate[] {
  if (slot === 'free_choice_1') return sourceCandidates.value.filter((item) => item.section === 'morning_games' && item.category === 'free_choice')
  return sourceCandidates.value.filter((item) => item.section === 'morning_games' && item.category === 'collective')
}
function focusCandidates(): WeeklySourceCandidate[] {
  return sourceCandidates.value.filter((item) => item.section === 'post_group_games' && item.category === 'focus' && item.context_kind !== null)
}
function candidateText(candidate: WeeklySourceCandidate): string {
  const game = candidateGame(candidate)
  if (game) return `${candidate.date} · ${gameText(game)}`
  const focus = candidateFocus(candidate)
  if (focus) return `${candidate.date} · ${focusText(focus)}`
  return '来源内容待核对'
}
function slotOf(key: WeeklySlot): WeeklyGameChoice | null { return content.value?.outdoor_game_slots[key] ?? null }
function manualOf(key: WeeklySlot): WeeklyManualGame | null { const game = slotOf(key); return game?.source_kind === 'manual' ? game : null }
function sourceDateLabel(id: string): string { return `${currentSourceDates.value[id] ?? '日期待核'} · 日计划 v` }
function gameText(game: WeeklyGameChoice | null): string {
  if (!game) return '未选择'
  if (game.source_kind === 'manual') return `手工：${game.name || '（未填名称）'} · 目标 ${game.shared_objectives || '—'} · 指导 ${game.guidance_points || '—'} · 重点 ${game.focus_guidance || '—'}`
  if (game.source_kind === 'ai_supplement') return `AI 补充：${game.name} · 目标 ${game.shared_objectives || '—'} · 指导 ${game.guidance_points || '—'} · 重点 ${game.focus_guidance || '—'}`
  return `${game.name} · 日来源 v${game.content_version} · 目标 ${game.shared_objectives || '—'} · 指导 ${game.guidance_points || '—'} · 重点 ${game.focus_guidance || '—'}`
}
function focusText(focus: WeeklyFocusChoice): string {
  if (focus.source_kind === 'ai_supplement') return `AI 补充 · ${focus.name} · 目标 ${focus.objectives || '—'} · 指导 ${focus.guidance || '—'} · 支持 ${focus.support_strategy || '—'}`
  return `${contextKindLabel(focus.context_kind)} ${focus.area || ''} · ${focus.name} · v${focus.content_version} · 目标 ${focus.objectives || '—'} · 指导 ${focus.guidance || '—'} · 支持 ${focus.support_strategy || '—'}`
}

function dayStateLabel(value: string): string { return value === 'teaching' ? '教学日' : value === 'rest' ? '休息日' : '学期外' }
function sourceStateLabel(value: string): string { return value === 'saved' ? '本人日计划已保存' : value === 'no_plan' ? '缺本人日计划' : '无需日来源' }
function contextKindLabel(value: string): string { return value === 'area' ? '区域' : value === 'outdoor' ? '户外' : '专用室' }
function candidateKey(candidate: WeeklySourceCandidate): string {
  return [candidate.date, candidate.section, candidate.category, candidate.daily_plan_id, candidate.content_id, candidate.content_version, candidate.group_id, candidate.game_id, candidate.name].join('|')
}
function contentLines(content: WeeklyDraftContent): string[] {
  const lines = [`主题：${content.theme || '（空）'}`]
  for (const day of content.deterministic) lines.push(`${day.date} [${dayStateLabel(day.day_state)}/${sourceStateLabel(day.source_state)}] ${day.effective.morning_talk_topic || '—'} / ${day.effective.group_activity_theme || '—'}`)
  for (const key of outdoorSlots) lines.push(`${WEEKLY_SLOT_LABELS[key]}：${gameText(content.outdoor_game_slots[key])}`)
  lines.push(`重点区域：${content.focus_area ? focusText(content.focus_area) : '未选择'}`)
  for (const [label, value] of [['本周重点', content.weekly_columns.key_week_focus], ['环境创设', content.weekly_columns.environment_setup], ['生活习惯培养', content.weekly_columns.habit_culture], ['家园共育', content.weekly_columns.home_cooperation]] as const) lines.push(`${label}：${value || '—'}`)
  if (content.materials === null) lines.push('材料：未选择材料')
  else if (content.materials === '') lines.push('材料：材料为空')
  else {
    lines.push('材料：')
    for (const line of content.materials.split(/\r?\n/)) lines.push(line)
  }
  return lines
}

async function loadConfirmDates(snapshot: ConfirmationSnapshotV1): Promise<void> {
  const generation = ++confirmDateGeneration
  const base = weeklyFrozenSourceDates(snapshot.content)
  confirmSourceDates.value = base
  confirmDateNotice.value = ''
  const missing = new Set<string>()
  for (const key of outdoorSlots) {
    const game = snapshot.content.outdoor_game_slots[key]
    if (game?.source_kind === 'daily_plan' && !base[game.daily_plan_id]) missing.add(game.daily_plan_id)
  }
  const focus = snapshot.content.focus_area
  if (focus && focus.source_kind === 'daily_plan' && !base[focus.daily_plan_id]) missing.add(focus.daily_plan_id)
  confirmDateLoading.value = missing.size > 0
  for (const id of missing) {
    try {
      const date = await fetchWeeklySourceDate(id, snapshot)
      if (generation !== confirmDateGeneration || !alive) return
      confirmSourceDates.value = { ...confirmSourceDates.value, [id]: date }
    } catch (error) {
      if (generation !== confirmDateGeneration || !alive) return
      confirmDateNotice.value = error instanceof Error ? error.message : '来源日期暂不可核对'
    }
  }
  if (generation === confirmDateGeneration && alive) confirmDateLoading.value = false
}
function targetLines(target: ConfirmationSnapshotV1): string[] {
  return formatFrozenWeeklyTarget(target, confirmSourceDates.value)
}

function differenceText(item: Record<string, unknown>): string {
  return formatWeeklyFact({ code: String(item.code ?? ''), field_path: String(item.field_path ?? '') })
}

function weeklyFailureSection(path: string): WeeklySectionKey | null {
  const clean = path.startsWith('content.') ? path.slice('content.'.length) : path
  if (clean === 'theme' || clean.startsWith('deterministic[')) return 'overview'
  if (clean.startsWith('weekly_columns.')) return 'columns'
  if (clean.startsWith('materials')) return 'materials'
  if (clean.startsWith('focus_area')) return 'focus'
  const slot = clean.match(/^outdoor_game_slots\.(collective_1|collective_2|free_choice_1)(?:\.|$)/)
  if (slot) return slot[1] as WeeklySectionKey
  if (clean.startsWith('source_manifest') || clean.startsWith('calendar_basis')) return 'sources'
  return null
}
/** Keep the exact backend rule and its field path together with the notice. */
function setFailureLocation(failure: { details?: Record<string, unknown> } | null): void {
  const path = typeof failure?.details?.field_path === 'string'
    ? failure.details.field_path
    : ''
  const label = weeklyErrorFieldLabel(path)
  failureLocation.value = path && label
    ? { path, label, section: weeklyFailureSection(path) }
    : null
}
function locateExportFailure(path: string): void {
  exportOpen.value = false
  setFailureLocation({ details: { field_path: path } })
  notice.value = '导出前的保存未通过：请修正标出的字段后再导出。'
  void nextTick().then(() => locateFailure())
}
function focusWeeklyElement(name: string): void {
  const host = document.querySelector(`[data-d1="${name}"]`) as HTMLElement | null
  if (!host) return
  if (typeof host.scrollIntoView === 'function') host.scrollIntoView({ block: 'center' })
  const input = host.matches('input,textarea')
    ? host
    : host.querySelector('input,textarea') as HTMLElement | null
  if (input && typeof input.focus === 'function') input.focus()
}
/**
 * Explicitly move to the exact field named by a failed save/export.  This never
 * edits or discards anything: it only changes the visible section, opens the
 * existing per-section editor when the field is read-only in the overview, and
 * focuses the matching input.
 */
async function locateFailure(): Promise<void> {
  const info = failureLocation.value
  if (!info || !info.section) return
  const clean = info.path.startsWith('content.') ? info.path.slice('content.'.length) : info.path
  if (info.section === 'overview') {
    activeSection.value = 'overview'
    await nextTick()
    if (clean === 'theme') { focusWeeklyElement('weekly-theme-input'); return }
    const day = clean.match(/^deterministic\[([^\]]+)\]\.(?:effective|override)\.(morning_talk_topic|group_activity_theme)$/)
    if (day) {
      focusWeeklyElement(day[2] === 'morning_talk_topic'
        ? `weekly-day-morning-${day[1]}`
        : `weekly-day-group-${day[1]}`)
      return
    }
    document.querySelector('[data-d1="weekly-overview"]')?.scrollIntoView({ block: 'start' })
    return
  }
  activeSection.value = info.section
  await nextTick()
  if (['collective_1', 'collective_2', 'free_choice_1'].includes(info.section)) {
    // Game names are edited in the existing independent-copy section modal.
    openSectionModal(info.section)
    return
  }
  if (info.section === 'columns') {
    focusWeeklyElement('weekly-columns')
    return
  }
  if (info.section === 'focus') {
    if (clean.startsWith('materials')) {
      focusWeeklyElement('weekly-focus-materials')
      return
    }
    openSectionModal('focus')
    return
  }
  if (info.section === 'materials') {
    activeSection.value = 'focus'
    await nextTick()
    focusWeeklyElement('weekly-focus-materials')
    return
  }
  if (info.section === 'sources') {
    focusWeeklyElement('weekly-sources')
  }
}

async function saveForLeave(): Promise<SaveOutcome> {
  if (!controller) return 'unchanged'
  if (sectionDialogOpen.value) {
    notice.value = '栏目编辑弹窗尚未填回：请先确定或取消后再保存'
    return 'failed'
  }
  const current = controller
  const identity = current.identity()
  const outcome = await current.saveCurrent()
  if (controller === current && current.identity() === identity) {
    syncState()
    detail.value = current.getDetail()
    const failure = current.getLastFailure()
    notice.value = weeklySaveNotice(outcome, failure)
    setFailureLocation(outcome === 'saved' || outcome === 'unchanged' ? null : failure)
    if (!current.isDirty()) {
      clearDraftAutoSaveTimer()
      draftAutoSavePending = false
    }
  }
  return outcome
}

async function undoWeeklyEdit(): Promise<void> {
  if (!controller || props.disabled || busy.value) return
  const previous = weeklyUndoStack.pop()
  if (!previous) return
  weeklyUndoApplying = true
  try {
    controller.replaceContent(previous)
  } finally {
    weeklyUndoApplying = false
  }
  for (const slot of WEEKLY_GAME_SLOTS) {
  }
  syncState()
  scheduleDraftAutoSave()
  notice.value = '已撤销最近一次周计划编辑；继续输入或保存仍按正常版本处理'
}
function onWeeklyUndoShortcut(): void {
  void undoWeeklyEdit()
}

/**
 * Clear only the opened week's content and persist a normal new draft version./**
 * Clear only the opened week's content and persist a normal new draft version.
 * Confirmed snapshots, source history and other weeks are never deleted.
 */
async function clearCurrentWeekly(): Promise<void> {
  if (props.disabled || !controller || busy.value || unknown.value) return
  if (sectionDialogOpen.value || confirmOpen.value || historyOpen.value || exportOpen.value) return
  clearDraftAutoSaveTimer()
  edit((draft) => {
    draft.theme = ''
    for (const day of draft.deterministic) {
      // null means "follow the daily source"; an empty override is the existing
      // contract for "teacher explicitly cleared this cell".
      const cleared = day.day_state === 'teaching' ? '' : null
      day.override.morning_talk_topic = cleared
      day.override.group_activity_theme = cleared
    }
    draft.outdoor_game_slots = {
      collective_1: null,
      collective_2: null,
      free_choice_1: null,
    }
    draft.focus_area = null
    draft.weekly_columns = {
      key_week_focus: '',
      environment_setup: '',
      habit_culture: '',
      home_cooperation: '',
    }
    draft.materials = null
  })
  clearDraftAutoSaveTimer()
  await autoSaveDraft()
  if (!dirty.value) {
    notice.value = '已清空当前周计划并保存为新草稿版本；已确认版本、来源历史与其它周不变'
    setFailureLocation(null)
  }
}

/** Explicit safe exit: discard only this unsaved weekly draft, then leave. *//** Explicit safe exit: discard only this unsaved weekly draft, then leave. */
function discardAndLeave(): void {
  if (!controller || !detail.value || unknown.value || busy.value) return
  controller.replaceContent(detail.value.draft.content)
  syncState()
  notice.value = '已放弃未保存的周计划修改'
  failureLocation.value = null
  emit('back')
}

async function save(): Promise<SaveOutcome | null> {
  if (!controller || props.disabled) return null
  return saveForLeave()
}
async function queryOperation(): Promise<void> {
  const current = controller
  if (!current) return
  const identity = current.identity()
  const result = await current.queryOperation()
  if (controller !== current || current.identity() !== identity) return
  syncState()
  notice.value = result ? '已核对原提交结果' : '尚未查到结果，原始请求仍保留'
}
async function retryOriginal(): Promise<void> {
  const current = controller
  if (!current || props.disabled) return
  const identity = current.identity()
  const result = await current.retryOriginalOperation()
  if (controller !== current || current.identity() !== identity) return
  syncState()
  notice.value = result ? '原请求已提交成功' : (current.getLastFailure()?.message ?? '原请求仍未确认')
}
async function refreshPreview(): Promise<void> {
  if (!controller || props.disabled) return
  if (controller.isDirty()) {
    const saved = await save()
    if (saved !== 'saved' && saved !== 'unchanged') return
  }
  if (!controller || controller.isDirty() || controller.hasUnknown()) return
  try {
    const preview = await controller.refreshPreview()
    const meta = controller.snapshot()
    refreshPreviewData.value = preview
    refreshPreviewMeta.value = { identity: meta.identity, revision: meta.input_revision, sequence: meta.sequence }
    syncState()
  } catch (error) { notice.value = projectWeeklyError(error).message }
}
async function applyRefresh(): Promise<void> {
  if (!controller || !refreshPreviewData.value || !refreshPreviewMeta.value || props.disabled) return
  const now = controller.snapshot()
  const meta = refreshPreviewMeta.value
  if (now.identity !== meta.identity || now.input_revision !== meta.revision || now.sequence !== meta.sequence) {
    refreshPreviewData.value = null
    refreshPreviewMeta.value = null
    notice.value = '周计划内容已变化，已停止应用旧刷新预览'
    return
  }
  const outcome = await controller.refreshSources(refreshPreviewData.value)
  syncState()
  notice.value = outcome.result === 'saved' ? '已追加刷新后的目标草稿' : outcome.message ?? '刷新未完成'
  refreshPreviewData.value = null
  refreshPreviewMeta.value = null
}

function onHistoryClosed(): void {
  reissueGeneration += 1
  reissuePending.value = false
}

function openHistory(): void {
  if (props.disabled || busy.value || reissuePending.value) return
  historyOpen.value = true
}

async function beginReissue(history: WeeklyConfirmationHistory): Promise<void> {
  if (!controller || props.disabled || busy.value || reissuePending.value) return
  const current = controller
  const planId = props.planId
  const sourceId = history.confirmation.id
  const generation = ++reissueGeneration
  if (confirmOpen.value) return
  reissuePending.value = true
  try {
    const preview = await current.confirmationPreview(sourceId)
    if (
      generation !== reissueGeneration
      || !historyOpen.value
      || controller !== current
      || props.planId !== planId
    ) return
    if (preview.target.reissued_from_confirmation_id !== sourceId) {
      notice.value = '另存预览与所选历史确认不一致：已停止，请重新选择'
      return
    }
    if (!preview.target.term_name) {
      notice.value = '另存预览缺少目标学期名：已停止，请重新选择'
      return
    }
    reissueSource.value = history
    confirmPreview.value = preview
    historyOpen.value = false
    confirmNote.value = ''
    confirmOpen.value = true
    void loadConfirmDates(preview.target)
  } catch (error) {
    if (
      generation === reissueGeneration
      && controller === current
      && props.planId === planId
    ) {
      notice.value = projectWeeklyError(error).message
    }
  } finally {
    if (
      generation === reissueGeneration
      && controller === current
      && props.planId === planId
    ) {
      reissuePending.value = false
      syncState()
    }
  }
}

async function confirmTarget(): Promise<void> {
  if (busy.value || reissuePending.value) return
  if (!controller || !confirmPreview.value || props.disabled) return
  const current = controller
  const source = reissueSource.value
  const sourceId = source?.confirmation.id ?? null
  const facts = confirmPreview.value.target.facts
  const outcome = await current.confirm(confirmPreview.value, {
    ack_missing: facts.missing.length > 0,
    ack_stale: facts.stale_sources.length > 0,
    note: confirmNote.value || null,
    source_confirmation_id: sourceId,
  })
  if (controller !== current) return
  syncState()
  detail.value = current.getDetail()
  if (outcome.result !== 'saved') { notice.value = outcome.message ?? '确认未完成'; return }
  confirmOpen.value = false
  reissueSource.value = null
  if (source) {
    const targetName = confirmPreview.value.target.term_name ?? '当前学期'
    notice.value = `已从历史确认 v${source.confirmation.version} 另存为「${targetName}」版本；原历史与当前已存草稿均保留`
  } else {
    notice.value = '已确认当前稿，可导出'
  }
}

function exportHistoryConfirmation(confirmation: WeeklyConfirmationSummary): void {
  if (props.disabled) return
  exportConfirmation.value = confirmation
  historyOpen.value = false
  historyExportOpen.value = true
}

function openExport(): void {
  if (props.disabled || !controller) return
  exportOpen.value = true
}
function onAiBusy(value: boolean): void { aiBusy.value = value; syncState() }
function onAiBlocking(value: BlockingDraft | null): void { aiBlocking.value = value; syncState() }
function onAiStatus(value: { text: string; tone: 'info' | 'success' | 'warning' | 'error' } | null): void {
  clearAiStatusTimer()
  if (allAiBusy.value || allAiNotice.value) {
    aiStatus.value = null
    return
  }
  aiStatus.value = value
  if (value?.tone === 'success') {
    aiStatusTimer = setTimeout(() => {
      aiStatusTimer = null
      aiStatus.value = null
    }, 10_000)
  }
}
function onAiFocusArea(): void { requestFocusArea() }
function onExportBusy(value: boolean): void { exportBusy.value = value; syncState() }
function onSharedBusy(value: boolean): void { sharedBusy.value = value; syncState() }
function onSharedBlocking(value: BlockingDraft | null): void { sharedBlocking.value = value; syncState() }
defineExpose({ resetForContext })
</script>

<template>
  <section class="weekly-editor" data-d1="weekly-editor" @compositionstart="onCompositionStart" @compositionend="onCompositionEnd">
    <header class="topbar">
      <div class="title">
        <h2>周计划编辑</h2>
        <p v-if="detail" class="muted">
          {{ detail.plan.header.class_name }} · 第 {{ detail.plan.week_number_snapshot }} 周 ·
          {{ weekDateRange.start }} 至 {{ weekDateRange.end }} ·
          已存 v{{ detail.plan.current_draft_version }} · 已确认 v{{ detail.plan.current_confirmed_version ?? '—' }}
        </p>
        <div v-if="detail" class="week-nav" data-d1="weekly-week-nav">
          <el-button
            size="small"
            data-d1="weekly-previous-week"
            :disabled="disabled || loading || busy || !previousWeekAnchor"
            @click="navigateAdjacentWeek(-7)"
          >
            上一周
          </el-button>
          <span class="muted" data-d1="weekly-week-range">{{ weekDateRange.start }} 至 {{ weekDateRange.end }}</span>
          <el-button
            size="small"
            data-d1="weekly-next-week"
            :disabled="disabled || loading || busy || !nextWeekAnchor"
            @click="navigateAdjacentWeek(7)"
          >
            下一周
          </el-button>
        </div>
      </div>
      <p class="muted topbar-hint">本页操作在右侧；保存后仍可继续修改并再次保存。</p>
    </header>
    <el-alert v-if="loading" title="正在读取周计划" type="info" :closable="false" />
    <el-alert v-if="loadError" :title="loadError" type="error" :closable="false" />
    <el-alert
      v-if="notice"
      :title="notice"
      :type="failureLocation && notice.startsWith('保存失败') ? 'error' : 'warning'"
      :closable="false"
    >
      <el-button
        v-if="failureLocation && (notice.startsWith('保存失败') || notice.startsWith('导出前的保存未通过'))"
        size="small"
        text
        type="primary"
        data-d1="weekly-locate-failure"
        @click="locateFailure"
      >
        定位到{{ failureLocation.label }}
      </el-button>
    </el-alert>
    <el-alert v-if="blocking" :title="blocking.message" type="warning" :closable="false" />
    <el-alert
      v-if="aiStatus"
      :title="aiStatus.text"
      :type="aiStatus.tone"
      :closable="false"
      data-d1="weekly-ai-page-status"
    />
    <el-alert
      v-if="allAiNotice"
      :title="allAiNotice"
      :type="allAiNoticeTone"
      :closable="false"
      data-d1="weekly-ai-all-status"
    />
    <el-alert v-if="unknown" title="提交结果未确认。原始请求已保留；请先只读核对，或明确再次提交同一请求。" type="warning" :closable="false" />
    <div v-if="unknown" class="actions">
      <el-button :disabled="disabled" @click="queryOperation">核对原提交</el-button>
      <el-button :disabled="disabled" @click="retryOriginal">明确再次提交原请求</el-button>
    </div>
    <div v-if="dirty && !busy && !unknown" class="actions">
      <el-popconfirm
        title="放弃尚未保存的周计划修改并返回？已保存草稿、确认历史和来源不会被删除。"
        confirm-button-text="放弃并返回"
        cancel-button-text="留在本页"
        @confirm="discardAndLeave"
      >
        <template #reference>
          <el-button size="small" plain data-d1="weekly-discard-leave">安全离开（放弃未保存修改）</el-button>
        </template>
      </el-popconfirm>
    </div>
    <el-alert v-if="factsPending" title="事实/来源候选待只读核对；当前稿版本已保存，但旧事实不再显示为实时" type="warning" :closable="false" />
    <el-alert v-if="factsStale" title="服务器最新版本已变化；保留当前回执与输入，请另行核对，不自动替换" type="warning" :closable="false" />
    <el-alert v-if="!weeklyHost?.save_weekly_export && !weeklyHost?.get_weekly_export_result"
      title="原生周导出尚未就绪；查看、编辑和确认仍可正常使用" type="info" :closable="false" />

    <template v-if="detail && content">
      <div
        class="weekly-workspace"
        :class="{ 'weekly-workspace-teleported': !!navigationTarget }"
      >
        <Teleport
          :to="navigationTarget || 'body'"
          :disabled="!navigationTarget"
        >
        <nav
          class="section-nav"
          :class="{ 'section-nav-in-rail': !!navigationTarget }"
          data-d1="weekly-sections"
          aria-label="周计划栏目"
        >
          <button
            v-for="section in weeklySectionNav"
            :key="section.key"
            type="button"
            class="section-button"
            :class="{ selected: activeSection === section.key }"
            :aria-current="activeSection === section.key ? 'true' : undefined"
            :data-d1="`weekly-section-${section.key}`"
            :disabled="disabled || sectionDialogOpen"
            @click="selectSection(section.key)"
          >
            <span class="section-label">{{ section.label }}</span>
            <span class="section-badge">{{ section.badge }}</span>
          </button>
        </nav>
        </Teleport>
        <article
          class="section-pane"
          data-d1="weekly-section-pane"
          :aria-label="activeSectionInfo.label"
          tabindex="-1"
        >
          <header class="pane-head">
            <div>
              <h3>{{ activeSectionInfo.label }}</h3>
            </div>
            <div class="pane-head-actions">
              <el-button
                v-if="activeSection === 'sources'"
                size="small"
                data-d1="weekly-sources-back"
                :disabled="disabled"
                @click="selectSection('overview')"
              >
                返回总览
              </el-button>
              <el-button
                v-if="activeSectionEditable && activeSection !== 'overview'"
                type="primary"
                plain
                size="small"
                data-d1="weekly-section-edit"
                :disabled="disabled || busy"
                @click="openSectionModal(activeSection, $event)"
              >
                编辑本栏
              </el-button>
            </div>
          </header>

          <div v-if="activeSection === 'overview'" class="pane-body" data-d1="weekly-overview">
            <div class="read-block">
              <h4>主题</h4>
              <el-input
                v-if="!disabled"
                :model-value="content.theme"
                data-d1="weekly-theme-input"
                placeholder="填写本周主题"
                @input="updateThemeValue"
              />
              <p v-else class="read-text" data-d1="weekly-theme">{{ weeklyDisplay(content.theme) }}</p>
            </div>

            <div class="read-block">
              <h4>每日活动</h4>
              <p class="muted">教学日可直接修改晨间谈话和集体活动；修改保留为本周覆盖，未修改项继续跟随本人日计划。</p>
              <div class="day-table" data-d1="weekly-daily-table">
                <div v-for="(day, index) in content.deterministic" :key="day.date" class="day-table-row">
                  <span class="day-table-date">{{ day.date }} · {{ dayStateLabel(day.day_state) }}</span>
                  <span class="day-table-cell">
                    <template v-if="!disabled && day.day_state === 'teaching'">
                      <el-input
                        :model-value="dailyCellValue(day, 'morning_talk_topic')"
                        size="small"
                        :data-d1="`weekly-day-morning-${day.date}`"
                        placeholder="晨间谈话"
                        @input="(value: string) => updateDayValue(index, 'morning_talk_topic', value)"
                      />
                      <span v-if="dailyCellOverridden(day, 'morning_talk_topic')" class="state">
                        {{ dailyCellStateLabel(day, 'morning_talk_topic') }}
                        <el-button text size="small" :data-d1="`weekly-day-morning-follow-${day.date}`" @click="followDayValue(index, 'morning_talk_topic')">跟随日计划</el-button>
                      </span>
                      <el-button
                        v-if="!dailyCellValue(day, 'morning_talk_topic').trim() && day.override.morning_talk_topic === null && (day.source || dailyCellValue(day, 'group_activity_theme').trim())"
                        text
                        size="small"
                        :data-d1="`weekly-morning-talk-${day.date}`"
                        :disabled="disabled || busy || morningTalkBusy"
                        @click="startMorningTalk(day)"
                      >
                        按活动生成
                      </el-button>
                    </template>
                    <template v-else>
                      <span class="read-text" :title="dailyCellValue(day, 'morning_talk_topic')">{{ weeklySummary(dailyCellValue(day, 'morning_talk_topic'), 30) }}</span>
                      <span v-if="dailyCellOverridden(day, 'morning_talk_topic')" class="state">{{ dailyCellStateLabel(day, 'morning_talk_topic') }}</span>
                    </template>
                  </span>
                  <span class="day-table-cell">
                    <template v-if="!disabled && day.day_state === 'teaching'">
                      <el-input
                        :model-value="projectedGroupTitle(day, dailyCellValue(day, 'group_activity_theme'))"
                        size="small"
                        :data-d1="`weekly-day-group-${day.date}`"
                        placeholder="集体活动"
                        @input="(value: string) => updateDayValue(index, 'group_activity_theme', value)"
                      />
                      <span v-if="dailyCellOverridden(day, 'group_activity_theme')" class="state">
                        {{ dailyCellStateLabel(day, 'group_activity_theme') }}
                        <el-button text size="small" :data-d1="`weekly-day-group-follow-${day.date}`" @click="followDayValue(index, 'group_activity_theme')">跟随日计划</el-button>
                      </span>
                    </template>
                    <template v-else>
                      <span class="read-text" :title="dailyCellValue(day, 'group_activity_theme')">{{ weeklySummary(dailyCellValue(day, 'group_activity_theme'), 30) }}</span>
                      <span v-if="dailyCellOverridden(day, 'group_activity_theme')" class="state">{{ dailyCellStateLabel(day, 'group_activity_theme') }}</span>
                    </template>
                  </span>
                  <span v-if="day.source" class="day-table-source">
                    <span class="source-line" data-d1="weekly-daily-source" :title="dailySourceDetail(day)">{{ dailySourceLabel(day) }}</span>
                    <el-button text size="small" data-d1="weekly-daily-source-check" :disabled="disabled || busy" @click="openSources">核对</el-button>
                  </span>
                  <span v-else class="day-table-source muted">无本人日计划</span>
                </div>
              </div>
            </div>

            <div class="framework-grid" data-d1="weekly-framework">
              <section class="framework-block" data-d1="weekly-framework-games">
                <div class="card-head">
                  <h4>周游戏与重点区域</h4>
                  <div class="actions">
                    <el-button
                      type="primary"
                      size="small"
                      data-d1="weekly-overview-import-block"
                      :disabled="disabled || busy || (!overviewImportPlan.games.length && !overviewImportPlan.focus)"
                      @click="importOverviewSources"
                    >
                      一键带入可用来源
                    </el-button>
                  </div>
                </div>
                <div v-for="slot in WEEKLY_GAME_SLOTS" :key="slot" class="framework-row">
                  <span class="framework-label">{{ WEEKLY_SLOT_LABELS[slot] }}</span>
                  <span class="framework-value" :title="frameworkGameSummary(slot)">{{ frameworkGameSummary(slot) }}</span>
                  <span class="framework-actions">
                    <el-button
                      v-if="overviewSlotCandidate(slot)"
                      text
                      size="small"
                      :disabled="disabled || busy"
                      :data-d1="`weekly-overview-import-${slot}`"
                      @click="importGameCandidate(slot, overviewSlotCandidate(slot)!)"
                    >
                      带入来源
                    </el-button>
                    <el-button text size="small" :disabled="disabled || busy" @click="openSectionModal(slot, $event)">编辑</el-button>
                  </span>
                </div>
                <div class="framework-row">
                  <span class="framework-label">重点区域</span>
                  <span class="framework-value" :title="frameworkFocusSummary()">{{ frameworkFocusSummary() }}</span>
                  <span class="framework-actions">
                    <el-button
                      v-if="overviewFocusCandidate()"
                      text
                      size="small"
                      :disabled="disabled || busy"
                      data-d1="weekly-overview-import-focus"
                      @click="importFocusCandidate(overviewFocusCandidate()!)"
                    >
                      带入来源
                    </el-button>
                    <el-button text size="small" :disabled="disabled || busy" @click="openSectionModal('focus', $event)">编辑</el-button>
                  </span>
                </div>
                <section class="framework-materials" data-d1="weekly-framework-materials">
                  <div class="card-head">
                    <h4>材料准备</h4>
                    <div class="actions">
                      <el-button
                        type="primary"
                        size="small"
                        data-d1="weekly-ai-materials-overview"
                        :disabled="disabled || busy || !aiPanel"
                        @click="startAi('materials')"
                      >
                        AI 生成
                      </el-button>
                      <el-button text size="small" :disabled="disabled" @click="requestFocusArea">在重点区域查看</el-button>
                    </div>
                  </div>
                  <p class="framework-value" :title="materialsSummary()">{{ materialsSummary() }}</p>
                </section>
              </section>

              <section class="framework-block" data-d1="weekly-framework-columns">
                <div class="card-head">
                  <h4>本周栏目</h4>
                  <div class="actions">
                    <el-button
                      type="primary"
                      size="small"
                      data-d1="weekly-ai-columns"
                      :disabled="disabled || busy || !aiPanel"
                      @click="startAllColumnsAi"
                    >
                      AI 生成
                    </el-button>
                    <el-button text size="small" :disabled="disabled || busy" @click="openSectionModal('columns', $event)">编辑</el-button>
                  </div>
                </div>
                <div v-for="key in WEEKLY_COLUMN_KEYS" :key="key" class="framework-row">
                  <span class="framework-label">{{ WEEKLY_COLUMN_LABELS[key] }}</span>
                  <span class="framework-value" :title="columnSummary(key)">{{ columnSummary(key) }}</span>
                </div>
              </section>

            </div>
          </div>

          <div v-else-if="activeGameSlot" class="pane-body" :data-d1="`weekly-game-${activeGameSlot}`">
            <p class="source-line" data-d1="weekly-game-source" :title="activeGame ? gameSourceDetail(activeGame) : undefined">
              来源：{{ activeGame ? gameSourceLabel(activeGame) : '未选择' }}
              <el-button v-if="gameHasDailySource(activeGameSlot)" data-d1="weekly-game-source-check" text size="small" :disabled="disabled || busy" @click="openSources">核对来源</el-button>
            </p>
            <div class="card-head">
              <h4>本栏游戏</h4>
              <div class="actions">
                <el-button
                  type="primary"
                  size="small"
                  :data-d1="`weekly-ai-game-${activeGameSlot}`"
                  :disabled="disabled || busy || !aiPanel"
                  @click="startScopedGame(activeGameSlot)"
                >
                  AI 生成
                </el-button>
                <el-button
                  v-if="!activeGame"
                  size="small"
                  :disabled="disabled || busy"
                  :data-d1="`weekly-manual-game-${activeGameSlot}`"
                  @click="startManualGameInline(activeGameSlot)"
                >
                  手工填写
                </el-button>
                <el-button
                  v-if="activeGame"
                  size="small"
                  type="danger"
                  plain
                  :disabled="disabled || busy"
                  :data-d1="`weekly-clear-game-${activeGameSlot}`"
                  @click="clearSlot(activeGameSlot)"
                >
                  清空本栏
                </el-button>
              </div>
            </div>
            <p v-if="activeGame" class="muted">直接修改下列文字会保留原来源，自动保存为新草稿版本；来源历史不变。</p>
            <div v-if="activeGame" class="inline-weekly-fields" :data-d1="`weekly-game-fields-${activeGameSlot}`">
              <div v-for="field in GAME_DIRECTION_FIELDS" :key="field.key" class="field">
                <label>{{ field.label }}</label>
                <el-input
                  v-if="field.key === 'name'"
                  :model-value="String((activeGame as unknown as Record<string, unknown>)[field.key] ?? '')"
                  :disabled="disabled || busy"
                  :data-d1="`weekly-game-input-${field.key}`"
                  @input="(value: string) => updateGameField(activeGameSlot!, field.key, value)"
                />
                <el-input
                  v-else
                  type="textarea"
                  :rows="3"
                  :model-value="String((activeGame as unknown as Record<string, unknown>)[field.key] ?? '')"
                  :disabled="disabled || busy"
                  :data-d1="`weekly-game-input-${field.key}`"
                  @input="(value: string) => updateGameField(activeGameSlot!, field.key, value)"
                />
                <el-button
                  v-if="activeGame.source_kind !== 'daily_plan' && String((activeGame as unknown as Record<string, unknown>)[field.key] ?? '').trim()"
                  text
                  size="small"
                  :data-d1="`weekly-current-directional-${field.key}`"
                  :disabled="disabled || busy"
                  @click="openGameFieldDirectional(field.key, field.label)"
                >
                  定向修改
                </el-button>
              </div>
            </div>
            <p v-else class="muted">未选择本栏游戏。可从下列日来源带入，或手工填写。</p>
            <div v-if="inlineGameCandidates(activeGameSlot).length" class="candidate-list" data-d1="weekly-inline-game-candidates">
              <p class="muted">本周本人日计划中的可带入来源（按日期排序，已排除重名）：</p>
              <div v-for="candidate in inlineGameCandidates(activeGameSlot)" :key="candidateKey(candidate)" class="candidate">
                <span>{{ candidateText(candidate) }}</span>
                <el-button size="small" :disabled="disabled || busy" @click="importGameCandidate(activeGameSlot!, candidate)">带入本栏</el-button>
              </div>
            </div>
            <p v-else class="muted">本周本人日计划暂无该栏可带入来源。</p>
          </div>

          <div v-else-if="activeSection === 'focus'" ref="focusCard" class="pane-body focus-anchor" data-d1="weekly-focus" tabindex="-1">
            <p v-if="!content.focus_area" class="muted">未选择重点区域。可从下列日来源带入，或使用 AI 生成。</p>
            <template v-else>
              <p class="source-line" data-d1="weekly-focus-source" :title="focusSourceDetail(content.focus_area)">
                来源：{{ focusSourceLabel(content.focus_area) }}
                <el-button v-if="focusHasDailySource()" data-d1="weekly-focus-source-check" text size="small" :disabled="disabled || busy" @click="openSources">核对来源</el-button>
              </p>
              <p class="muted">直接修改下列文字会保留原来源，自动保存为新草稿版本；来源历史不变。</p>
              <div class="inline-weekly-fields" data-d1="weekly-focus-fields">
                <div class="field">
                  <label>场景</label>
                  <el-select
                    :model-value="content.focus_area.context_kind"
                    :disabled="disabled || busy"
                    data-d1="weekly-focus-input-context"
                    @change="(value: string) => updateFocusValue('context_kind', value)"
                  >
                    <el-option label="室内区域" value="area" />
                    <el-option label="户外" value="outdoor" />
                    <el-option label="专用室" value="special_room" />
                  </el-select>
                </div>
                <div class="field">
                  <label>区域名称</label>
                  <el-input
                    :model-value="content.focus_area.area ?? ''"
                    :disabled="disabled || busy"
                    data-d1="weekly-focus-input-area"
                    @input="(value: string) => updateFocusValue('area', value)"
                  />
                </div>
                <div v-for="field in FOCUS_DIRECTION_FIELDS" :key="field.key" class="field">
                  <label>{{ field.label }}</label>
                  <el-input
                    :model-value="String((content.focus_area as unknown as Record<string, unknown>)[field.key] ?? '')"
                    :disabled="disabled || busy"
                    :data-d1="`weekly-focus-input-${field.key}`"
                    @input="(value: string) => updateFocusValue(field.key as 'name' | 'objectives' | 'guidance' | 'support_strategy', value)"
                  />
                  <el-button
                    v-if="content.focus_area.source_kind !== 'daily_plan' && String((content.focus_area as unknown as Record<string, unknown>)[field.key] ?? '').trim()"
                    text
                    size="small"
                    :data-d1="`weekly-current-directional-focus-${field.key}`"
                    :disabled="disabled || busy"
                    @click="openFocusFieldDirectional(field.key, field.label)"
                  >
                    定向修改
                  </el-button>
                </div>
              </div>
              <div class="actions">
                <el-button size="small" type="danger" plain :disabled="disabled || busy" data-d1="weekly-clear-focus" @click="clearFocus">清空重点区域</el-button>
              </div>
            </template>
            <div v-if="focusCandidates().length" class="candidate-list" data-d1="weekly-inline-focus-candidates">
              <p class="muted">本周本人日计划中的可带入重点区域来源（按日期排序）：</p>
              <div v-for="candidate in focusCandidates()" :key="candidateKey(candidate)" class="candidate">
                <span>{{ candidateText(candidate) }}</span>
                <el-button size="small" :disabled="disabled || busy" @click="importFocusCandidate(candidate)">带入重点区域</el-button>
              </div>
            </div>
            <div class="card-head">
              <h4>重点区域</h4>
              <el-button
                type="primary"
                size="small"
                data-d1="weekly-ai-focus-area"
                :disabled="disabled || busy || !aiPanel"
                @click="startScopedGame('focus_area')"
              >
                AI 生成
              </el-button>
            </div>

            <section class="focus-materials" data-d1="weekly-focus-materials">
              <div class="card-head">
                <h4>材料准备</h4>
                <div class="actions">
                  <el-button
                    type="primary"
                    size="small"
                    data-d1="weekly-ai-materials"
                    aria-label="AI 生成材料"
                    title="AI 生成材料"
                    :disabled="disabled || busy || !aiPanel"
                    @click="startAi('materials')"
                  >
                    AI 生成
                  </el-button>
                  <el-button
                    v-if="materialEditable"
                    size="small"
                    :disabled="disabled || busy"
                    @click="openSectionModal('materials', $event)"
                  >
                    编辑材料
                  </el-button>
                </div>
              </div>
              <p v-if="!materialEditable" class="muted">尚无已采用材料候选；生成并采用后可编辑或清空。</p>
              <template v-else>
                <p v-if="content.materials === null" class="muted">未选择材料；填写文字后自动保存。</p>
                <p v-else-if="content.materials === ''" class="muted">材料为空（已明确采用空材料）；填写文字后自动保存。</p>
                <el-input
                  type="textarea"
                  :rows="8"
                  :model-value="content.materials ?? ''"
                  :disabled="disabled || busy"
                  data-d1="weekly-materials-input"
                  @input="updateMaterialsInline"
                />
                <div class="actions">
                  <el-button size="small" :disabled="disabled || busy" @click="saveMaterials">立即保存材料</el-button>
                </div>
              </template>
              <pre v-if="!materialEditable && content.materials" class="read-text read-pre" data-d1="weekly-materials-text">{{ content.materials }}</pre>
              <el-button
                v-if="materialEditable && (content.materials ?? '').trim()"
                text
                size="small"
                data-d1="weekly-current-directional-materials"
                :disabled="disabled || busy"
                @click="openCurrentDirectional('materials.text', '材料准备', content.materials ?? '')"
              >
                定向修改材料正文
              </el-button>
              <p v-if="materialNotice" class="muted">{{ materialNotice }}</p>
            </section>
          </div>

          <div v-else-if="activeSection === 'columns'" class="pane-body" data-d1="weekly-columns">
            <p class="muted" data-d1="weekly-columns-unconfirmed">
              <template v-if="detail?.plan.current_confirmed_version">
                当前草稿 v{{ detail.plan.current_draft_version }} 尚未确认；已确认 v{{ detail.plan.current_confirmed_version }} 可导出，保存只更新草稿，不改动已确认版本。
              </template>
              <template v-else>
                当前草稿尚未确认：保存只更新本周草稿；确认后才生成可导出的确认版本。
              </template>
              「尚未确认」不等于 AI 候选未采用，四个栏目仍可直接修改和保存。
            </p>
            <div v-for="key in WEEKLY_COLUMN_KEYS" :key="key" class="column-block" :data-d1="`weekly-column-${key}`">
              <div class="card-head">
                <h4>{{ WEEKLY_COLUMN_LABELS[key] }}</h4>
                <div class="actions">
                  <el-button
                    type="primary"
                    size="small"
                    :data-d1="`weekly-ai-column-${key}`"
                    :disabled="disabled || busy || !aiPanel"
                    @click="startColumnAi(key)"
                  >
                    AI 生成
                  </el-button>
                  <el-button text size="small" :disabled="disabled || busy" @click="openSectionModal('columns', $event)">编辑</el-button>
                </div>
              </div>
              <el-input
                type="textarea"
                :rows="3"
                :model-value="content.weekly_columns[key]"
                :disabled="disabled || busy"
                :data-d1="`weekly-column-input-${key}`"
                @input="(value: string) => updateColumn(key, value)"
              />
              <el-button
                v-if="content.weekly_columns[key].trim()"
                text
                size="small"
                :data-d1="`weekly-current-directional-${key}`"
                :disabled="disabled || busy"
                @click="openCurrentDirectional(`column.${key}`, WEEKLY_COLUMN_LABELS[key], content.weekly_columns[key])"
              >
                定向修改当前正文
              </el-button>
            </div>
          </div>

          <div v-else-if="activeSection === 'sources'" class="pane-body" data-d1="weekly-sources">
            <div class="card-head">
              <h4>来源核对</h4>
              <el-button size="small" :disabled="disabled || busy" @click="refreshPreview">刷新来源预览</el-button>
            </div>
            <p class="muted">刷新只生成预览；应用后写入当前草稿，保存仍由您点“保存”。</p>
            <el-card v-if="overviewMissingLabel(facts.missing.length) || overviewStaleLabel(facts.stale_sources.length)" shadow="never" class="block">
              <h3>缺项与来源变化</h3>
              <p v-if="overviewMissingLabel(facts.missing.length)">{{ overviewMissingLabel(facts.missing.length) }}</p>
              <p v-if="overviewStaleLabel(facts.stale_sources.length)">{{ overviewStaleLabel(facts.stale_sources.length) }}</p>
            </el-card>
            <el-card v-if="refreshPreviewData" shadow="never" class="block">
              <h3>来源刷新预览</h3>
              <p>目标草稿 v{{ refreshPreviewData.target_draft_version }} · 预览 token 已绑定</p>
              <ul><li v-for="(item, index) in refreshPreviewData.differences" :key="index">{{ differenceText(item) }}</li></ul>
              <ul><li v-for="line in contentLines(refreshPreviewData.content)" :key="line">{{ line }}</li></ul>
              <p v-for="fact in refreshPreviewData.facts.missing" :key="'rm' + fact.code + fact.field_path">缺项：{{ formatWeeklyFact(fact) }}</p>
              <p v-for="fact in refreshPreviewData.facts.stale_sources" :key="'rs' + fact.code + fact.field_path">来源变化：{{ formatWeeklyFact(fact) }}</p>
              <p v-if="refreshPreviewData.preserved.length">原来源暂不可用，已保留既有内容：{{ refreshPreviewData.preserved.length }} 项</p>
              <el-button type="primary" :disabled="disabled || busy" @click="applyRefresh">应用刷新到目标草稿</el-button>
              <el-button :disabled="disabled" @click="refreshPreviewData = null">取消刷新预览</el-button>
            </el-card>
          </div>

          <div v-show="activeSection === 'ai'" class="pane-body" data-d1="weekly-ai-pane">
            <p class="muted" data-d1="weekly-confirmation-meaning">
              「尚未确认」指本周草稿还没有生成可导出的确认版本；AI 候选是否采用，以候选预览和任务状态为准。
            </p>
            <section class="tasks-history" data-d1="weekly-tasks-history">
              <div class="card-head">
                <h4>版本历史（已确认快照）</h4>
                <el-button
                  size="small"
                  data-d1="weekly-tasks-history-open"
                  :disabled="disabled || busy || reissuePending"
                  @click="openHistory"
                >
                  打开已确认版本
                </el-button>
              </div>
              <p class="muted">
                每次确认另存都会保留完整只读快照；可查看、导出旧确认，或另存为当前学期名版本。
                当前已确认 v{{ detail.plan.current_confirmed_version ?? '—' }}。
              </p>
            </section>
            <WeeklyAiPanel
              ref="aiPanel"
              v-if="controller"
              v-model:selected-columns="selectedAiColumns"
              :controller="controller"
              :plan-id="planId"
              :detail="detail"
              :focus-selected="focusSelected"
              :disabled="disabled || loading"
              :profile-epoch="profileEpoch"
              :session-epoch="sessionEpoch"
              @busy="onAiBusy"
              @blocking="onAiBlocking"
              @status="onAiStatus"
              @focus-area="onAiFocusArea"
              @show-candidates="showWeeklyAiCandidates"
            />
          </div>
        </article>
        <aside class="operations-rail" data-d1="weekly-operations-rail" aria-label="周计划操作">
          <div class="rail-card">
            <h3>保存与导出</h3>
            <el-button type="primary" data-d1="weekly-save" :disabled="disabled || busy" @click="save">保存</el-button>
            <el-button data-d1="weekly-export" :disabled="disabled || busy || !controller" @click="openExport">导出</el-button>
          </div>
          <div class="rail-card">
            <h3>返回</h3>
            <el-button data-d1="weekly-back" :disabled="disabled" @click="emit('back')">返回</el-button>
            <el-button
              data-d1="weekly-shared-open"
              :disabled="disabled || loading || !detail"
              @click="sharedOpen = true"
            >
              查看共享周计划
            </el-button>
          </div>
          <div class="rail-card">
            <h3>一键补齐</h3>
            <p class="muted">
              只补齐空白的户外游戏、晨谈、本周栏目和材料；已有内容与手工文字不覆盖，不会自动确认版本。
            </p>
            <el-button
              type="primary"
              plain
              data-d1="weekly-ai-all"
              :disabled="disabled || busy || !controller || !aiPanel"
              @click="openGenerateAll"
            >
              一键生成所有空白内容
            </el-button>
            <p v-if="missingAiSummary.total" class="muted" data-d1="weekly-ai-all-summary">
              待补齐：{{ missingAiSummary.lines.join('；') }}
            </p>
            <p v-else class="muted" data-d1="weekly-ai-all-summary">
              当前没有可补齐的空白项
            </p>
          </div>
          <div class="rail-card">
            <h3>清空</h3>
            <p class="muted">只清空本周草稿；已确认版本、来源历史与其它周保留。</p>
            <el-popconfirm
              title="清空当前这份周计划的全部正文并保存为新草稿版本？已确认版本、来源历史与其它周不会删除。"
              confirm-button-text="清空并保存"
              cancel-button-text="取消"
              width="320"
              @confirm="clearCurrentWeekly"
            >
              <template #reference>
                <el-button type="danger" plain :disabled="disabled || busy" data-d1="weekly-clear-current">清空当前周计划</el-button>
              </template>
            </el-popconfirm>
          </div>
        </aside>
      </div>

      <div v-if="busy" class="muted">正在处理保存/刷新/AI/确认/导出；仍可继续编辑表单。</div>
    </template>

    <el-dialog
      :model-value="allAiConfirmOpen"
      title="一键补齐空白内容"
      width="560px"
      :close-on-click-modal="false"
      data-d1="weekly-ai-all-dialog"
      @update:model-value="(value: boolean) => { if (!value) allAiConfirmOpen = false }"
    >
      <p>
        将按顺序为下列空白项发起 AI 生成，已有内容保持不变；完成后只写入当前草稿，不会自动确认版本。
      </p>
      <ul data-d1="weekly-ai-all-dialog-lines">
        <li v-for="line in missingAiSummary.lines" :key="line">{{ line }}</li>
      </ul>
      <p class="muted">
        若任一请求结果不明或失败，会停止后续步骤并保留原请求，不会自动重发。
      </p>
      <template #footer>
        <el-button :disabled="allAiBusy" @click="allAiConfirmOpen = false">取消</el-button>
        <el-button type="primary" :disabled="allAiBusy" data-d1="weekly-ai-all-confirm" @click="confirmGenerateAll">
          确认补齐
        </el-button>
      </template>
    </el-dialog>

    <el-dialog
      :model-value="sectionDialogOpen"
      :title="sectionModalTitle"
      width="820px"
      :close-on-click-modal="false"
      data-d1="weekly-section-dialog"
      @update:model-value="(value: boolean) => { if (!value) cancelSectionModal() }"
    >
      <div
        data-d1="weekly-section-compose"
        @compositionstart.stop="onSectionCompositionStart"
        @compositionend.stop="onSectionCompositionEnd"
      >
      <template v-if="sectionModal">
        <p class="muted" data-d1="weekly-section-identity">
          正在编辑：{{ weeklySectionInfo(sectionModal.key).label }} · 草稿 v{{ sectionModal.revision }}
        </p>
        <p v-if="sectionModalDirty" class="muted" data-d1="weekly-section-pending">
          弹窗内容尚未填回草稿；离开前请先填回或取消。
        </p>
        <el-alert
          v-if="sectionConflict"
          type="warning"
          :closable="false"
          title="本栏内容在弹窗打开后有了新的 AI 结果或保存"
          data-d1="weekly-section-conflict"
        >
          再次点击“仍然填回”会用弹窗内容覆盖当前本栏；取消则保持当前草稿不变。
        </el-alert>

        <template v-if="sectionModal.key === 'overview'">
          <el-form label-width="90px" @submit.prevent>
            <el-form-item label="主题">
              <el-input v-model="sectionModal.overview.theme" :disabled="disabled" data-d1="weekly-section-theme" />
            </el-form-item>
          </el-form>
          <div v-for="(day, index) in sectionModal.overview.days" :key="day.date" class="day-row">
            <h5>{{ day.date }}</h5>
            <p class="muted">{{ day.follow_morning ? '晨谈跟随日计划' : (day.morning === '' ? '晨谈已明确清空' : '晨谈已明确覆盖') }}</p>
            <el-input
              :model-value="day.morning"
              :disabled="disabled"
              placeholder="晨谈最终格；输入即覆盖日计划"
              :data-d1="`weekly-section-morning-${index}`"
              @update:model-value="(value: string) => setDailyValue(index, 'morning', value)"
            />
            <el-button v-if="!day.follow_morning" text :disabled="disabled" @click="setDailyFollow(index, 'morning')">恢复跟随日计划</el-button>
            <p class="muted">{{ day.follow_group ? '集体活动跟随日计划' : (day.group === '' ? '集体活动已明确清空' : '集体活动已明确覆盖') }}</p>
            <el-input
              :model-value="day.group"
              :disabled="disabled"
              placeholder="集体活动最终格；输入即覆盖日计划"
              :data-d1="`weekly-section-group-${index}`"
              @update:model-value="(value: string) => setDailyValue(index, 'group', value)"
            />
            <el-button v-if="!day.follow_group" text :disabled="disabled" @click="setDailyFollow(index, 'group')">恢复跟随日计划</el-button>
          </div>
        </template>

        <template v-else-if="sectionModal.key === 'collective_1' || sectionModal.key === 'collective_2' || sectionModal.key === 'free_choice_1'">
          <p class="muted">
            当前：{{ sectionModal.game.mode === 'keep' ? '保持现有选择' : sectionModal.game.mode === 'clear' ? '将清空本项' : sectionModal.game.mode === 'manual' ? '手工填写' : '采用所选来源' }}
          </p>
          <div class="actions">
            <el-button size="small" :disabled="disabled" @click="setSectionGameMode('keep')">保持现有选择</el-button>
            <el-button size="small" :disabled="disabled" @click="setSectionGameMode('clear')">清空本项</el-button>
            <el-button size="small" :disabled="disabled" @click="useExistingManualGame">手工填写</el-button>
          </div>
          <dl v-if="content?.outdoor_game_slots[sectionModal.game.slot]" class="read-grid read-grid-wide" data-d1="weekly-section-game-current">
            <div v-for="row in weeklyGameRows(content?.outdoor_game_slots[sectionModal.game.slot] ?? null)" :key="row.label">
              <dt>{{ row.label }}</dt><dd class="read-text">{{ row.value }}</dd>
            </div>
          </dl>
          <p v-if="content?.outdoor_game_slots[sectionModal.game.slot]" class="muted">当前来源：{{ gameSourceLabel(content.outdoor_game_slots[sectionModal.game.slot]!) }}</p>
          <p class="muted">来源候选：</p>
          <div v-for="candidate in candidatesFor(sectionModal.game.slot)" :key="candidateKey(candidate)" class="candidate">
            <span>{{ candidateText(candidate) }}</span>
            <el-button size="small" :disabled="disabled || !candidateGame(candidate)" @click="chooseSectionGame(candidate)">采用此来源</el-button>
          </div>
          <p v-if="!candidatesFor(sectionModal.game.slot).length" class="muted">本周本人日计划暂无该类游戏候选；可手工填写或另行生成 AI 候选。</p>
          <div v-if="sectionModal.game.mode === 'manual'" class="manual-fields">
            <el-input v-model="sectionModal.game.manual.name" :disabled="disabled" placeholder="名称" data-d1="weekly-section-game-name" />
            <el-input v-model="sectionModal.game.manual.shared_objectives" :disabled="disabled" type="textarea" :rows="2" placeholder="共同目标" data-d1="weekly-section-game-objectives" />
            <el-input v-model="sectionModal.game.manual.guidance_points" :disabled="disabled" type="textarea" :rows="2" placeholder="指导要点" data-d1="weekly-section-game-guidance" />
            <el-input v-model="sectionModal.game.manual.focus_guidance" :disabled="disabled" type="textarea" :rows="2" placeholder="重点指导" data-d1="weekly-section-game-focus" />
          </div>
        </template>

        <template v-else-if="sectionModal.key === 'focus'">
          <p class="muted">当前：{{ sectionModal.focusArea.mode === 'keep' ? '保持现有重点区域' : sectionModal.focusArea.mode === 'clear' ? '将清空重点区域' : '采用所选来源' }}</p>
          <div class="actions">
            <el-button size="small" :disabled="disabled" @click="sectionModal.focusArea.mode = 'keep'">保持现有</el-button>
            <el-button size="small" :disabled="disabled" @click="sectionModal.focusArea.mode = 'clear'">清空重点区域</el-button>
          </div>
          <dl v-if="content?.focus_area" class="read-grid read-grid-wide">
            <div v-for="row in weeklyFocusRows(content?.focus_area ?? null)" :key="row.label">
              <dt>{{ row.label }}</dt><dd class="read-text">{{ row.value }}</dd>
            </div>
          </dl>
          <p v-if="content?.focus_area" class="muted">当前来源：{{ focusSourceLabel(content.focus_area) }}</p>
          <p class="muted">来源候选：</p>
          <div v-for="candidate in focusCandidates()" :key="candidateKey(candidate)" class="candidate">
            <span>{{ candidateText(candidate) }}</span>
            <el-button size="small" :disabled="disabled" @click="chooseSectionFocus(candidate)">采用此重点区域</el-button>
          </div>
          <p v-if="!focusCandidates().length" class="muted">暂无重点区域来源；请先保存对应日计划，再点“刷新来源预览”后选择。</p>
        </template>

        <template v-else-if="sectionModal.key === 'columns'">
          <el-form label-width="110px" @submit.prevent>
            <el-form-item v-for="key in WEEKLY_COLUMN_KEYS" :key="key" :label="WEEKLY_COLUMN_LABELS[key]">
              <el-input
                v-model="sectionModal.columns[key]"
                type="textarea"
                :rows="3"
                :disabled="disabled"
                :data-d1="`weekly-section-column-${key}`"
              />
            </el-form-item>
          </el-form>
        </template>

        <template v-else-if="sectionModal.key === 'materials'">
          <template v-if="materialEditable">
            <el-input
              :model-value="sectionModal.materials ?? ''"
              type="textarea"
              :rows="6"
              :disabled="disabled"
              placeholder="已采用材料正文；可编辑或清空"
              data-d1="weekly-section-materials"
              @update:model-value="setSectionMaterials"
            />
          </template>
          <p v-else class="muted">尚无已采用材料候选；生成并采用后可编辑或清空。</p>
        </template>

        <p class="muted">填回只更新草稿。</p>
      </template>
      </div>
      <template #footer>
        <el-button data-d1="weekly-section-cancel" :disabled="disabled" @click="cancelSectionModal">取消</el-button>
        <el-button
          type="primary"
          data-d1="weekly-section-apply"
          :loading="sectionApplying"
          :disabled="sectionApplyBlocked"
          @click="applySectionModal"
        >
          {{ sectionConflict ? '仍然填回' : '填回草稿' }}
        </el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="confirmOpen" title="另存为当前学期名版本" width="760px">
      <template v-if="confirmPreview">
        <p v-if="reissueSource" data-d1="weekly-reissue-source">
          来源历史确认 v{{ reissueSource.confirmation.version }}（{{ reissueSource.term_name ?? reissueSource.snapshot.term_name ?? '历史学期' }}）
          → 目标名称：{{ confirmPreview.target.term_name ?? '当前学期' }}。
          确认后追加新的历史版本；当前已存草稿和现有历史快照均保留。
        </p>
        <p>真实日期：{{ confirmPreview.target.date_range.start }} ~ {{ confirmPreview.target.date_range.end }} · 草稿 v{{ confirmPreview.target.draft_version }} · {{ confirmPreview.target.header.class_name }}</p>
        <h4>完整目标</h4><ul><li v-for="line in targetLines(confirmPreview.target)" :key="line">{{ line }}</li></ul>
        <p v-if="confirmDateLoading">正在只读核对来源日期…</p>
        <p v-if="confirmDateNotice">来源日期：{{ confirmDateNotice }}</p>
        <h4>缺项/来源变化</h4>
        <p v-if="!confirmPreview.target.facts.missing.length && !confirmPreview.target.facts.stale_sources.length">无</p>
        <ul>
          <li v-for="fact in confirmPreview.target.facts.missing" :key="'cm' + fact.code + fact.field_path">{{ formatWeeklyFact(fact) }}</li>
          <li v-for="fact in confirmPreview.target.facts.stale_sources" :key="'cs' + fact.code + fact.field_path">{{ formatWeeklyFact(fact) }}</li>
        </ul>
        <p class="muted">点击“确认另存”即表示已核对上述内容；现有历史快照不会被改写。</p>
        <el-input v-model="confirmNote" type="textarea" placeholder="可选备注" />
      </template>
      <template #footer>
        <el-button :disabled="disabled" @click="confirmOpen = false">取消</el-button>
        <el-button type="primary" :disabled="disabled || busy" @click="confirmTarget">确认另存</el-button>
      </template>
    </el-dialog>

    <WeeklyCollaborationPanel
      v-if="detail"
      v-model:open="sharedOpen"
      :local-detail="detail"
      :host="weeklyHost"
      :disabled="disabled || loading || reissuePending"
      @busy="onSharedBusy"
      @blocking="onSharedBlocking"
    />

    <DirectionalRevisionDialog
      v-if="currentDirectionalRequest"
      :open="currentDirectionalOpen"
      :scope="currentDirectionalRequest.scope"
      :field-text="currentDirectionalRequest.fieldText"
      :selection="currentDirectionalRequest.selection"
      :profile-epoch="profileEpoch"
      :source-label="currentDirectionalRequest.sourceLabel"
      :source-lines="currentDirectionalRequest.sourceLines"
      :disabled="disabled"
      :apply-adoption="applyCurrentDirectional"
      @update:open="currentDirectionalOpen = $event"
      @busy="currentDirectionalBusy = $event; syncState()"
    />
    <p v-if="currentDirectionalNotice" class="muted">{{ currentDirectionalNotice }}</p>
    <DirectionalRevisionDialog
      v-if="morningTalkRequest"
      :open="morningTalkOpen"
      :scope="morningTalkRequest.scope"
      :field-text="morningTalkRequest.fieldText"
      :selection="morningTalkRequest.selection"
      :profile-epoch="profileEpoch"
      :source-label="morningTalkRequest.sourceLabel"
      :source-lines="morningTalkRequest.sourceLines"
      :disabled="disabled"
      :initial-instruction="MORNING_TALK_INSTRUCTION"
      :apply-adoption="applyMorningTalkAdoption"
      @update:open="morningTalkOpen = $event"
      @busy="morningTalkBusy = $event; syncState()"
    />

    <WeeklyHistoryPanel
      v-if="detail"
      v-model:open="historyOpen"
      :plan-id="detail.plan.id"
      :disabled="disabled || loading || reissuePending"
      @export-confirmation="exportHistoryConfirmation"
      @reissue-confirmation="beginReissue"
      @close="onHistoryClosed"
    />

    <WeeklyCurrentExportDialog
      v-if="detail && controller"
      v-model:open="exportOpen"
      :plan-id="detail.plan.id"
      :controller="controller"
      :detail="detail"
      :disabled="disabled"
      :host="weeklyHost"
      @busy="onExportBusy"
      @locate-field="locateExportFailure"
    />

    <WeeklyExportDialog v-if="detail" v-model:open="historyExportOpen" :plan-id="detail.plan.id" mode="single" :confirmation="exportConfirmation" :disabled="disabled" :host="weeklyHost" @busy="onExportBusy" />
  </section>
</template>

<style scoped>
.weekly-editor { padding: 1.25rem; color: var(--kgm-text); }
.topbar { display: flex; align-items: flex-start; justify-content: space-between; gap: 0.75rem; flex-wrap: wrap; }
.title h2 { margin: 0.2rem 0; }
.week-nav {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  flex-wrap: wrap;
  margin-top: 0.35rem;
}
.actions { display: flex; gap: 0.4rem; flex-wrap: wrap; }
.block { margin: 0.75rem 0; border-color: var(--kgm-border); background: var(--kgm-surface); }
.card-head { display: flex; align-items: center; justify-content: space-between; gap: 0.75rem; flex-wrap: wrap; }
.card-head h3 { margin: 0.25rem 0; }
.pane-head-actions { display: flex; gap: 0.4rem; flex-wrap: wrap; }
.framework-grid {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 0.5rem;
  margin-top: 0.5rem;
}
.framework-block {
  min-width: 0;
  padding: 0.5rem 0.65rem;
  border: 1px solid var(--kgm-border);
  border-radius: 10px;
  background: var(--kgm-bg);
}
.framework-block h4 { margin: 0.05rem 0; font-size: 0.9rem; }
.framework-row {
  display: grid;
  grid-template-columns: 5.2rem minmax(0, 1fr) auto;
  align-items: start;
  gap: 0.2rem;
  padding: 0.08rem 0;
  border-top: 1px dashed var(--kgm-border);
}
.framework-label { color: var(--kgm-muted); font-size: 0.75rem; line-height: 1.25; }
.framework-actions { display: flex; flex-wrap: wrap; gap: 0.2rem; justify-content: flex-end; }
.framework-value {
  margin: 0;
  min-width: 0;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  line-height: 1.45;
}
.framework-block :deep(.el-button) {
  min-height: 24px;
  height: 24px;
  padding-top: 2px;
  padding-bottom: 2px;
}
.column-block, .focus-materials {
  margin-top: 0.7rem;
  padding-top: 0.55rem;
  border-top: 1px dashed var(--kgm-border);
}
.tasks-history {
  margin: 0.15rem 0 0.8rem;
  padding: 0.45rem 0.6rem;
  border: 1px solid var(--kgm-border);
  border-radius: 10px;
  background: var(--kgm-bg);
}
.tasks-history h4 { margin: 0.05rem 0; font-size: 0.9rem; }
.tasks-history .muted { margin: 0.15rem 0 0; font-size: 0.8rem; }
.column-block h4, .focus-materials h4 { margin: 0.2rem 0; }
.framework-materials {
  margin-top: 0.3rem;
  padding-top: 0.3rem;
  border-top: 1px dashed var(--kgm-border);
}
.column-block .read-text { margin-top: 0.25rem; }
.day-table {
  display: grid;
  gap: 0;
  margin: 0.4rem 0;
  border: 1px solid var(--kgm-border);
  border-radius: 8px;
  overflow: hidden;
}
.day-table-row {
  display: grid;
  grid-template-columns: 8.5rem minmax(0, 1fr) minmax(0, 1fr) auto;
  align-items: center;
  gap: 0.5rem;
  padding: 0.1rem 0.45rem;
  border-top: 1px solid var(--kgm-border);
  font-size: 0.85rem; line-height: 1.25;
}
.day-table-row:first-child { border-top: 0; }
.day-table-date {
  color: var(--kgm-muted);
  white-space: normal;
  overflow-wrap: anywhere;
  line-height: 1.25;
}
.day-table-cell { min-width: 0; display: flex; flex-direction: column; gap: 0.1rem; }
.day-table-cell .read-text {
  margin: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.day-table-cell .state { font-size: 0.7rem; color: var(--kgm-muted); }
.day-table-source { display: flex; align-items: center; gap: 0.3rem; white-space: nowrap; }
@media (max-width: 760px) {
  .day-table-row { grid-template-columns: 1fr; gap: 0.25rem; }
  .day-table-cell .read-text { white-space: normal; }
}
/* Left sub-pages, a wide middle editor and a separate right action rail. */
.weekly-workspace {
  display: grid;
  grid-template-columns: 240px minmax(0, 1fr) 220px;
  gap: 20px;
  align-items: start;
}
.weekly-workspace-teleported {
  grid-template-columns: minmax(0, 1fr) 220px;
}
.operations-rail {
  display: flex;
  flex-direction: column;
  gap: 12px;
  position: sticky;
  top: 0.5rem;
}
.rail-card {
  display: flex;
  flex-direction: column;
  gap: 0.4rem;
  padding: 0.8rem 0.9rem;
  border: 1px solid var(--kgm-border);
  border-radius: 12px;
  background: var(--kgm-surface);
}
.rail-card h3 { margin: 0; font-size: 0.92rem; }
.rail-card .muted { margin: 0; font-size: 0.78rem; }
.rail-card :deep(.el-button) { margin-left: 0; }
.section-nav {
  display: flex;
  flex-direction: column;
  gap: 8px;
  position: sticky;
  top: 0.5rem;
  max-height: calc(100vh - 3rem);
  overflow: auto;
}
.section-nav-in-rail {
  position: static;
  max-height: none;
  overflow: visible;
}
.section-button {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 0.15rem;
  width: 100%;
  min-height: 52px;
  /* The scrolling directory is a column flex container. Without this, long
     hints make each item shrink to min-height and their badge text spills
     outside the border instead of the nav scrolling. */
  flex: 0 0 auto;
  padding: 0.5rem 0.65rem;
  border: 1px solid var(--kgm-border);
  border-radius: 12px;
  background: var(--kgm-surface);
  color: var(--kgm-text);
  text-align: left;
  cursor: pointer;
  font: inherit;
}
.section-button:hover { border-color: var(--kgm-accent); }
.section-button:focus-visible { outline: 2px solid var(--kgm-focus); outline-offset: 2px; }
.section-button.selected {
  border-color: var(--kgm-accent);
  background: color-mix(in srgb, var(--kgm-accent) 12%, var(--kgm-surface));
  box-shadow: inset 3px 0 0 var(--kgm-accent);
}
.section-button:disabled { cursor: default; opacity: 0.75; }
.section-label { font-weight: 600; }
.section-badge { font-size: 0.72rem; color: var(--kgm-muted); }
.section-button.selected .section-badge { color: var(--kgm-text); }
.section-pane {
  min-width: 0;
  padding: 1.1rem 1.2rem;
  border: 1px solid var(--kgm-border);
  border-radius: 12px;
  background: var(--kgm-surface);
}
.pane-head .el-button { min-height: 40px; }
.section-pane:focus-visible { outline: 2px solid var(--kgm-focus); outline-offset: 2px; }
.pane-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 0.75rem;
  flex-wrap: wrap;
  border-bottom: 1px solid var(--kgm-border);
  padding-bottom: 0.5rem;
  margin-bottom: 0.65rem;
}
.pane-head h3 { margin: 0.15rem 0; }
.pane-body { min-width: 0; }
.read-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(220px, 1fr));
  gap: 0.6rem 1rem;
  margin: 0.5rem 0;
}
.read-grid-wide { grid-template-columns: repeat(auto-fill, minmax(280px, 1fr)); }
.read-grid dt { font-size: 0.78rem; color: var(--kgm-muted); margin-bottom: 0.15rem; }
.read-grid dd { margin: 0; }
.read-grid dd.state { font-size: 0.75rem; color: var(--kgm-muted); }
.read-block { margin: 0.75rem 0; }
.read-block h4 { margin: 0.3rem 0; }
[data-d1='weekly-overview'] .read-block { margin: 0.4rem 0; }
[data-d1='weekly-overview'] .read-block h4 { margin: 0.1rem 0; }
.read-text {
  margin: 0;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  word-break: break-word;
  line-height: 1.55;
}
.read-pre {
  padding: 0.5rem 0.65rem;
  border: 1px solid var(--kgm-border);
  border-radius: 8px;
  background: var(--kgm-bg);
  font-family: inherit;
  font-size: 0.88rem;
  max-height: 22rem;
  overflow: auto;
}
.day-row {
  border-top: 1px dashed var(--kgm-border);
  padding: 0.5rem 0;
}
.day-row h5 { margin: 0.1rem 0 0.25rem; }
.override-line { display: flex; align-items: center; gap: 0.4rem; margin: 0 0 0.3rem; color: var(--kgm-muted); font-size: 0.8rem; }
.focus-anchor:focus { outline: 2px solid var(--kgm-accent); outline-offset: 4px; }
.source-line, .muted { color: var(--kgm-muted); margin-bottom: 0.25rem; }
.candidate { display: flex; align-items: flex-start; gap: 0.5rem; margin: 0.35rem 0; flex-wrap: wrap; }
.manual-fields { display: grid; gap: 0.35rem; margin-top: 0.4rem; }
.inline-weekly-fields {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(240px, 1fr));
  gap: 0.55rem;
  margin: 0.5rem 0 0.75rem;
}
.inline-weekly-fields .field { display: flex; flex-direction: column; gap: 0.25rem; }
.inline-weekly-fields .field label { font-size: 0.78rem; color: var(--kgm-muted); }
.candidate-list { border-top: 1px dashed var(--kgm-border); margin-top: 0.5rem; padding-top: 0.4rem; }
.ai-inline { display: flex; align-items: center; gap: 0.5rem; flex-wrap: wrap; margin-top: 0.5rem; }
.ai-inline :deep(.el-checkbox-group) { display: flex; gap: 0.35rem; flex-wrap: wrap; }
.slot { margin-top: 0.5rem; }
@media (max-width: 1200px) {
  .weekly-workspace { grid-template-columns: 200px minmax(0, 1fr) 180px; }
  .weekly-workspace-teleported { grid-template-columns: minmax(0, 1fr) 180px; }
}
@media (max-width: 900px) {
  .weekly-workspace {
    grid-template-columns: clamp(180px, 30vw, 230px) minmax(0, 1fr);
  }
  .weekly-workspace-teleported {
    grid-template-columns: minmax(0, 1fr);
  }
  .operations-rail { grid-column: 1 / -1; position: static; }
  .section-nav {
    flex-direction: column;
    max-height: calc(100vh - 2rem);
    overflow-y: auto;
    overflow-x: visible;
  }
  .section-nav-in-rail {
    max-height: none;
    overflow: visible;
  }
  .section-button { width: 100%; min-width: 0; flex: 0 0 auto; }
}
</style>
