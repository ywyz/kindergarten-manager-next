<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { apiGet } from '../client'
import {
  createWeeklyApi,
  newWeeklyRequestId,
  formatWeeklyFact,
  projectWeeklyError,
  weeklyIsoWeekday,
  weeklyTermWeekOptions,
  weeklyWeekAnchorForNumber,
  weeklyWeekNumberForAnchor,
  type WeeklyApi,
  type WeeklyCreatePreview,
  type WeeklyCreatePreviewExisting,
  type WeeklyCreatePreviewNew,
  type WeeklyFacts,
  type WeeklyList,
  type WeeklyPlanSummary,
  type WeeklySourceCandidate,
} from '../weekly'
import type { LocalContext, LocalTermContext } from '../types'

const props = withDefaults(defineProps<{
  disabled?: boolean
  /** Shell request to start the normal preview/confirm flow for one week. */
  createPreset?: { termId: string; anchor: string; nonce: number } | null
}>(), { disabled: false, createPreset: null })
const emit = defineEmits<{
  (e: 'open', planId: string): void
  (e: 'busy', value: boolean): void
  (e: 'preset-consumed'): void
}>()

const api: WeeklyApi = createWeeklyApi()
let alive = true
let listEpoch = 0
let createEpoch = 0
let previewEpoch = 0
let createTerminal = false

const terms = ref<LocalTermContext[]>([])
const termId = ref('')
const weekNumber = ref<number | ''>('')
const weekJump = ref('')
const weekNotice = ref('')
const savedWeekNumbers = ref<number[]>([])
let defaultTermApplied = false
const cursor = ref<string | null>(null)
const items = ref<Array<WeeklyPlanSummary & { facts?: WeeklyFacts }>>([])
const loading = ref(false)
const loadError = ref('')
const createOpen = ref(false)
const createTermId = ref('')
const createWeekNumber = ref<number | ''>('')
const createAnchor = ref('')
const preview = ref<WeeklyCreatePreview | null>(null)
const createRequest = ref<{
  request_id: string
  term_id: string
  week_anchor_date: string
  expected_config_version: number
  context_token: string
} | null>(null)
const previewing = ref(false)
const creating = ref(false)
const createUnknown = ref(false)
const createNotice = ref('')

function emitBusy(): void {
  if (alive) emit('busy', previewing.value || creating.value || createUnknown.value)
}
watch([previewing, creating, createUnknown], emitBusy)
onBeforeUnmount(() => {
  alive = false
  listEpoch += 1
  createEpoch += 1
  previewEpoch += 1
})

async function loadTerms(): Promise<void> {
  try {
    const context = await apiGet<LocalContext>('/api/local/context')
    terms.value = context.terms
    // The record list opens on today's term, but never overrides a later
    // manual choice (including clearing the filter back to all terms).
    if (!defaultTermApplied) {
      defaultTermApplied = true
      if (!termId.value) termId.value = context.term?.id ?? ''
    }
    if (!createTermId.value) {
      createTermId.value = context.term?.id ?? terms.value[0]?.id ?? ''
    }
  } catch (error) {
    loadError.value = projectWeeklyError(error).message
  }
}

