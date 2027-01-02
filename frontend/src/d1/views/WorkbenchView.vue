<script setup lang="ts">
/**
 * Workbench has three explicit pages: home (independent calendar + read-only
 * incomplete-todo summary), full personal-todo management, and the daily
 * saved-plan calendar. Home is the default when `panel` is omitted.
 *
 * The daily entry keeps the term selector (positioning at its start month) and
 * the full saved-plan list by stored term_id. Existing records open regardless
 * of the current creation eligibility; clicking an eligible empty date asks for
 * a create confirmation first (never an empty auto-created plan). Daily reads
 * and watches only run while the daily pane is active.
 *
 * All date/term/list reads carry a request sequence so only the response for
 * the current selection is applied.
 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { apiGet, ApiError, pathSegment } from '../client'
import WorkbenchHomePanel from './WorkbenchHomePanel.vue'
import WorkbenchTodoPanel from './WorkbenchTodoPanel.vue'
import type {
  CalendarDayItem,
  CalendarPayload,
  LocalContext,
  PlanListPayload,
  PlanListItem,
  TermPlanListPayload,
  TermPlanListItem,
} from '../types'
import type { BlockingDraft } from '../leave'
import type { TodoStore } from '../todos'
import type { BackupWorkbenchView } from '../backupWorkbench'

const props = defineProps<{
  context: LocalContext
  panel?: 'home' | 'todos' | 'daily'
  frozen?: boolean
  todoStore?: TodoStore | null
  /** Optional Nextcloud component registration; hidden and inert when false. */
  nextcloudInstalled?: boolean
  workbenchView?: BackupWorkbenchView | null
  workbenchLoading?: boolean
  workbenchReadFailed?: boolean
  workbenchUnsavedInput?: boolean
  workbenchBusyAction?:
    | 'check'
    | 'consent'
    | 'empty'
    | 'verify'
    | 'continue'
    | null
  workbenchNotice?: string
  workbenchError?: string
}>()
const emit = defineEmits<{
  (
    e: 'open-editor',
    date: string,
    mode: 'open' | 'create',
    planId?: string,
    termId?: string,
  ): void
  (e: 'open-todos'): void
  (e: 'open-observations'): void
  (e: 'open-curriculum'): void
  (e: 'open-weekly-plans'): void
  (e: 'open-listening', termId?: string): void
  (e: 'open-settings', section?: 'collaboration'): void
  (e: 'check-update'): void
  (e: 'open-feedback'): void
  (e: 'reload-context'): Promise<LocalContext>
  (e: 'busy', value: boolean): void
  (e: 'workbench-refresh'): void
  (e: 'workbench-check'): void
  (e: 'workbench-consent', binding: string): void
  (e: 'workbench-empty-root', binding: string): void
  (e: 'workbench-verify-remote', binding: string, password: string | null): void
  (e: 'workbench-continue-work', binding: string): void
  (e: 'workbench-manual-backup'): void
  (e: 'workbench-open-settings'): void
  (e: 'workbench-open-detail'): void
  (e: 'workbench-hold-refresh', held: boolean): void
}>()

function onTodoBusy(value: boolean): void {
  emit('busy', value)
}

function frozenNow(): boolean {
  // The close-specific freeze covers the workbench navigation while the
  // window may be destroyed as soon as the host honors the allow (R1).
  return props.frozen === true
}

