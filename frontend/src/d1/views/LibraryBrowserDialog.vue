<script setup lang="ts">
/**
 * Find and bring in school activity library content.
 *
 * Queries only through the authenticated local collaboration proxy.  A detail
 * opened from a list always carries that list version; if the service returns a
 * different version the dialog refuses to use it.  Existing target sections
 * stay untouched by default (including unsaved input); replacing one requires
 * an explicit per-section choice.  Facility names are matched against the
 * target class's current options and unmatched names are reported.
 */
import { computed, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { apiGet } from '../client'
import { createCollaborationApi } from '../collaboration'
import {
  LIBRARY_GRADE_LABELS,
  LIBRARY_SECTIONS,
  createLibraryApi,
  formatLibraryTime,
  isLibrarySectionCode,
  libraryErrorMessage,
  librarySectionHasContent,
  librarySectionLabel,
  librarySectionPlainText,
  mapLibraryFacilities,
  finalizeLibraryFacilityChoices,
  projectLibrarySectionContent,
  type LibraryActivityDetail,
  type LibraryActivitySummary,
  type LibraryAgeBand,
  type LibraryApplyEvent,
  type LibraryFacilityChoice,
  type LibraryFacilityWarning,
  type LibrarySectionCode,
  type LibrarySectionContent,
} from '../library'
import type { AdoptedContent } from '../../types'
import type { ClassGames, GameLocation } from '../types'

const props = defineProps<{
  open: boolean
  initialSection: LibrarySectionCode | null
  currentGrade: LibraryAgeBand
  currentContent: AdoptedContent
  frozen: boolean
}>()

const emit = defineEmits<{
  (e: 'update:open', value: boolean): void
  (e: 'apply', value: LibraryApplyEvent): void
  (e: 'request-update', value: LibraryActivityDetail): void
}>()

const LIBRARY_PAGE_SIZE = 20
const q = ref('')
const ageBand = ref<LibraryAgeBand>('middle')
const sectionFilter = ref<'' | LibrarySectionCode>('')
const results = ref<LibraryActivitySummary[]>([])
const total = ref(0)
const loading = ref(false)
const loadingMore = ref(false)
const errorText = ref('')
const searched = ref(false)
interface ActiveQuery {
  q: string
  age_band: LibraryAgeBand
  section_code?: LibrarySectionCode
}
const activeQuery = ref<ActiveQuery | null>(null)

const detail = ref<LibraryActivityDetail | null>(null)
const detailLoading = ref(false)
const detailError = ref('')
const selectedSections = ref<LibrarySectionCode[]>([])
const replaceChoices = ref<Record<string, boolean>>({})
const mappedContent = ref<Record<string, LibrarySectionContent>>({})
const facilityChoices = ref<Record<string, LibraryFacilityChoice[]>>({})
const facilityWarnings = ref<Record<string, LibraryFacilityWarning[]>>({})

const locations = ref<GameLocation[]>([])
const locationsError = ref('')
const teacherId = ref<string | null>(null)
const connected = ref<boolean | null>(null)
const statusError = ref('')

const withdrawConfirm = ref(false)
const withdrawBusy = ref(false)
const actionError = ref('')

let searchSeq = 0
let detailSeq = 0
let openSeq = 0

const knownDetailSections = computed(() =>
  (detail.value?.sections ?? []).filter((section) =>
    isLibrarySectionCode(section.section_code),
  ),
)
const isOwnActivity = computed(
  () =>
    !!detail.value
    && !!teacherId.value
    && detail.value.author_teacher_id === teacherId.value,
)
const appliedSections = computed(() => {
  const current = detail.value
  if (!current) return []
  return knownDetailSections.value
    .filter((section) => selectedSections.value.includes(section.section_code))
    .map((section) => {
      const code = section.section_code
      return {
        code,
        content: finalizeLibraryFacilityChoices(
          code,
          mappedContent.value[code] ?? section.content,
          facilityChoices.value[code] ?? [],
        ),
      }
    })
    .filter((item) => librarySectionHasContent(item.code, item.content))
})
const applicableSections = computed(() =>
  appliedSections.value.filter((item) => {
    if (!currentHas(item.code)) return true
    return replaceChoices.value[item.code] === true
  }),
)
const canApply = computed(
  () =>
    !props.frozen
    && !detailLoading.value
    && !!detail.value
    && applicableSections.value.length > 0,
)
const blockedReason = computed(() => {
  if (!appliedSections.value.length) return '请选择一个或多个有内容的栏目。'
  if (!applicableSections.value.length) {
    return '所选栏目在本班已有内容，默认保留；如需替换，请逐栏勾选“替换本栏”。'
  }
  return ''
})
const canLoadMore = computed(
  () =>
    !!activeQuery.value
    && results.value.length < total.value
    && !loading.value,
)
const sectionFilterOptions = computed(() => [
  { label: '全部栏目', value: '' },
  ...LIBRARY_SECTIONS.map((section) => ({
    label: section.label,
    value: section.code,
  })),
])

watch(
  () => props.open,
  (open) => {
    if (open) {
      void initialize()
    } else {
      searchSeq += 1
      detailSeq += 1
      openSeq += 1
    }
  },
  { immediate: true },
)

async function initialize(): Promise<void> {
  const generation = ++openSeq
  q.value = ''
  ageBand.value = props.currentGrade
  sectionFilter.value = props.initialSection ?? ''
  results.value = []
  total.value = 0
  searched.value = false
  loading.value = false
  loadingMore.value = false
  errorText.value = ''
  activeQuery.value = null
  detail.value = null
  detailLoading.value = false
  detailError.value = ''
  selectedSections.value = []
  replaceChoices.value = {}
  mappedContent.value = {}
  facilityChoices.value = {}
  facilityWarnings.value = {}
  withdrawConfirm.value = false
  withdrawBusy.value = false
  actionError.value = ''
  statusError.value = ''
  locationsError.value = ''
  teacherId.value = null
  connected.value = null
  await Promise.allSettled([loadStatus(), loadLocations()])
  if (generation !== openSeq) return
  if (connected.value === false) {
    statusError.value = statusError.value || '请先在“设置 · 在线协作”连接后再查找园本活动。'
    return
  }
  await runSearch()
}

async function loadStatus(): Promise<void> {
  try {
    const status = await createCollaborationApi().status()
    connected.value = status.connected
    teacherId.value = status.teacher?.teacher_id ?? null
    statusError.value = status.connected ? '' : (status.message || '请先连接在线协作')
  } catch {
    // The search still runs; the proxy returns its own stable error then.
    connected.value = null
    teacherId.value = null
  }
}

async function loadLocations(): Promise<void> {
  try {
    const data = await apiGet<ClassGames>('/api/local/config/class-games')
    locations.value = Array.isArray(data.change?.locations) ? data.change.locations : []
  } catch {
    locations.value = []
    locationsError.value = '暂时无法读取本班场地；带入后请在本班重新核对场地。'
  }
}

async function runSearch(): Promise<void> {
  const generation = ++searchSeq
  const query: ActiveQuery = {
    q: q.value.trim(),
    age_band: ageBand.value,
    ...(sectionFilter.value ? { section_code: sectionFilter.value } : {}),
  }
  loading.value = true
  loadingMore.value = false
  errorText.value = ''
  try {
    const data = await createLibraryApi().list({
      ...query,
      offset: 0,
      limit: LIBRARY_PAGE_SIZE,
    })
    if (generation !== searchSeq) return
    activeQuery.value = query
    results.value = Array.isArray(data.items) ? data.items : []
    total.value = Number(data.total) || results.value.length
    searched.value = true
  } catch (err) {
    if (generation !== searchSeq) return
    // A failed query never closes the dialog or changes the local form.
    errorText.value = libraryErrorMessage(err, '查找失败，请检查网络或稍后重试')
  } finally {
    if (generation === searchSeq) loading.value = false
  }
}

/**
 * Load the next page of the query that produced the visible results.  The
 * captured query (not the possibly edited form fields) is used, so changing
 * filters without pressing 查找 cannot mix two result sets.  A new search or
 * dialog close increments the same sequence and makes this response stale.
 */
async function loadMore(): Promise<void> {
  const query = activeQuery.value
  if (!query || loading.value || results.value.length >= total.value) return
  const generation = ++searchSeq
  const offset = results.value.length
  loading.value = true
  loadingMore.value = true
  errorText.value = ''
  try {
    const data = await createLibraryApi().list({
      ...query,
      offset,
      limit: LIBRARY_PAGE_SIZE,
    })
    if (generation !== searchSeq) return
    const nextItems = Array.isArray(data.items) ? data.items : []
    results.value = [...results.value, ...nextItems]
    const reported = Number(data.total)
    total.value = Number.isFinite(reported) ? reported : results.value.length
  } catch (err) {
    if (generation !== searchSeq) return
    errorText.value = libraryErrorMessage(err, '加载更多失败，请稍后重试')
  } finally {
    if (generation === searchSeq) {
      loading.value = false
      loadingMore.value = false
    }
  }
}

function gradeLabel(value: string): string {
  return LIBRARY_GRADE_LABELS[value as LibraryAgeBand] ?? value
}

function sectionCodesLabel(item: LibraryActivitySummary): string {
  return (item.section_codes ?? []).map((code) => librarySectionLabel(code)).join('、')
}

async function openDetail(item: LibraryActivitySummary): Promise<void> {
  const generation = ++detailSeq
  detailLoading.value = true
  detailError.value = ''
  detail.value = null
  selectedSections.value = []
  replaceChoices.value = {}
  mappedContent.value = {}
  facilityChoices.value = {}
  facilityWarnings.value = {}
  actionError.value = ''
  withdrawConfirm.value = false
  try {
    const loaded = await createLibraryApi().detail(item.id, item.version_no)
    if (generation !== detailSeq) return
    if (loaded.version_no !== item.version_no) {
      detailError.value =
        '活动版本已变化：请返回列表重新查找，确认看到的版本后再带入。'
      return
    }
    detail.value = loaded
    prepareDetailSections(loaded)
  } catch (err) {
    if (generation !== detailSeq) return
    detailError.value = libraryErrorMessage(err, '读取活动详情失败，请稍后重试')
  } finally {
    if (generation === detailSeq) detailLoading.value = false
  }
}

function prepareDetailSections(loaded: LibraryActivityDetail): void {
  const mapped: Record<string, LibrarySectionContent> = {}
  const choices: Record<string, LibraryFacilityChoice[]> = {}
  const warnings: Record<string, LibraryFacilityWarning[]> = {}
  for (const section of loaded.sections) {
    if (!isLibrarySectionCode(section.section_code)) continue
    const code = section.section_code
    const projected = projectLibrarySectionContent(code, {
      [code]: section.content,
    })
    const result = mapLibraryFacilities(code, projected, locations.value)
    mapped[code] = result.content
    choices[code] = result.choices
    warnings[code] = result.warnings
  }
  mappedContent.value = mapped
  facilityChoices.value = choices
  facilityWarnings.value = warnings
  if (
    props.initialSection
    && loaded.sections.some((section) => section.section_code === props.initialSection)
  ) {
    selectedSections.value = [props.initialSection]
  } else {
    selectedSections.value = []
  }
}

function currentSection(code: LibrarySectionCode): LibrarySectionContent {
  return projectLibrarySectionContent(code, props.currentContent)
}

function currentHas(code: LibrarySectionCode): boolean {
  return librarySectionHasContent(code, currentSection(code))
}

function currentPlain(code: LibrarySectionCode): string {
  return librarySectionPlainText(code, currentSection(code))
}

function detailSectionContent(code: LibrarySectionCode): LibrarySectionContent {
  return (
    mappedContent.value[code]
    ?? projectLibrarySectionContent(code, {})
  )
}

function detailPlain(code: LibrarySectionCode): string {
  return librarySectionPlainText(
    code,
    finalizeLibraryFacilityChoices(
      code,
      detailSectionContent(code),
      facilityChoices.value[code] ?? [],
    ),
  )
}

function isSelected(code: LibrarySectionCode): boolean {
  return selectedSections.value.includes(code)
}

function toggleSelected(code: LibrarySectionCode, value: unknown): void {
  const checked = !!value
  const rest = selectedSections.value.filter((item) => item !== code)
  selectedSections.value = checked ? [...rest, code] : rest
}

function replaceSelected(code: LibrarySectionCode): boolean {
  return replaceChoices.value[code] === true
}

function setReplace(code: LibrarySectionCode, value: unknown): void {
  replaceChoices.value = { ...replaceChoices.value, [code]: !!value }
}

function warningsFor(code: LibrarySectionCode): LibraryFacilityWarning[] {
  return facilityWarnings.value[code] ?? []
}

function choicesFor(code: LibrarySectionCode): LibraryFacilityChoice[] {
  return facilityChoices.value[code] ?? []
}

function choiceNames(code: LibrarySectionCode, index: number): string[] {
  return choicesFor(code)[index]?.names ?? []
}

function choiceAvailable(code: LibrarySectionCode, index: number): string[] {
  return choicesFor(code)[index]?.available ?? []
}

function setChoiceNames(code: LibrarySectionCode, index: number, value: unknown): void {
  const names = Array.isArray(value)
    ? value.map((item) => String(item))
    : []
  const choices = choicesFor(code).map((choice) => ({ ...choice }))
  if (!choices[index]) {
    choices[index] = { names, available: [], unmatched: [] }
  } else {
    choices[index] = { ...choices[index], names }
  }
  facilityChoices.value = { ...facilityChoices.value, [code]: choices }
}

function postGroups(code: LibrarySectionCode): any[] {
  const content = detailSectionContent(code)
  return Array.isArray(content) ? content : []
}

function applyToDraft(): void {
  const current = detail.value
  if (!current || !canApply.value) return
  const sections = applicableSections.value.map((item) => ({
    section_code: item.code,
    content: item.content,
  }))
  if (!sections.length) {
    ElMessage.warning(blockedReason.value)
    return
  }
  emit('apply', {
    activity_id: current.id,
    version_no: current.version_no,
    title: current.title,
    sections,
    replace: { ...replaceChoices.value },
    warnings: sections.flatMap(
      (section) => facilityWarnings.value[section.section_code] ?? [],
    ),
  })
}

function requestUpdate(): void {
  if (!detail.value) return
  emit('request-update', detail.value)
}

async function withdraw(): Promise<void> {
  const current = detail.value
  if (!current || withdrawBusy.value) return
  const generation = detailSeq
  withdrawBusy.value = true
  actionError.value = ''
  try {
    await createLibraryApi().withdraw(current.id)
    if (generation !== detailSeq) return
    ElMessage.success('已撤回该园本活动')
    detail.value = null
    withdrawConfirm.value = false
    selectedSections.value = []
    await runSearch()
  } catch (err) {
    if (generation !== detailSeq) return
    actionError.value = libraryErrorMessage(err, '撤回失败，请稍后重试')
  } finally {
    if (generation === detailSeq) withdrawBusy.value = false
  }
}

function onUpdate(value: boolean): void {
  if (!value) {
    searchSeq += 1
    detailSeq += 1
    openSeq += 1
  }
  emit('update:open', value)
}
</script>

<template>
  <el-dialog
    :model-value="props.open"
    :title="detail ? '园本活动详情' : '从园本活动库查找'"
    width="min(980px, 96vw)"
    :close-on-click-modal="false"
    append-to-body
    data-d1="library-browser-dialog"
    @update:model-value="onUpdate"
  >
    <div class="library-browser">
      <el-alert
        v-if="statusError"
        type="warning"
        :closable="false"
        class="section"
        data-d1="library-status-warning"
        :title="statusError"
      />

      <template v-if="!detail">
        <div class="library-search-row">
          <el-input
            v-model="q"
            placeholder="搜索标题、标签或已分享栏目内的文字"
            clearable
            data-d1="library-search-q"
            @keyup.enter="runSearch"
          />
          <el-select v-model="ageBand" data-d1="library-search-grade">
            <el-option
              v-for="(label, value) in LIBRARY_GRADE_LABELS"
              :key="value"
              :label="label"
              :value="value"
            />
          </el-select>
          <el-select v-model="sectionFilter" data-d1="library-search-section">
            <el-option
              v-for="option in sectionFilterOptions"
              :key="option.value"
              :label="option.label"
              :value="option.value"
            />
          </el-select>
          <el-button type="primary" :loading="loading" data-d1="library-search-submit" @click="runSearch">
            查找
          </el-button>
        </div>
        <p class="muted">
          初次查询默认本班年级；从某个栏目进入时会先限定该栏，仍可切换条件。关键词会匹配标题、标签和已分享栏目内的文字。
        </p>
        <el-alert
          v-if="errorText"
          type="error"
          :closable="false"
          class="section"
          data-d1="library-search-error"
          :title="errorText"
        />
        <el-alert
          v-if="detailError"
          type="error"
          :closable="false"
          class="section"
          data-d1="library-detail-error"
          :title="detailError"
        />
        <div v-if="detailLoading" class="muted">正在读取活动详情…</div>
        <p v-if="searched && !loading" class="muted" data-d1="library-result-count">
          共 {{ total }} 条；已显示 {{ results.length }} 条。
        </p>
        <div v-if="!searched && loading" class="muted">正在查找…</div>
        <div v-else-if="searched && !results.length" class="muted" data-d1="library-empty">
          没有找到符合条件的活动。可以更换年级、栏目或关键词后再试。
        </div>
        <div v-else class="library-results">
          <button
            v-for="item in results"
            :key="item.id"
            type="button"
            class="library-result"
            :data-d1="`library-result-${item.id}`"
            @click="openDetail(item)"
          >
            <span class="library-result-title">{{ item.title }}</span>
            <span class="library-result-meta">
              {{ item.author_name }} · {{ gradeLabel(item.age_band) }} · 第 {{ item.version_no }} 版 · {{ formatLibraryTime(item.updated_at) }}
            </span>
            <span class="library-result-sections">{{ sectionCodesLabel(item) }}</span>
            <span v-if="item.summary" class="library-result-summary">{{ item.summary }}</span>
            <span v-if="item.snippet" class="library-result-snippet">{{ item.snippet }}</span>
            <span v-if="item.tags?.length" class="library-result-tags">
              <el-tag v-for="tag in item.tags" :key="tag" size="small">{{ tag }}</el-tag>
            </span>
          </button>
        </div>
        <div v-if="results.length && (canLoadMore || loadingMore)" class="row library-load-more">
          <el-button
            :loading="loadingMore"
            :disabled="!canLoadMore || loadingMore"
            data-d1="library-load-more"
            @click="loadMore"
          >
            加载更多（已显示 {{ results.length }} / {{ total }}）
          </el-button>
        </div>
      </template>

      <template v-else>
        <div class="library-detail-head">
          <el-button size="small" data-d1="library-detail-back" @click="detail = null">返回列表</el-button>
          <div>
            <h3>{{ detail.title }}</h3>
            <p class="muted">
              {{ detail.author_name }} · {{ gradeLabel(detail.age_band) }} · 第 {{ detail.version_no }} 版 · 更新于 {{ formatLibraryTime(detail.updated_at) }}
            </p>
          </div>
        </div>
        <el-alert
          v-if="locationsError"
          type="warning"
          :closable="false"
          class="section"
          data-d1="library-locations-warning"
          :title="locationsError"
        />
        <el-alert
          v-if="detailError"
          type="error"
          :closable="false"
          class="section"
          data-d1="library-detail-error"
          :title="detailError"
        />
        <div v-if="detailLoading" class="muted">正在读取详情…</div>
        <template v-else>
          <p v-if="detail.summary" class="library-detail-summary">{{ detail.summary }}</p>
          <p v-if="detail.tags?.length" class="library-result-tags">
            <el-tag v-for="tag in detail.tags" :key="tag" size="small">{{ tag }}</el-tag>
          </p>
          <div v-if="detail.teaching_tip" class="library-teaching-tip">
            <span class="read-label">教学提示</span>
            <p>{{ detail.teaching_tip }}</p>
          </div>

          <p class="muted">
            选择要带入的栏目。空栏可直接填入；已有内容默认保留（包括尚未保存的输入），替换须逐栏明确勾选。
          </p>
          <div
            v-for="section in knownDetailSections"
            :key="section.section_code"
            class="library-detail-section"
            :data-d1="`library-detail-section-${section.section_code}`"
          >
            <div class="library-detail-section-head">
              <el-checkbox
                :model-value="isSelected(section.section_code)"
                :data-d1="`library-select-${section.section_code}`"
                @change="(value: unknown) => toggleSelected(section.section_code, value)"
              >
                带入「{{ librarySectionLabel(section.section_code) }}」
              </el-checkbox>
              <span v-if="isSelected(section.section_code)" class="muted">
                {{ currentHas(section.section_code) ? '本班已有内容：默认保留' : '本班此栏为空：可直接填入' }}
              </span>
            </div>
            <div class="library-compare">
              <div class="library-compare-pane">
                <span class="read-label">我已写的</span>
                <pre data-d1="library-current-text">{{ currentPlain(section.section_code) }}</pre>
              </div>
              <div class="library-compare-pane">
                <span class="read-label">库中内容</span>
                <pre data-d1="library-detail-text">{{ detailPlain(section.section_code) }}</pre>
              </div>
            </div>
            <el-checkbox
              v-if="isSelected(section.section_code) && currentHas(section.section_code)"
              :model-value="replaceSelected(section.section_code)"
              class="library-replace"
              :data-d1="`library-replace-${section.section_code}`"
              @change="(value: unknown) => setReplace(section.section_code, value)"
            >
              替换本栏已有内容（含未保存输入）
            </el-checkbox>
            <div
              v-if="isSelected(section.section_code) && (section.section_code === 'post_group_games' || section.section_code === 'afternoon_outdoor')"
              class="library-facility"
            >
              <template v-if="section.section_code === 'post_group_games'">
                <div v-for="(group, gi) in postGroups(section.section_code)" :key="gi" class="library-facility-group">
                  <span class="read-label">第 {{ gi + 1 }} 组场地</span>
                  <el-select
                    v-if="choiceAvailable(section.section_code, gi).length"
                    :model-value="choiceNames(section.section_code, gi)"
                    multiple
                    size="small"
                    :data-d1="`library-facility-post-${gi}`"
                    @update:model-value="(value: unknown) => setChoiceNames(section.section_code, gi, value)"
                  >
                    <el-option
                      v-for="name in choiceAvailable(section.section_code, gi)"
                      :key="name"
                      :label="name"
                      :value="name"
                    />
                  </el-select>
                  <span v-else class="muted">本班暂无该类型场地，可带入后在本班重新选取。</span>
                </div>
              </template>
              <template v-else>
                <span class="read-label">下午户外场地</span>
                <el-select
                  v-if="choiceAvailable(section.section_code, 0).length"
                  :model-value="choiceNames(section.section_code, 0)"
                  multiple
                  size="small"
                  data-d1="library-facility-afternoon"
                  @update:model-value="(value: unknown) => setChoiceNames(section.section_code, 0, value)"
                >
                  <el-option
                    v-for="name in choiceAvailable(section.section_code, 0)"
                    :key="name"
                    :label="name"
                    :value="name"
                  />
                </el-select>
                <span v-else class="muted">本班暂无户外场地，可带入后在本班重新选取。</span>
              </template>
              <el-alert
                v-for="(warning, wi) in warningsFor(section.section_code)"
                :key="wi"
                type="warning"
                :closable="false"
                class="section"
                :data-d1="`library-facility-warning-${section.section_code}-${wi}`"
                :title="warning.message"
              />
            </div>
          </div>

          <p v-if="blockedReason" class="muted" data-d1="library-apply-blocked">{{ blockedReason }}</p>
          <div class="row library-detail-actions">
            <el-button data-d1="library-detail-close" @click="onUpdate(false)">取消</el-button>
            <el-button type="primary" :disabled="!canApply" data-d1="library-apply" @click="applyToDraft">
              带入所选栏目
            </el-button>
            <template v-if="isOwnActivity">
              <el-button data-d1="library-request-update" @click="requestUpdate">修订为下一版本</el-button>
              <el-button
                v-if="!withdrawConfirm"
                type="danger"
                plain
                data-d1="library-request-withdraw"
                @click="withdrawConfirm = true"
              >
                撤回该活动
              </el-button>
            </template>
          </div>
          <el-alert
            v-if="actionError"
            type="error"
            :closable="false"
            class="section"
            data-d1="library-action-error"
            :title="actionError"
          />
          <div v-if="withdrawConfirm" class="library-withdraw" data-d1="library-withdraw-confirm">
            <el-alert
              type="warning"
              :closable="false"
              title="撤回后，其他教师将不能再从园本活动库找到或带入这条活动；已经带入的本地计划不受影响。"
            />
            <div class="row">
              <el-button size="small" :disabled="withdrawBusy" @click="withdrawConfirm = false">取消</el-button>
              <el-button size="small" type="danger" :loading="withdrawBusy" data-d1="library-withdraw-confirm-button" @click="withdraw">
                确认撤回
              </el-button>
            </div>
          </div>
        </template>
      </template>
    </div>
  </el-dialog>
</template>

<style scoped>
.library-browser {
  max-height: 72vh;
  overflow: auto;
  padding-right: 4px;
}
.library-search-row {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  margin-bottom: 8px;
}
.library-search-row :deep(.el-input) {
  min-width: 260px;
  flex: 1 1 320px;
}
.library-results {
  display: grid;
  gap: 8px;
}
.library-load-more {
  margin-top: 10px;
}
.library-result {
  display: grid;
  gap: 4px;
  text-align: left;
  width: 100%;
  padding: 10px 12px;
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 8px;
  background: var(--el-fill-color-blank);
  cursor: pointer;
  color: inherit;
}
.library-result:hover,
.library-result:focus-visible {
  border-color: var(--el-color-primary);
}
.library-result-title {
  font-weight: 600;
}
.library-result-meta,
.library-result-sections,
.library-result-summary,
.library-result-snippet {
  color: var(--el-text-color-secondary);
  font-size: 13px;
}
.library-result-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}
.library-detail-head {
  display: flex;
  gap: 12px;
  align-items: flex-start;
  margin-bottom: 8px;
}
.library-detail-head h3 {
  margin: 0 0 4px;
}
.library-teaching-tip {
  border-left: 3px solid var(--el-color-primary);
  padding: 6px 10px;
  margin: 10px 0;
  background: var(--el-fill-color-light);
}
.library-teaching-tip p {
  margin: 4px 0 0;
  white-space: pre-wrap;
}
.library-detail-section {
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 8px;
  padding: 10px;
  margin-bottom: 10px;
}
.library-detail-section-head {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  margin-bottom: 8px;
}
.library-compare {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(280px, 1fr));
  gap: 10px;
}
.library-compare-pane {
  min-width: 0;
}
.library-compare-pane pre {
  white-space: pre-wrap;
  word-break: break-word;
  margin: 4px 0 0;
  padding: 8px;
  border-radius: 6px;
  background: var(--el-fill-color-light);
  max-height: 220px;
  overflow: auto;
}
.library-replace {
  margin-top: 8px;
}
.library-facility {
  margin-top: 8px;
  display: grid;
  gap: 8px;
}
.library-facility-group {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
}
.library-detail-actions {
  margin-top: 12px;
}
.library-withdraw {
  margin-top: 12px;
  display: grid;
  gap: 8px;
}
.section {
  margin: 8px 0;
}
.row {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.muted {
  color: var(--el-text-color-secondary);
}
</style>