const selectedTerm = computed(() => terms.value.find((term) => term.id === termId.value) ?? null)
const weekOptions = computed(() => {
  const current = selectedTerm.value
    ? weeklyTermWeekOptions(selectedTerm.value.start_date, selectedTerm.value.end_date)
    : []
  const saved = savedWeekNumbers.value.filter((value) => Number.isInteger(value) && value > 0)
  return Array.from(new Set([...current, ...saved])).sort((left, right) => left - right)
})
function selectedWeekFilter(): number | undefined {
  if (!termId.value) return undefined
  return typeof weekNumber.value === 'number' && weekNumber.value > 0 ? weekNumber.value : undefined
}
function onTermChange(): void {
  weekNumber.value = ''
  weekJump.value = ''
  weekNotice.value = ''
  savedWeekNumbers.value = []
  void load(true)
}
function onWeekChange(): void {
  weekJump.value = ''
  weekNotice.value = ''
  void load(true)
}
function jumpToWeek(): void {
  const raw = weekJump.value.trim()
  if (!raw) {
    weekNotice.value = ''
    return
  }
  if (!/^\d+$/.test(raw)) {
    weekNotice.value = '请输入正整数周次'
    return
  }
  const target = Number(raw)
  if (!Number.isSafeInteger(target) || target < 1) {
    weekNotice.value = '请输入正整数周次'
    return
  }
  if (!selectedTerm.value) {
    weekNotice.value = '请先选择学期'
    return
  }
  const term = selectedTerm.value
  const maxWeek = weeklyTermWeekOptions(term.start_date, term.end_date).length
  const knownWeeks = new Set(weekOptions.value)
  if (target > maxWeek && !knownWeeks.has(target)) {
    weekNotice.value = `第 ${target} 周超出该学期范围（共 ${maxWeek} 周）`
    return
  }
  weekNotice.value = ''
  weekJump.value = ''
  weekNumber.value = target
  void load(true)
}

async function load(reset = false): Promise<void> {
  if (!alive) return
  const epoch = ++listEpoch
  if (reset) cursor.value = null
  loading.value = true
  loadError.value = ''
  try {
    const result: WeeklyList = await api.list({
      term_id: termId.value || undefined,
      week_number: selectedWeekFilter(),
      cursor: cursor.value ?? undefined,
      limit: 50,
    })
    if (!alive || epoch !== listEpoch) return
    items.value = reset ? result.items : [...items.value, ...result.items]
    if (!termId.value) savedWeekNumbers.value = []
    else if (Array.isArray(result.term_week_numbers)) savedWeekNumbers.value = result.term_week_numbers
    else if (reset) savedWeekNumbers.value = []
    cursor.value = result.next_cursor
  } catch (error) {
    if (alive && epoch === listEpoch) loadError.value = projectWeeklyError(error).message
  } finally {
    if (alive && epoch === listEpoch) loading.value = false
  }
}

function openPlan(plan: WeeklyPlanSummary): void {
  if (props.disabled || previewing.value || creating.value || createUnknown.value) return
  emit('open', plan.id)
}

const createTerm = computed(() => terms.value.find((term) => term.id === createTermId.value) ?? null)
const createWeekOptions = computed(() => createTerm.value
  ? weeklyTermWeekOptions(createTerm.value.start_date, createTerm.value.end_date)
  : [])
function onCreateTermChange(): void {
  if (previewing.value || creating.value || createUnknown.value) return
  createWeekNumber.value = ''
  createAnchor.value = ''
  createNotice.value = ''
}
function onCreateWeekChange(): void {
  if (previewing.value || creating.value || createUnknown.value) return
  const term = createTerm.value
  if (!term) {
    createAnchor.value = ''
    createNotice.value = '请选择学期'
    return
  }
  if (typeof createWeekNumber.value !== 'number') {
    createAnchor.value = ''
    createNotice.value = ''
    return
  }
  const anchor = weeklyWeekAnchorForNumber(term.start_date, createWeekNumber.value)
  if (!anchor || anchor > term.end_date) {
    createAnchor.value = ''
    createNotice.value = '周次不在该学期范围'
    return
  }
  createAnchor.value = anchor
  createNotice.value = ''
}
function onCreateAnchorChange(): void {
  if (previewing.value || creating.value || createUnknown.value) return
  const term = createTerm.value
  if (!term) {
    createWeekNumber.value = ''
    createNotice.value = '请选择学期'
    return
  }
  if (!createAnchor.value) {
    createWeekNumber.value = ''
    createNotice.value = ''
    return
  }
  const weekday = weeklyIsoWeekday(createAnchor.value)
  if (weekday === null) {
    createWeekNumber.value = ''
    createNotice.value = '请选择合法日期'
    return
  }
  if (weekday !== 1) {
    createWeekNumber.value = ''
    createNotice.value = '周起始日期必须是周一'
    return
  }
  const week = weeklyWeekNumberForAnchor(term.start_date, term.end_date, createAnchor.value)
  if (week === null) {
    createWeekNumber.value = ''
    createNotice.value = '周起始日期不在该学期范围内'
    return
  }
  createWeekNumber.value = week
  createNotice.value = ''
}
function resolveCreateSelection(): {
  term_id: string
  week_anchor_date: string
} | null {
  const term = createTerm.value
  if (!term) {
    createNotice.value = '请选择学期'
    return null
  }
  // The Monday date is the single request identity.  The week selector only
  // displays/sets this anchor; a stale week number must never override a
  // newer date-input value.
  if (!createAnchor.value) {
    createNotice.value = '请选择第 N 周或该周周一日期'
    return null
  }
  const weekday = weeklyIsoWeekday(createAnchor.value)
  if (weekday === null) {
    createNotice.value = '请选择合法日期'
    return null
  }
  if (weekday !== 1) {
    createNotice.value = '周起始日期必须是周一'
    return null
  }
  const week = weeklyWeekNumberForAnchor(term.start_date, term.end_date, createAnchor.value)
  if (week === null) {
    createNotice.value = '周起始日期不在该学期范围内'
    return null
  }
  return {
    term_id: term.id,
    week_anchor_date: createAnchor.value,
  }
}