const WEEKDAY_LABELS = ['一', '二', '三', '四', '五', '六', '日']
const activePanel = computed<'home' | 'todos' | 'daily'>(() => {
  if (props.panel === 'daily') return 'daily'
  if (props.panel === 'todos') return 'todos'
  return 'home'
})
const termFilter = ref<string | null>(null)
const month = ref<string>(currentMonth())
const todayIso = ref(toIso(new Date()))
const homePanelRef = ref<{ loadTodos?: () => Promise<void> } | null>(null)
const todoPanelRef = ref<{ blockingDraft?: () => BlockingDraft | null } | null>(null)
interface HomePlanStatus {
  date: string
  loading: boolean
  exists: boolean
  planId?: string
  version?: number
  error: string
  eligible?: boolean
  reason?: string
  eligibilityError?: string
}
const homeSelectedDate = ref(todayIso.value)
const homeTodayStatus = ref<HomePlanStatus>({
  date: todayIso.value,
  loading: false,
  exists: false,
  error: '',
})
const homeSelectedStatus = ref<HomePlanStatus>({
  date: todayIso.value,
  loading: false,
  exists: false,
  error: '',
})
let homeStatusSeq = 0
async function fetchHomePlanStatus(date: string): Promise<HomePlanStatus> {
  try {
    const plan = await apiGet<{ id?: string; current_content_version?: number }>(
      `/api/daily-plans/by-date?date=${encodeURIComponent(date)}`,
    )
    return {
      date,
      loading: false,
      exists: typeof plan.id === 'string' && plan.id !== '',
      planId: plan.id,
      version: plan.current_content_version,
      error: '',
    }
  } catch (err) {
    if (err instanceof ApiError && err.status === 404) {
      return { date, loading: false, exists: false, error: '' }
    }
    return {
      date,
      loading: false,
      exists: false,
      error: err instanceof ApiError ? err.message : '日计划状态读取失败',
    }
  }
}
async function refreshHomePlanStatus(): Promise<void> {
  if (activePanel.value !== 'home') return
  const seq = ++homeStatusSeq
  const today = todayIso.value
  const selected = homeSelectedDate.value
  homeTodayStatus.value = { ...homeTodayStatus.value, date: today, loading: true, error: '' }
  homeSelectedStatus.value = {
    ...homeSelectedStatus.value,
    date: selected,
    loading: true,
    error: '',
  }
  const [todayStatus, selectedStatus] = await Promise.all([
    fetchHomePlanStatus(today),
    selected === today ? null : fetchHomePlanStatus(selected),
  ])
  if (seq !== homeStatusSeq || activePanel.value !== 'home') return
  const previousSelected = homeSelectedStatus.value
  const nextSelected = selectedStatus ?? todayStatus
  homeTodayStatus.value = todayStatus
  homeSelectedStatus.value = previousSelected.date === nextSelected.date
    ? {
        ...nextSelected,
        eligible: previousSelected.eligible,
        reason: previousSelected.reason,
        eligibilityError: previousSelected.eligibilityError,
      }
    : nextSelected
}
function onHomeSelectedDate(date: string): void {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(date)) return
  homeSelectedDate.value = date
  void refreshHomePlanStatus()
}
async function loadHomeEligibility(date: string): Promise<void> {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(date)) return
  const targets = [homeTodayStatus, homeSelectedStatus].filter(
    (target) => target.value.date === date,
  )
  if (!targets.length) return
  const apply = (patch: Partial<HomePlanStatus>) => {
    for (const target of targets) {
      target.value = { ...target.value, ...patch }
    }
  }
  try {
    const calendar = await apiGet<CalendarPayload>(
      `/api/local/calendar?from=${date}&to=${date}`,
    )
    const item = calendar.items.find((row) => row.date === date)
    if (!item) {
      apply({
        eligible: false,
        reason: '日期不在当前日历快照中',
        eligibilityError: '',
      })
      return
    }
    const stateLabel =
      item.effective_state === 'non_teaching'
        ? '非上课日'
        : item.effective_state === 'outside_term'
          ? '学期外'
          : item.effective_state === 'unknown'
            ? '年份未备'
            : ''
    apply({
      eligible: item.date_eligible,
      reason: item.reason || stateLabel,
      eligibilityError: '',
    })
  } catch (err) {
    apply({
      eligible: undefined,
      reason: '',
      eligibilityError: err instanceof ApiError ? err.message : '日期状态读取失败',
    })
  }
}
function onHomeDateDialogOpen(date: string): void {
  void loadHomeEligibility(date)
}
function refreshHomePlanAndEligibility(): void {
  void refreshHomePlanStatus().then(() => loadHomeEligibility(homeSelectedDate.value))
}
function homeStatusText(status: HomePlanStatus): string {
  if (status.loading) return '读取中…'
  if (status.error) return `读取失败：${status.error}`
  return status.exists
    ? `已有日计划${status.version ? `（内容 v${status.version}）` : ''}`
    : '尚未创建日计划'
}
function openHomePlan(status: HomePlanStatus): void {
  if (frozenNow() || status.loading) return
  if (status.error) {
    void refreshHomePlanStatus()
    return
  }
  if (!status.exists && (status.eligible === false || status.eligibilityError)) return
  emit(
    'open-editor',
    status.date,
    status.exists ? 'open' : 'create',
    status.planId,
  )
}