function onCreateDialogClose(): void {
  previewEpoch += 1
  if (previewing.value) previewing.value = false
  if (creating.value || createUnknown.value) return
  preview.value = null
  createRequest.value = null
  createNotice.value = ''
}
watch(createOpen, (open) => {
  if (!open) onCreateDialogClose()
}, { flush: 'sync' })

function openCreate(): void {
  if (props.disabled) return
  createOpen.value = true
  if (createUnknown.value) {
    createNotice.value = '原创建请求尚未核对，先用原请求恢复，不能清掉票据'
    preview.value = null
  } else if (!preview.value) {
    createNotice.value = ''
  }
  if (!createTermId.value) createTermId.value = terms.value[0]?.id ?? ''
}
async function previewCreate(): Promise<void> {
  if (props.disabled || previewing.value || creating.value || createUnknown.value) return
  const selection = resolveCreateSelection()
  if (!selection) return
  const epoch = ++previewEpoch
  const term = selection.term_id
  const anchor = selection.week_anchor_date
  previewing.value = true

  createNotice.value = ''
  try {
    const result = await api.createPreview(term, anchor)
    if (
      !alive
      || !createOpen.value
      || epoch !== previewEpoch
      || term !== createTermId.value
      || anchor !== createAnchor.value
    ) return
    preview.value = result
    if (result.status === 'existing') {
      emit('open', (result as WeeklyCreatePreviewExisting).plan.id)
      createOpen.value = false
      return
    }
    const fresh = result as WeeklyCreatePreviewNew
    createRequest.value = {
      request_id: newWeeklyRequestId(),
      term_id: term,
      week_anchor_date: anchor,
      expected_config_version: fresh.expected_config_version,
      context_token: fresh.create_token,
    }
  } catch (error) {
    if (alive && createOpen.value && epoch === previewEpoch) {
      createNotice.value = projectWeeklyError(error).message
    }
  } finally {
    if (alive && epoch === previewEpoch) { previewing.value = false; emitBusy() }
  }
}

async function submitCreate(): Promise<void> {
  const request = createRequest.value
  if (props.disabled || !request || previewing.value || creating.value || createUnknown.value) return
  const epoch = ++createEpoch
  createTerminal = false
  creating.value = true
  createNotice.value = ''
  try {
    const result = await api.create(request)
    if (!alive || epoch !== createEpoch) return
    emit('open', result.weekly_plan_id)
    createOpen.value = false
  } catch (error) {
    if (!alive || epoch !== createEpoch) return
    const projected = projectWeeklyError(error)
    createUnknown.value = projected.retry === 'query'
    createNotice.value = projected.message
  } finally {
    if (alive && epoch === createEpoch) { creating.value = false; emitBusy() }
  }
}

async function queryCreate(): Promise<void> {
  const request = createRequest.value
  if (!request || !createUnknown.value || previewing.value || createTerminal) return
  const epoch = createEpoch
  try {
    const result = await api.getBusinessOperation(request.request_id)
    if (!alive || createTerminal || createRequest.value !== request || epoch !== createEpoch) return
    createTerminal = true
    createUnknown.value = false
    emit('open', result.weekly_plan_id)
    createOpen.value = false
  } catch (error) {
    if (!alive || createTerminal || createRequest.value !== request || epoch !== createEpoch) return
    const projected = projectWeeklyError(error)
    createNotice.value = projected.code === 'WEEKLY_OPERATION_NOT_FOUND'
      ? '尚未查到创建结果，不接受自动重发' : projected.message
  }
}

async function retryCreate(): Promise<void> {
  const request = createRequest.value
  if (!request || !createUnknown.value || props.disabled || previewing.value || createTerminal) return
  const epoch = createEpoch
  try {
    const result = await api.create(request)
    if (!alive || createTerminal || createRequest.value !== request || epoch !== createEpoch) return
    createTerminal = true
    createUnknown.value = false
    emit('open', result.weekly_plan_id)
    createOpen.value = false
  } catch (error) {
    if (!alive || createTerminal || createRequest.value !== request || epoch !== createEpoch) return
    const projected = projectWeeklyError(error)
    createNotice.value = projected.message
    if (projected.retry === 'query') createUnknown.value = true
  }
}
watch([createTermId, createWeekNumber, createAnchor], () => {
  preview.value = null
  if (creating.value || createUnknown.value) return
  createRequest.value = null
})
const previewHeader = computed(() => preview.value ? (preview.value.status === 'new' ? preview.value.header : preview.value.plan.header) : null)
const previewFacts = computed(() => preview.value?.facts ?? { missing: [], stale_sources: [], warnings: [] })
const previewCandidates = computed(() => preview.value?.source_candidates ?? [])
const previewGameSlots = [
  { key: 'collective_1', label: '集体游戏一', category: 'collective' },
  { key: 'collective_2', label: '集体游戏二', category: 'collective' },
  { key: 'free_choice_1', label: '自选游戏', category: 'free_choice' },
] as const
function previewGames(category: 'collective' | 'free_choice'): WeeklySourceCandidate[] {
  return previewCandidates.value.filter(
    (candidate) => candidate.section === 'morning_games' && candidate.category === category,
  )
}
function overviewMissingLabel(count: number | undefined): string {
  if (!count || count < 1) return ''
  return count === 1 ? '有一项未填写' : '多项未填写'
}
function overviewStaleLabel(count: number | undefined): string {
  return count && count > 0 ? '来源有变化' : ''
}
function planStatusLabel(plan: WeeklyPlanSummary): string {
  // Confirmation versions and draft versions are independent sequences.
  // Never infer which one is newer by comparing their numbers.
  return plan.current_confirmed_version != null ? '已确认' : '草稿'
}
let appliedPresetNonce = 0
/**
 * Open the existing create dialog with the shell's target week.  The dialog
 * still calls the normal create preview; an existing plan is opened by that
 * preview and a missing week is only created after the teacher confirms.
 */
async function applyCreatePreset(): Promise<void> {
  const preset = props.createPreset
  if (!preset || preset.nonce === appliedPresetNonce) return
  if (!terms.value.some((term) => term.id === preset.termId)) return
  appliedPresetNonce = preset.nonce
  const term = terms.value.find((item) => item.id === preset.termId)
  createTermId.value = preset.termId
  createAnchor.value = preset.anchor
  createWeekNumber.value = term
    ? weeklyWeekNumberForAnchor(term.start_date, term.end_date, preset.anchor) ?? ''
    : ''
  createNotice.value = ''
  preview.value = null
  createRequest.value = null
  createOpen.value = true
  emit('preset-consumed')
  await nextTick()
  await previewCreate()
}
watch(
  () => props.createPreset?.nonce,
  () => { if (terms.value.length) void applyCreatePreset() },
)
onMounted(async () => {
  await loadTerms()
  await applyCreatePreset()
  await load(true)
})
</script>