/** A hidden todo edit modal joins the shell leave/close guard. */
function blockingDraft(): BlockingDraft | null {
  return todoPanelRef.value?.blockingDraft?.() ?? null
}
const monthDays = ref<CalendarDayItem[]>([])
const monthPlans = ref<PlanListItem[]>([])
const termPlans = ref<TermPlanListItem[] | null>(null)
const termStatusByDate = ref<Record<string, string>>({})
const loading = ref(false)
const loadError = ref('')
const dailyView = ref<'calendar' | 'saved'>('calendar')
let requestSeq = 0

type CalendarCell = { key: string; day: CalendarDayItem | null }

const calendarCells = computed<CalendarCell[]>(() => {
  const [year, monthNum] = month.value.split('-').map(Number)
  const leading = (new Date(year, monthNum - 1, 1).getDay() + 6) % 7
  const lastDay = new Date(year, monthNum, 0).getDate()
  const byDate = new Map(monthDays.value.map((item) => [item.date, item]))
  const cells: CalendarCell[] = []
  for (let index = 0; index < leading; index += 1) {
    cells.push({ key: `blank-before-${index}`, day: null })
  }
  for (let dayNum = 1; dayNum <= lastDay; dayNum += 1) {
    const date = `${year}-${String(monthNum).padStart(2, '0')}-${String(dayNum).padStart(2, '0')}`
    cells.push({ key: date, day: byDate.get(date) ?? null })
  }
  while (cells.length % 7 !== 0) {
    cells.push({ key: `blank-after-${cells.length}`, day: null })
  }
  return cells
})