<template>
  <section class="weekly-plans" data-d1="weekly-plans">
    <header class="page-head">
      <div>
        <p class="kicker">周计划</p>
        <h2>周计划列表</h2>
        <p class="muted">按学期和周次查看、打开或新建周计划；概览只显示已保存的摘要。</p>
      </div>
      <div class="actions">
        <el-button :disabled="disabled || loading" @click="load(true)">刷新</el-button>
      </div>
    </header>

    <div class="weekly-plans-body">
      <div class="weekly-plans-main">
        <div class="filters">
      <label>
        <span>学期</span>
        <el-select v-model="termId" clearable placeholder="全部学期" data-d1="weekly-term-filter" @change="onTermChange">
          <el-option v-for="term in terms" :key="term.id" :label="term.name" :value="term.id" />
        </el-select>
      </label>
      <label>
        <span>周次</span>
        <el-select v-model="weekNumber" clearable placeholder="全部周次" data-d1="weekly-week-filter" :disabled="!termId || !weekOptions.length" @change="onWeekChange">
          <el-option label="全部周次" value="" />
          <el-option v-for="week in weekOptions" :key="week" :label="`第 ${week} 周`" :value="week" />
        </el-select>
        <el-input
          v-model="weekJump"
          class="week-jump"
          data-d1="weekly-week-jump"
          inputmode="numeric"
          placeholder="输入周次回车"
          :disabled="disabled || !termId"
          @keyup.enter="jumpToWeek"
        />
          </label>
        </div>

        <el-alert v-if="weekNotice" :title="weekNotice" type="warning" :closable="false" data-d1="weekly-week-notice" />
        <el-alert v-if="loadError" :title="loadError" type="error" :closable="false" />

    <div v-loading="loading" class="list">
      <article
        v-for="plan in items"
        :key="plan.id"
        class="week-card"
        data-d1="weekly-plan-card"
      >
        <div class="week-head">
          <div>
            <h3>第 {{ plan.week_number_snapshot }} 周</h3>
            <p class="muted">{{ plan.header.school_name }}</p>
          </div>
          <el-button
            type="primary"
            text
            :disabled="disabled || previewing || creating || createUnknown"
            data-d1="weekly-plan-open"
            @click="openPlan(plan)"
          >
            打开
          </el-button>
        </div>
        <dl class="card-meta">
          <div><dt>周一日期</dt><dd>{{ plan.week_anchor_date }}</dd></div>
          <div><dt>班级</dt><dd>{{ plan.header.class_name }}</dd></div>
          <div><dt>状态</dt><dd>{{ planStatusLabel(plan) }}</dd></div>
          <div><dt>版本</dt><dd>已存 v{{ plan.current_draft_version }} · 已确认 v{{ plan.current_confirmed_version ?? '—' }}</dd></div>
        </dl>
        <div v-if="overviewMissingLabel(plan.facts?.missing.length) || overviewStaleLabel(plan.facts?.stale_sources.length)" class="card-flags">
          <span v-if="overviewMissingLabel(plan.facts?.missing.length)" class="flag">
            {{ overviewMissingLabel(plan.facts?.missing.length) }}
          </span>
          <span v-if="overviewStaleLabel(plan.facts?.stale_sources.length)" class="flag">
            {{ overviewStaleLabel(plan.facts?.stale_sources.length) }}
          </span>
        </div>
      </article>
      <el-empty v-if="!loading && !items.length" description="没有周计划" />
    </div>
        <div v-if="cursor" class="load-more">
          <el-button :disabled="loading" @click="load(false)">加载更多</el-button>
        </div>
      </div>

      <aside class="weekly-plans-rail" data-d1="weekly-plans-actions" aria-label="周计划页级操作">
        <div class="rail-card">
          <h3>新建周计划</h3>
          <p class="muted">先预览班级表头、日期和来源候选，确认后再创建。</p>
          <el-button type="primary" :disabled="disabled" data-d1="weekly-create" @click="openCreate">
            新建周计划
          </el-button>
        </div>
        <div class="rail-card">
          <h3>查看</h3>
          <p class="muted">按学期和周次筛选后，从左侧列表打开已有周计划。</p>
          <el-button :disabled="disabled || loading" data-d1="weekly-refresh" @click="load(true)">刷新列表</el-button>
        </div>
      </aside>
    </div>

    <el-dialog v-model="createOpen" title="新建/打开周计划" width="760px" @close="onCreateDialogClose">
      <el-form label-width="90px">
        <el-form-item label="学期">
          <el-select v-model="createTermId" data-d1="create-term" :disabled="disabled || previewing || creating || createUnknown" @change="onCreateTermChange">
            <el-option v-for="term in terms" :key="term.id" :label="term.name" :value="term.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="周次">
          <el-select v-model="createWeekNumber" data-d1="create-week" clearable placeholder="选择第 N 周" :disabled="disabled || previewing || creating || createUnknown || !createTermId" @change="onCreateWeekChange">
            <el-option v-for="week in createWeekOptions" :key="week" :label="`第 ${week} 周`" :value="week" />
          </el-select>
        </el-form-item>
        <el-form-item label="周一日期">
          <el-input v-model="createAnchor" data-d1="create-anchor" type="date" :disabled="disabled || previewing || creating || createUnknown || !createTermId" @change="onCreateAnchorChange" />
        </el-form-item>
        <el-form-item>
          <el-button :disabled="disabled || previewing || creating || createUnknown" @click="previewCreate">预览</el-button>
          <el-button v-if="preview?.status === 'new'" type="primary" :disabled="disabled || previewing || creating || createUnknown" @click="submitCreate">创建</el-button>
          <el-button v-if="createUnknown" :disabled="disabled" @click="queryCreate">核对原请求</el-button>
          <el-button v-if="createUnknown" :disabled="disabled" @click="retryCreate">再次提交原请求</el-button>
        </el-form-item>
      </el-form>
      <el-alert v-if="createNotice" :title="createNotice" type="warning" :closable="false" />
      <template v-if="preview">
        <h4>班级表头</h4>
        <p v-if="previewHeader">{{ previewHeader.school_name }} · {{ previewHeader.class_name }} ·
          教师 {{ previewHeader.header_teacher_names.join('、') || '（空）' }} ·
          保育员 {{ previewHeader.caregiver_name || '（空）' }}</p>
        <el-alert v-if="preview.status === 'new' && (!preview.header.header_teacher_names.length || !preview.header.caregiver_name)"
          title="名单或保育员为空，创建后不会被后续设置回填，请确认后继续" type="warning" :closable="false" />
        <h4>日期与来源</h4>
        <p v-if="preview.status === 'new'">{{ preview.calendar.term_start }} ~ {{ preview.calendar.term_end }}；来源 {{ preview.source_candidates.length }} 项</p>
        <p v-if="preview.status === 'existing'">已有周计划，打开现有记录，不重新播种来源。</p>
        <p>已自动读取本周本人有效日计划；游戏仅列为备选，不会自动写入，仍可手工填写。</p>
        <ul class="preview-games">
          <li v-for="slot in previewGameSlots" :key="slot.key">
            {{ slot.label }}：
            <template v-if="previewGames(slot.category).length">
              {{ previewGames(slot.category).map((candidate) => `${candidate.date} ${candidate.name}`).join('、') }}
            </template>
            <template v-else>无候选，可手工填写</template>
          </li>
        </ul>
        <ul v-if="previewFacts.missing.length">
          <li v-for="fact in previewFacts.missing" :key="fact.code + fact.field_path">{{ formatWeeklyFact(fact) }}</li>
        </ul>
      </template>
    </el-dialog>
  </section>
</template>

<style scoped>
.weekly-plans { padding: 1.25rem; color: var(--kgm-text); }
.page-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 1rem; flex-wrap: wrap; }
.kicker { margin: 0 0 0.15rem; color: var(--kgm-muted); font-size: 0.8rem; }
.page-head h2 { margin: 0.1rem 0; }
.actions { display: flex; gap: 0.5rem; flex-wrap: wrap; }
.action-bar {
  display: flex;
  align-items: center;
  gap: 0.75rem;
  flex-wrap: wrap;
  margin: 0.9rem 0;
  padding: 0.7rem 0.85rem;
  border: 1px solid var(--kgm-border);
  border-radius: 12px;
  background: var(--kgm-surface);
}
.action-bar .el-button { min-height: 42px; }
.filters {
  display: flex;
  gap: 0.75rem 1rem;
  flex-wrap: wrap;
  margin: 0.9rem 0;
}
/* Keep each label actionable as one unit; when space is tight the whole
 * term/week control wraps to the next row instead of clipping its text or
 * shrinking the week input until its placeholder is cut off. */
.filters label {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  flex: 0 0 auto;
  flex-wrap: nowrap;
  white-space: nowrap;
  font-size: 0.85rem;
  color: var(--kgm-muted);
}
.filters :deep(.el-select) { min-width: 12rem; flex: 0 0 12rem; }
.filters :deep(.week-jump) {
  width: 9rem;
  min-width: 9rem;
  flex: 0 0 9rem;
}
/*
 * Page-level actions live in their own right rail, never in the flow that
 * holds the week cards: the previous in-flow "新建周计划" bar overlapped the
 * first card body at 1230x850.
 */