function currentMonth(): string {
  const now = new Date()
  return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}`
}

function monthRangeFor(monthValue: string): { from: string; to: string } {
  const [year, monthNum] = monthValue.split('-').map(Number)
  const last = new Date(year, monthNum, 0).getDate()
  return {
    from: `${year}-${String(monthNum).padStart(2, '0')}-01`,
    to: `${year}-${String(monthNum).padStart(2, '0')}-${String(last).padStart(2, '0')}`,
  }
}

function monthStart(iso: string): string {
  return iso.slice(0, 7)
}

const selectedTerm = computed(
  () => props.context.terms.find((term) => term.id === termFilter.value) ?? null,
)

const heading = computed(() => {
  if (selectedTerm.value) {
    return `${selectedTerm.value.name}（${selectedTerm.value.start_date} ~ ${selectedTerm.value.end_date}）`
  }
  return month.value === todayIso.value.slice(0, 7) ? '当前月份' : `${month.value} 月`
})

async function load(): Promise<void> {
  const seq = ++requestSeq
  loading.value = true
  loadError.value = ''
  const range = monthRangeFor(month.value)
  try {
    const calendar = await apiGet<CalendarPayload>(
      `/api/local/calendar?from=${range.from}&to=${range.to}`,
    )
    if (seq !== requestSeq) return
    monthDays.value = calendar.items
    if (selectedTerm.value) {
      const termPayload = await apiGet<TermPlanListPayload>(
        `/api/local/terms/${pathSegment(selectedTerm.value.id)}/daily-plans?limit=200`,
      )
      if (seq !== requestSeq) return
      termPlans.value = termPayload.items
      const status = await buildTermStatus(seq)
      if (seq !== requestSeq) return
      termStatusByDate.value = status
    } else {
      termPlans.value = null
      termStatusByDate.value = {}
      const listed = await apiGet<PlanListPayload>(
        `/api/daily-plans?from=${range.from}&to=${range.to}&limit=200`,
      )
      if (seq !== requestSeq) return
      monthPlans.value = listed.items
    }
  } catch (err) {
    if (seq !== requestSeq) return
    loadError.value =
      err instanceof ApiError ? err.message : `读取失败：${String(err)}`
  } finally {
    if (seq === requestSeq) loading.value = false
  }
}

/**
 * Status hints for the term list: a plan whose date is outside the term's
 * *current* range (or on a non-teaching/unknown day) is marked so the list
 * still shows and opens it.
 */
async function buildTermStatus(seq: number): Promise<Record<string, string>> {
  const term = selectedTerm.value
  if (!term) return {}
  const status: Record<string, string> = {}
  const start = new Date(`${term.start_date}T00:00:00`)
  const end = new Date(`${term.end_date}T00:00:00`)
  let cursor = new Date(start)
  while (cursor <= end && seq === requestSeq) {
    const chunkStart = new Date(cursor)
    const chunkEnd = new Date(cursor)
    chunkEnd.setDate(chunkEnd.getDate() + 365)
    if (chunkEnd > end) chunkEnd.setTime(end.getTime())
    const from = toIso(chunkStart)
    const to = toIso(chunkEnd)
    const calendar = await apiGet<CalendarPayload>(
      `/api/local/calendar?from=${from}&to=${to}`,
    )
    if (seq !== requestSeq) return status
    for (const item of calendar.items) {
      if (item.effective_state !== 'teaching') {
        status[item.date] = item.reason || stateLabel(item.effective_state)
      }
    }
    cursor = new Date(chunkEnd)
    cursor.setDate(cursor.getDate() + 1)
  }
  return status
}

function toIso(value: Date): string {
  const year = value.getFullYear()
  const monthNum = String(value.getMonth() + 1).padStart(2, '0')
  const day = String(value.getDate()).padStart(2, '0')
  return `${year}-${monthNum}-${day}`
}

function stateLabel(state: string): string {
  if (state === 'non_teaching') return '非上课日'
  if (state === 'unknown') return '年份未备'
  if (state === 'outside_term') return '学期外'
  return state
}

function clearPlanState(): void {
  monthPlans.value = []
  termPlans.value = null
  termStatusByDate.value = {}
}

type DailyCalendarState = {
  month: string
  termFilter: string | null
  dailyView: 'calendar' | 'saved'
}

function captureDailyCalendarState(): DailyCalendarState {
  return { month: month.value, termFilter: termFilter.value, dailyView: dailyView.value }
}

function restoreDailyCalendarState(value: DailyCalendarState | null): void {
  if (!value || props.frozen) return
  if (typeof value.month === 'string' && /^\d{4}-(0[1-9]|1[0-2])$/.test(value.month)) month.value = value.month
  if (value.termFilter === null || props.context.terms.some((term) => term.id === value.termFilter)) {
    termFilter.value = value.termFilter
  }
  if (value.dailyView === 'calendar' || value.dailyView === 'saved') dailyView.value = value.dailyView
}
function returnToToday(): void {
  if (frozenNow()) return
  dailyView.value = 'calendar'
  const now = new Date()
  const targetToday = toIso(now)
  const targetMonth = targetToday.slice(0, 7)
  todayIso.value = targetToday
  if (termFilter.value === null && month.value === targetMonth) return
  clearPlanState()
  termFilter.value = null
  month.value = targetMonth
}

/**
 * Step the visible month by one, keeping the selected term.
 *
 * The month can move independently of the term (a term spans several months,
 * and the teacher may look further back or ahead inside it), so this does not
 * change the term filter.  It cancels the in-flight read synchronously via the
 * existing month watcher and drops the previous month's plan/status state before
 * the new read starts, so a slow older response can never paint the new grid.
 */
function stepMonth(delta: number): void {
  if (frozenNow()) return
  const [year, monthNum] = month.value.split('-').map(Number)
  const shifted = new Date(Date.UTC(year, monthNum - 1 + delta, 1))
  const next = `${shifted.getUTCFullYear()}-${String(
    shifted.getUTCMonth() + 1,
  ).padStart(2, '0')}`
  if (next === month.value) return
  clearPlanState()
  month.value = next
}

function previousMonth(): void {
  stepMonth(-1)
}

function nextMonth(): void {
  stepMonth(1)
}

function selectTerm(termId: string): void {
  if (frozenNow()) return
  // Only configured system terms are selectable; an unknown id is inert.
  const term = props.context.terms.find((item) => item.id === termId)
  if (!term) return
  const targetMonth = monthStart(term.start_date)
  if (termFilter.value === term.id && month.value === targetMonth) return
  clearPlanState()
  termFilter.value = term.id
  month.value = targetMonth
}

function onTermChange(value: string | number | boolean | undefined): void {
  selectTerm(String(value))
}

function planForDay(day: CalendarDayItem): PlanListItem | TermPlanListItem | null {
  if (termPlans.value) {
    return (
      termPlans.value.find((plan) => plan.plan_date === day.date) ?? null
    )
  }
  return monthPlans.value.find((plan) => plan.plan_date === day.date) ?? null
}

function dayStatus(day: CalendarDayItem): string | null {
  const plan = planForDay(day)
  if (plan && !selectedTerm.value) {
    if (day.effective_state === 'outside_term') return '学期外（已有计划）'
    if (day.effective_state !== 'teaching') {
      return `${stateLabel(day.effective_state)}（已有计划）`
    }
    return null
  }
  if (selectedTerm.value) {
    const plan = termPlans.value?.find((item) => item.plan_date === day.date)
    if (plan) {
      const hint = termStatusByDate.value[plan.plan_date]
      return hint ? `${hint}（已有计划）` : null
    }
  }
  if (day.effective_state === 'outside_term' && !day.existing_plan_id) {
    return '学期外'
  }
  if (!day.date_eligible) {
    return day.reason || stateLabel(day.effective_state)
  }
  return null
}

function dayClickable(day: CalendarDayItem): boolean {
  return Boolean(day.existing_plan_id || day.date_eligible)
}

function cellClasses(day: CalendarDayItem): Record<string, boolean> {
  return {
    clickable: dayClickable(day),
    'has-plan': Boolean(day.existing_plan_id),
    'not-eligible': !day.date_eligible && !day.existing_plan_id,
    today: day.date === todayIso.value,
  }
}

function cellNote(day: CalendarDayItem): string {
  return dayStatus(day) || (day.existing_plan_id ? '已有计划' : '')
}

function clickCell(cell: CalendarCell): void {
  if (cell.day && dayClickable(cell.day)) clickDay(cell.day)
}

function clickDay(day: CalendarDayItem): void {
  if (frozenNow()) return
  if (day.existing_plan_id) {
    emit('open-editor', day.date, 'open', day.existing_plan_id, day.term_id ?? undefined)
    return
  }
  if (!day.date_eligible) return
  // The editor's create mode first checks the same date and opens an
  // unsaved draft only when no record exists. The calendar never creates a
  // record just by opening the date.
  emit('open-editor', day.date, 'create')
}

function openListItem(plan: PlanListItem | TermPlanListItem): void {
  if (frozenNow()) return
  const termId = 'term_id' in plan ? plan.term_id : undefined
  emit('open-editor', plan.plan_date, 'open', plan.id, termId)
}

const todayPlan = computed(
  () =>
    (termPlans.value ?? monthPlans.value).find(
      (plan) => plan.plan_date === todayIso.value,
    ) ?? null,
)

watch([termFilter, month], () => {
  // Invalidate any in-flight read synchronously, before the async loader
  // starts, so a slow older response cannot paint the new month/term.
  if (activePanel.value !== 'daily') return
  requestSeq += 1
  if (termFilter.value === null) clearPlanState()
}, { flush: 'sync' })

watch([termFilter, month], () => {
  if (activePanel.value === 'daily') void load()
  if (activePanel.value === 'home') void refreshHomePlanStatus()
})

watch(activePanel, (panel, previous) => {
  if (panel === 'daily') {
    void load()
    return
  }
  if (panel === 'home') {
    void refreshHomePlanStatus()
    return
  }
  if (previous === 'daily') {
    requestSeq += 1
    loading.value = false
  }
})

async function reload(): Promise<void> {
  if (activePanel.value === 'daily') {
    await load()
    return
  }
  if (activePanel.value === 'home') {
    await homePanelRef.value?.loadTodos?.()
  }
}

onMounted(() => {
  // Verification hook for the packaged selftest driver: opens a date through
  // the same navigation emit the UI uses.
  ;(window as unknown as { __d1Workbench?: object }).__d1Workbench = {
    openDate: (date: string) => emit('open-editor', date, 'open'),
  }
  if (activePanel.value === 'daily') void load()
  if (activePanel.value === 'home') void refreshHomePlanStatus()
})

onBeforeUnmount(() => {
  delete (window as unknown as { __d1Workbench?: object }).__d1Workbench
})

defineExpose({ reload, blockingDraft, dailyView, captureDailyCalendarState, restoreDailyCalendarState })
</script>

<template>
  <div class="kgm-page workbench">
    <div class="kgm-page-head">
      <div>
        <h2>{{ activePanel === 'daily' ? '日计划' : activePanel === 'todos' ? '个人待办' : '工作台' }}</h2>
        <p v-if="activePanel !== 'daily'" class="kgm-page-kicker">
          {{ props.context.profile?.display_name }} ·
          {{ props.context.class?.name }}（{{
            { small: '小班', middle: '中班', large: '大班' }[props.context.class?.grade ?? 'middle']
          }}）· 园所：{{ props.context.school_name || '（未填写）' }}
          <span v-if="activePanel === 'todos'"> · 仅本人可见，不随班级或学期变化</span>
          <span v-else> · 日历与未完成待办；完整待办管理在个人待办</span>
        </p>
      </div>
    </div>

    <el-alert
      v-if="activePanel === 'daily' && loadError"
      type="error"
      :closable="false"
      :title="loadError"
      class="block"
    >
      <el-button size="small" @click="load">重试</el-button>
    </el-alert>

    <div v-if="activePanel === 'home'" class="workbench-home-pane kgm-page-layout" data-d1="workbench-home-pane">
      <div class="kgm-page-main">
      <WorkbenchHomePanel
        ref="homePanelRef"
        :profile-id="props.context.profile?.id ?? ''"
        :disabled="frozen"
        :store="props.todoStore ?? null"
        @open-todos="emit('open-todos')"
        @selected-date="onHomeSelectedDate"
        @date-dialog-open="onHomeDateDialogOpen"
        @open-plan="openHomePlan(homeSelectedStatus)"
        @refresh-plan="refreshHomePlanAndEligibility"
        :selected-plan-status="homeSelectedStatus"
        :workbench-view="props.workbenchView ?? null"
        :workbench-loading="props.workbenchLoading === true"
        :workbench-read-failed="props.workbenchReadFailed === true"
        :workbench-unsaved-input="props.workbenchUnsavedInput === true"
        :workbench-busy-action="props.workbenchBusyAction ?? null"
        :workbench-notice="props.workbenchNotice ?? ''"
        :workbench-error="props.workbenchError ?? ''"
        @workbench-refresh="emit('workbench-refresh')"
        @workbench-check="emit('workbench-check')"
        @workbench-consent="(binding) => emit('workbench-consent', binding)"
        @workbench-empty-root="(binding) => emit('workbench-empty-root', binding)"
        @workbench-verify-remote="(binding, password) => emit('workbench-verify-remote', binding, password)"
        @workbench-continue-work="(binding) => emit('workbench-continue-work', binding)"
        @workbench-manual-backup="emit('workbench-manual-backup')"
        @workbench-open-settings="emit('workbench-open-settings')"
        @workbench-open-detail="emit('workbench-open-detail')"
        @workbench-hold-refresh="(held) => emit('workbench-hold-refresh', held)"
      />
      <div class="home-plan-status kgm-sheet" data-d1="workbench-home-plan-status">
        <div class="home-plan-status-main">
          <strong>今天 {{ homeTodayStatus.date }}</strong>
          <span data-d1="home-plan-today">{{ homeStatusText(homeTodayStatus) }}</span>
          <el-button
            size="small"
            type="primary"
            :disabled="frozen || homeTodayStatus.loading"
            data-d1="open-home-today-plan"
            @click="openHomePlan(homeTodayStatus)"
          >
            {{ homeTodayStatus.exists ? '打开今天日计划' : '创建今天日计划' }}
          </el-button>
        </div>
        <div
          v-if="homeSelectedStatus.date !== homeTodayStatus.date"
          class="home-plan-status-main"
          data-d1="home-plan-selected-row"
        >
          <strong>所选 {{ homeSelectedStatus.date }}</strong>
          <span data-d1="home-plan-selected">{{ homeStatusText(homeSelectedStatus) }}</span>
          <el-button
            size="small"
            :disabled="frozen || homeSelectedStatus.loading"
            data-d1="open-home-selected-plan"
            @click="openHomePlan(homeSelectedStatus)"
          >
            {{ homeSelectedStatus.exists ? '打开所选日计划' : '创建所选日计划' }}
          </el-button>
        </div>
      </div>
      </div>
      <aside class="kgm-page-rail" data-d1="workbench-home-page-rail" aria-label="工作台操作">
        <div class="kgm-rail-panel">
          <h3 class="kgm-rail-title">工作台操作</h3>
          <el-button
            data-d1="workbench-open-feedback"
            :disabled="frozen"
            @click="emit('open-feedback')"
          >
            在线反馈
          </el-button>
          <el-button data-d1="check-update" :disabled="frozen" @click="emit('check-update')">
            检查更新
          </el-button>
        </div>
      </aside>
    </div>

    <div v-else-if="activePanel === 'todos'" class="workbench-todos" data-d1="workbench-todos-pane">
      <WorkbenchTodoPanel
        ref="todoPanelRef"
        :profile-id="props.context.profile?.id ?? ''"
        :disabled="frozen"
        :store="props.todoStore ?? null"
        :nextcloud-installed="props.nextcloudInstalled === true"
        @busy="onTodoBusy"
      />
    </div>

    <section v-else class="workbench-daily" data-d1="daily-plan-module">
      <div class="kgm-page-layout workbench-daily-layout" data-d1="workbench-daily-layout">
      <div class="kgm-page-main">
      <div class="workbench-daily-pane" data-d1="workbench-daily-pane">
                <div class="module-head">
          <h3>日计划月历</h3>
        </div>

          <div class="daily-filters">
            <el-radio-group
              :model-value="termFilter ?? ''"
              :disabled="frozen"
              @change="onTermChange"
            >
              <el-radio-button
                v-for="term in props.context.terms"
                :key="term.id"
                :value="term.id"
                :data-d1="`term-${term.id}`"
              >
                {{ term.name }}
              </el-radio-button>
            </el-radio-group>
            <div class="daily-month-nav" data-d1="daily-month-nav">
              <el-button
                size="small"
                :disabled="frozen"
                data-d1="month-previous"
                @click="previousMonth"
              >
                上一月
              </el-button>
              <el-date-picker
                v-model="month"
                type="month"
                value-format="YYYY-MM"
                :clearable="false"
                :disabled="frozen"
                data-d1="month-picker"
              />
              <el-button
                size="small"
                :disabled="frozen"
                data-d1="month-next"
                @click="nextMonth"
              >
                下一月
              </el-button>
            </div>
          </div>

        <div class="daily-view-bar" data-d1="daily-view-bar">
          <el-radio-group v-model="dailyView" size="small" :disabled="frozen" data-d1="daily-view-tabs">
            <el-radio-button value="calendar">月历</el-radio-button>
            <el-radio-button value="saved">已保存计划</el-radio-button>
          </el-radio-group>
        </div>

        <div v-if="dailyView === 'calendar'" class="kgm-sheet">
          <p class="muted daily-hint">
            {{ heading }}；点击已有计划打开完整预览，可备课的空白日期打开完整空白草稿。
          </p>

          <div v-loading="loading" class="calendar" data-d1="calendar" aria-label="月历">
            <div v-for="label in WEEKDAY_LABELS" :key="label" class="weekday" data-d1="weekday">
              {{ label }}
            </div>
            <template v-for="cell in calendarCells" :key="cell.key">
              <div
                v-if="cell.day"
                class="day"
                :class="cellClasses(cell.day)"
                :data-d1="`day-${cell.day.date}`"
                :data-today="cell.day.date === todayIso ? 'true' : undefined"
                :aria-current="cell.day.date === todayIso ? 'date' : undefined"
                @click="clickCell(cell)"
              >
                <div class="day-date">
                  {{ cell.day.date }}<span v-if="cell.day.date === todayIso" class="today-badge">今天</span>
                </div>
                <div class="day-state">
                  {{ stateLabel(cell.day.effective_state) }}
                  <template v-if="cell.day.week_number">· 第{{ cell.day.week_number }}周</template>
                </div>
              </div>
              <div v-else class="day blank" aria-hidden="true"></div>
            </template>
          </div>
        </div>

        <div v-else class="kgm-sheet history-sheet">
          <div class="kgm-sheet-header">
            日计划历史 · {{ selectedTerm ? '该学期已保存计划' : '本月已保存计划' }}
          </div>
          <el-empty
            v-if="!(termPlans ?? monthPlans).length"
            description="暂无已保存的日计划"
          />
          <el-table
            v-else
            :data="termPlans ?? monthPlans"
            size="small"
            data-d1="plan-list"
          >
            <el-table-column prop="plan_date" label="日期" width="120" />
            <el-table-column label="周次" width="90">
              <template #default="{ row }">第{{ row.week_number }}周</template>
            </el-table-column>
            <el-table-column prop="current_content_version" label="内容版本" width="90" />
            <el-table-column label="" width="120">
              <template #default="{ row }">
                <el-button size="small" data-d1="open-plan" @click="openListItem(row)">
                  打开/编辑
                </el-button>
              </template>
            </el-table-column>
          </el-table>
        </div>
      </div>
      </div>
      <aside class="kgm-page-rail" data-d1="workbench-daily-page-rail" aria-label="日计划月历操作">
        <div class="kgm-rail-panel">
          <h3 class="kgm-rail-title">月历操作</h3>
          <el-button data-d1="term-all" :disabled="frozen" @click="returnToToday">
            <span class="month-today-compat" data-d1="month-today">回到今天</span>
          </el-button>
        </div>
      </aside>
      </div>
    </section>
  </div>
</template>


<style scoped>
.workbench {
  min-width: 0;
}
.actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
}
.actions .el-button {
  margin-left: 0;
}
.block {
  margin-top: 12px;
}
.workbench-todos :deep(.el-card) {
  margin-top: 0;
}
.workbench-home-pane {
  min-width: 0;
}
.home-plan-status {
  margin-bottom: 12px;
  padding: 10px 14px;
  display: grid;
  gap: 8px;
}
.home-plan-status-main {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  font-size: 0.9rem;
}
.home-plan-status-main > span {
  color: var(--kgm-muted);
}
.workbench-daily {
  display: flex;
  flex-direction: column;
  gap: 16px;
  min-width: 0;
}
.module-head {
  display: flex;
  align-items: baseline;
  gap: 12px;
  flex-wrap: wrap;
}
.module-head h3 {
  margin: 0;
}
.daily-filters {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  padding: 14px 18px 0;
}
/* Visible month stepping next to the picker: previous / next / today. */
.daily-month-nav {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.daily-month-nav :deep(.el-date-editor.el-input) {
  width: 150px;
}
.daily-hint {
  margin: 8px 0 12px;
  padding: 0 18px;
}
.calendar {
  display: grid;
  grid-template-columns: repeat(7, minmax(88px, 1fr));
  gap: 8px;
  margin-top: 4px;
  overflow-x: auto;
  padding: 0 18px 18px;
}
.weekday {
  text-align: center;
  font-weight: 600;
  color: var(--kgm-muted);
  padding: 2px 0;
}
.day {
  min-height: 88px;
  box-sizing: border-box;
  border: 1px solid var(--kgm-border);
  border-radius: 8px;
  padding: 8px;
  font-size: 12px;
  background: var(--kgm-surface);
}
.day.blank {
  border-style: dashed;
  background: transparent;
}
.day.clickable {
  cursor: pointer;
}
.day.clickable:hover {
  border-color: var(--kgm-accent);
}
.day.has-plan {
  background: var(--kgm-surface);
  border-color: var(--kgm-success);
}
.day.not-eligible {
  background: var(--kgm-bg);
  color: var(--kgm-muted);
}
.day.today {
  border-color: var(--kgm-accent);
  box-shadow: inset 0 0 0 1px var(--kgm-accent);
}
.today-badge {
  margin-left: 4px;
  padding: 0 4px;
  border-radius: 8px;
  background: var(--kgm-accent);
  color: var(--kgm-surface);
  font-size: 10px;
  font-weight: 500;
}
.day-date {
  font-weight: 600;
  font-size: 12px;
}
.day-state {
  color: var(--kgm-text);
  margin-top: 2px;
}
.day-note {
  color: var(--kgm-warning);
  margin-top: 2px;
  min-height: 14px;
}
.history-sheet :deep(.el-table) {
  width: 100%;
}
@media (max-width: 760px) {
  .daily-filters {
    align-items: stretch;
  }
  .daily-filters :deep(.el-date-editor) {
    width: 100%;
  }
  .calendar {
    padding-left: 12px;
    padding-right: 12px;
  }
}
.daily-view-bar {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 12px;
  flex-wrap: wrap;
  margin-bottom: 8px;
}
</style>