.weekly-plans-body {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 240px;
  gap: 20px;
  align-items: start;
}
.weekly-plans-main { min-width: 0; }
.weekly-plans-rail {
  display: flex;
  flex-direction: column;
  gap: 12px;
  position: sticky;
  top: 0.5rem;
}
.rail-card {
  display: flex;
  flex-direction: column;
  gap: 0.5rem;
  padding: 0.8rem 0.9rem;
  border: 1px solid var(--kgm-border);
  border-radius: 12px;
  background: var(--kgm-surface);
}
.rail-card h3 { margin: 0; font-size: 0.95rem; }
.rail-card .muted { margin: 0; font-size: 0.8rem; }
.list {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 20px;
  margin-top: 0.9rem;
}
.week-card {
  min-width: 0;
  padding: 1rem 1.1rem;
  border: 1px solid var(--kgm-border);
  border-radius: 12px;
  background: var(--kgm-surface);
  transition: border-color 0.15s ease, box-shadow 0.15s ease;
}
.week-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 0.75rem; }
.week-head h3 { margin: 0.1rem 0; }
.week-head .el-button { min-height: 36px; }
.card-meta { display: grid; gap: 0.5rem; margin: 0.9rem 0 0; }
.card-meta div { display: grid; grid-template-columns: 6rem minmax(0, 1fr); gap: 0.75rem; align-items: baseline; }
.card-meta dt { color: var(--kgm-muted); font-size: 0.82rem; }
.card-meta dd { margin: 0; overflow-wrap: anywhere; }
.card-flags { display: flex; gap: 0.4rem; flex-wrap: wrap; margin-top: 0.8rem; }
.flag {
  padding: 0.12rem 0.5rem;
  border: 1px solid var(--kgm-border);
  border-radius: 999px;
  color: var(--kgm-muted);
  font-size: 0.78rem;
}
.load-more { margin-top: 1rem; }
.muted { color: var(--kgm-muted); }
@media (max-width: 1100px) {
  .weekly-plans-body { grid-template-columns: minmax(0, 1fr); }
  .weekly-plans-rail { position: static; }
}
@media (max-width: 900px) {
  .list { grid-template-columns: minmax(0, 1fr); }
  .weekly-plans { padding: 1rem; }
}
</style>
