<script setup lang="ts">
import {
  computed,
  nextTick,
  onBeforeUnmount,
  onMounted,
  ref,
  watch,
} from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import type { LeaveEditor } from '../leave'
import CurriculumExportDialog from './CurriculumExportDialog.vue'
import CurriculumAiDialog from './CurriculumAiDialog.vue'
import RecordTasksDialog from '../components/RecordTasksDialog.vue'
import type { RecordTaskRow, RecordVersionRow } from '../components/RecordTasksDialog.vue'
import type { AiTaskProgress } from '../types'
import { taskStatusLabel, taskTypeLabel } from '../ai'
import {
  CURRICULUM_AI_EDIT_FIELDS,
  CURRICULUM_FORM_OPTIONS,
  CURRICULUM_STATUS_OPTIONS,
  applyCurriculumAiPatch,
  applyCurriculumConflictChoice,
  applyCurriculumRevisedDraft,
  captureCurriculumAiSnapshot,
  captureCurriculumSelection,
  cloneCurriculumContent,
  cloneCurriculumDocument,
  curriculumAiSnapshotEquals,
  curriculumConflicts,
  curriculumContentEquals,
  curriculumDocumentEquals,
  curriculumDocumentView,
  curriculumErrorMessage,
  curriculumFieldLabel,
  curriculumValidationErrors,
  emptyCurriculumContent,
  formatCurriculumUpdatedAt,
  getCurriculumAiTaskProgress,
  getCurriculumDeliberation,
  getCurriculumVersion,
  isCurriculumIndeterminateError,
  isCurriculumVersionConflict,
  listCurriculumAiTasks,
  listCurriculumDeliberations,
  listCurriculumVersions,
  newCurriculumRecordId,
  previewCurriculumDeliberation,
  saveCurriculumDeliberation,
  validateCurriculumSelection,
  wholeCurriculumSelection,
  type CurriculumAiAdoptPayload,
  type CurriculumAiSelection,
  type CurriculumAiTaskSummary,
  type CurriculumConflict,
  type CurriculumContent,
  type CurriculumDocument,
  type CurriculumExportPreview,
  type CurriculumRecord,
  type CurriculumSaveOutcome,
  type CurriculumVersionDetail,
} from '../curriculum'

const props = defineProps<{
  recordId: string
  isNew: boolean
  initialDefaults?: CurriculumContent | null
  defaultAgeGroup?: string
  frozen?: boolean
  disabled?: boolean
  profileEpoch?: number
  /** Shell left-rail target (#d1-page-navigation); empty renders the local fallback column. */
  navigationTarget?: string
}>()

const emit = defineEmits<{
  (e: 'register-editor', owner: string | null, bridge: LeaveEditor | null): void
  (e: 'busy', payload: { owner: string; busy: boolean }): void
  (e: 'back'): void
}>()
const instanceId = newCurriculumRecordId()
const currentOwner = ref(
  `curriculum:${props.recordId}:${props.profileEpoch ?? 0}:${instanceId}`,
)
const form = ref<CurriculumContent>(emptyCurriculumContent())
const inlineCurriculumField = ref<keyof CurriculumContent | null>(null)
const baseline = ref<CurriculumContent>(emptyCurriculumContent())
const document = ref<CurriculumDocument | null>(null)
const baselineDocument = ref<CurriculumDocument | null>(null)
const version = ref(0)
const updatedAt = ref('')
const persisted = ref(false)
const loaded = ref(false)
const loading = ref(false)
const loadError = ref('')
const actionError = ref('')
const conflictNotice = ref('')
const pendingUnknown = ref<{
  expectedVersion: number
  content: CurriculumContent
  document: CurriculumDocument | null
} | null>(null)
const savePromise = ref<Promise<CurriculumSaveOutcome> | null>(null)
const editEpoch = ref(0)
const loadSeq = ref(0)
const lifecycle = ref(0)
const exportOpen = ref(false)
const preview = ref<CurriculumExportPreview | null>(null)
const previewPending = ref(false)
const previewStale = ref(false)
const exportBusy = ref(false)
const previewSeq = ref(0)
const latestSnapshot = ref<CurriculumRecord | null>(null)
const showLatestDetails = ref(false)
const aiOpen = ref(false)
const aiKind = ref<'review' | 'edit'>('review')
const aiSelection = ref<CurriculumAiSelection | null>(null)
const aiBusy = ref(false)
const lastSelections = ref<Record<string, CurriculumAiSelection>>({})
const lastSelectionModalToken = ref<Record<string, string>>({})
const lastSelectionField = ref('')
const wholeField = ref('lesson_original')
const INLINE_CURRICULUM_SOURCES: Partial<
  Record<keyof CurriculumContent, keyof CurriculumContent>
> = {
  lesson_revised: 'lesson_original',
  goals_adjustment: 'goals_original',
  preparation_adjustment: 'preparation_original',
  process_adjustment: 'process_original',
  reason: 'process_adjustment',
}
const inlineCurriculumSource = computed<keyof CurriculumContent | null>(() => {
  const field = inlineCurriculumField.value
  return field ? INLINE_CURRICULUM_SOURCES[field] ?? null : null
})
const inlineCurriculumSourceText = computed(() => {
  const field = inlineCurriculumSource.value
  return field ? String(form.value[field] ?? '') : ''
})
const inlineCurriculumRows = computed(() => {
  const field = inlineCurriculumField.value
  return field ? curriculumModalFieldRows(field) : 5
})
const composing = ref(false)
let compositionWaiters: Array<() => void> = []

// -- auxiliary "任务" panel: read-only AI tasks + saved-version history -----
// Every reopen refetches; a context/record switch resets the state so another
// record's rows can never appear here. The panel performs no writes.
const tasksOpen = ref(false)
type CurriculumTaskRow = RecordTaskRow & {
  reasoning?: string
  reasoningTruncated?: boolean
  reasoningUnavailable?: boolean
}
const taskRows = ref<CurriculumTaskRow[]>([])
const tasksLoading = ref(false)
const tasksError = ref('')
const versionRows = ref<RecordVersionRow[]>([])
const versionsLoading = ref(false)
const versionsError = ref('')
const selectedVersion = ref<number | null>(null)
const versionDetail = ref<CurriculumVersionDetail | null>(null)
const versionDetailLoading = ref(false)
const versionDetailError = ref('')
let tasksGeneration = 0
/**
 * Monotonic sequence for version-detail reads. Two clicks on different
 * versions share one tasksGeneration, so the generation alone cannot stop a
 * slow first response from overwriting the second selection's detail or
 * spinner. Every selection, refresh and reset bumps the sequence; only the
 * newest request may write those states.
 */
let versionRequestSeq = 0

function resetTasksPanelState(): void {
  tasksGeneration += 1
  versionRequestSeq += 1
  taskRows.value = []
  tasksLoading.value = false
  tasksError.value = ''
  versionRows.value = []
  versionsLoading.value = false
  versionsError.value = ''
  selectedVersion.value = null
  versionDetail.value = null
  versionDetailLoading.value = false
  versionDetailError.value = ''
}

async function loadTaskRows(recordId: string, generation: number): Promise<void> {
  try {
    const items: CurriculumAiTaskSummary[] = []
    let cursor: string | null = null
    let pages = 0
    do {
      const page = await listCurriculumAiTasks(recordId, {
        limit: 100,
        cursor: cursor ?? undefined,
      })
      if (generation !== tasksGeneration || recordId !== props.recordId) return
      items.push(...page.items)
      cursor = page.next_cursor
      pages += 1
    } while (cursor && pages < 100)
    if (generation !== tasksGeneration || recordId !== props.recordId) return
    taskRows.value = items.map((item) => ({
      key: item.task_id,
      typeLabel: taskTypeLabel(item.task_type) || item.task_type,
      status: item.status,
      statusLabel: taskStatusLabel(item.status),
      createdAt: formatCurriculumUpdatedAt(item.created_at),
    }))
    // Rows are readable immediately; the bounded diagnostic reads below never
    // block opening the history or regular editor work.
    if (generation === tasksGeneration) tasksLoading.value = false
    await loadTaskHistoryReasoning(recordId, generation, items)
  } catch (error) {
    if (generation !== tasksGeneration || recordId !== props.recordId) return
    tasksError.value = `AI 任务读取失败：${curriculumErrorMessage(error)}`
  } finally {
    if (generation === tasksGeneration) tasksLoading.value = false
  }
}

/** Bounded read of the provider cache for the newest history rows only. */
const TASK_HISTORY_REASONING_LIMIT = 5

function reasoningFields(data: AiTaskProgress): Pick<
  CurriculumTaskRow,
  'reasoning' | 'reasoningTruncated' | 'reasoningUnavailable'
> {
  const text =
    data.available && typeof data.reasoning === 'string' ? data.reasoning : ''
  if (text.trim() === '') {
    return {
      reasoning: undefined,
      reasoningTruncated: false,
      reasoningUnavailable: true,
    }
  }
  return {
    reasoning: text,
    reasoningTruncated: data.truncated === true,
    reasoningUnavailable: false,
  }
}

async function loadTaskHistoryReasoning(
  recordId: string,
  generation: number,
  items: CurriculumAiTaskSummary[],
): Promise<void> {
  // The provider cache is bounded to the current plus one previous attempt;
  // only the newest few rows can still have text. Never poll history.
  for (const item of items.slice(0, TASK_HISTORY_REASONING_LIMIT)) {
    let data: AiTaskProgress
    try {
      data = await getCurriculumAiTaskProgress(recordId, item.task_id)
    } catch {
      // A failed/expired read is not evidence of empty text; leave it unstated.
      continue
    }
    if (generation !== tasksGeneration || recordId !== props.recordId) return
    if (data.task_id !== item.task_id) continue
    taskRows.value = taskRows.value.map((row) =>
      row.key === item.task_id ? { ...row, ...reasoningFields(data) } : row,
    )
  }
}

async function loadVersionRows(recordId: string, generation: number): Promise<void> {
  try {
    const data = await listCurriculumVersions(recordId)
    if (generation !== tasksGeneration || recordId !== props.recordId) return
    versionRows.value = data.items.map((item) => ({
      version: item.version,
      savedAt: formatCurriculumUpdatedAt(item.saved_at),
    }))
  } catch (error) {
    if (generation !== tasksGeneration || recordId !== props.recordId) return
    versionsError.value = `版本历史读取失败：${curriculumErrorMessage(error)}`
  } finally {
    if (generation === tasksGeneration) versionsLoading.value = false
  }
}

function refreshTasksPanel(): void {
  if (props.isNew) {
    // A never-saved draft has no record identity yet; the panel stays empty
    // instead of guessing a server history that cannot exist.
    resetTasksPanelState()
    return
  }
  const generation = ++tasksGeneration
  const recordId = props.recordId
  versionRequestSeq += 1
  selectedVersion.value = null
  versionDetail.value = null
  versionDetailError.value = ''
  // A refresh retires any in-flight version read; the retired request's
  // finally is sequence-guarded, so the spinner must be cleared here.
  versionDetailLoading.value = false
  tasksLoading.value = true
  versionsLoading.value = true
  tasksError.value = ''
  versionsError.value = ''
  void loadTaskRows(recordId, generation)
  void loadVersionRows(recordId, generation)
}

async function selectRecordVersion(nextVersion: number): Promise<void> {
  if (props.isNew) return
  const recordId = props.recordId
  const generation = tasksGeneration
  const request = ++versionRequestSeq
  versionDetail.value = null
  versionDetailError.value = ''
  selectedVersion.value = nextVersion
  versionDetailLoading.value = true
  const stillCurrent = (): boolean =>
    request === versionRequestSeq
    && generation === tasksGeneration
    && recordId === props.recordId
  try {
    const detail = await getCurriculumVersion(recordId, nextVersion)
    if (!stillCurrent()) return
    if (detail.version !== nextVersion) {
      versionDetailError.value = '版本回执与所选版本不一致，请重新选择'
      return
    }
    versionDetail.value = detail
  } catch (error) {
    if (!stillCurrent()) return
    versionDetailError.value = `版本内容读取失败：${curriculumErrorMessage(error)}`
  } finally {
    if (request === versionRequestSeq && generation === tasksGeneration) {
      versionDetailLoading.value = false
    }
  }
}

function curriculumVersionStatusText(value: string): string {
  if (value === 'adjusted') return '有所调整'
  if (value === 'unchanged') return '保持原设计不变'
  return '未选择'
}

function curriculumVersionFormText(content: CurriculumContent): string {
  if (content.activity_form !== 'other') {
    const option = CURRICULUM_FORM_OPTIONS.find(
      (item) => item.value === content.activity_form,
    )
    return option ? option.label : content.activity_form || '未选择'
  }
  const other = content.activity_form_other.trim()
  return other ? `其他：${other}` : '其他（未填写）'
}

const CURRICULUM_VERSION_GROUPS: Array<{
  label: string
  rows: Array<{ label: string; key: keyof CurriculumContent; long?: boolean }>
}> = [
  {
    label: '基本信息',
    rows: [
      { label: '活动名称', key: 'activity_name' },
      { label: '活动时间', key: 'activity_date' },
      { label: '活动形式', key: 'activity_form' },
      { label: '园所', key: 'institution' },
      { label: '班级', key: 'class_name' },
      { label: '幼儿人数', key: 'child_count' },
      { label: '组织者', key: 'organizer' },
      { label: '记录人', key: 'recorder' },
    ],
  },
  {
    label: '活动目标',
    rows: [
      { label: '目标原稿', key: 'goals_original', long: true },
      { label: '目标修订状态', key: 'goals_status' },
      { label: '目标调整', key: 'goals_adjustment', long: true },
    ],
  },
  {
    label: '活动准备',
    rows: [
      { label: '准备原稿', key: 'preparation_original', long: true },
      { label: '准备修订状态', key: 'preparation_status' },
      { label: '准备调整', key: 'preparation_adjustment', long: true },
    ],
  },
  {
    label: '活动过程',
    rows: [
      { label: '过程原稿', key: 'process_original', long: true },
      { label: '过程调整', key: 'process_adjustment', long: true },
    ],
  },
  {
    label: '调整理由',
    rows: [{ label: '调整理由', key: 'reason', long: true }],
  },
  {
    label: '教案正文',
    rows: [
      { label: '原稿教案', key: 'lesson_original', long: true },
      { label: '二次稿', key: 'lesson_revised', long: true },
    ],
  },
]

function curriculumVersionRowText(
  content: CurriculumContent,
  row: { label: string; key: keyof CurriculumContent },
): string {
  if (row.key === 'activity_form') return curriculumVersionFormText(content)
  if (row.key === 'goals_status' || row.key === 'preparation_status') {
    return curriculumVersionStatusText(String(content[row.key]))
  }
  const value = String(content[row.key] ?? '')
  return value.trim() ? value : '（空）'
}

/**
 * Teacher-legible rows of the retained structured document. The flat form
 * stays primary; these sections surface the saved 原稿/二次稿 block
 * paragraphs (with their source quotes) that the flat fields do not carry.
 */
const curriculumVersionDocument = computed(() =>
  curriculumDocumentView(versionDetail.value?.document),
)

type CurriculumModalKind =
  | 'basic'
  | 'lesson_original'
  | 'goals'
  | 'preparation'
  | 'process'
  | 'reason'
  | 'lesson_revised'

interface CurriculumModalDraft {
  kind: CurriculumModalKind
  token: string
  recordId: string
  version: number
  profileEpoch: number
  label: string
  fields: Array<keyof CurriculumContent>
  copy: Record<string, string>
  snapshot: Record<string, string>
}

const canEditRecord = computed(() => !props.frozen && !props.disabled)
const curriculumModal = ref<CurriculumModalDraft | null>(null)
const curriculumModalOpen = computed({
  get: () => curriculumModal.value !== null,
  set: (value: boolean) => {
    if (!value && curriculumModal.value) closeCurriculumModal()
  },
})
let curriculumModalSeq = 0
let curriculumModalReturnFocus: HTMLElement | null = null
const curriculumModalDirty = computed(() => {
  const modal = curriculumModal.value
  return modal ? curriculumModalHasChanges(modal) : false
})
const canEdit = computed(
  () => canEditRecord.value && curriculumModal.value === null,
)
const isDirty = computed(
  () =>
    loaded.value &&
    (!curriculumContentEquals(form.value, baseline.value) ||
      !curriculumDocumentEquals(document.value, baselineDocument.value)),
)
const conflicts = computed(() => curriculumConflicts(form.value))
const pageBusy = computed(
  () => savePromise.value !== null || exportBusy.value || aiBusy.value,
)
const canMutate = computed(() => canEdit.value && !pageBusy.value)
const statusText = computed(() => {
  if (loadError.value) return '读取失败'
  if (aiBusy.value) return 'AI 生成中'
  if (pendingUnknown.value) return '保存结果待核对'
  if (isDirty.value) return '有未保存修改'
  if (persisted.value) return '已保存'
  return '新草稿'
})
const lastSelectionSummary = computed(() => {
  const field = lastSelectionField.value
  const selection = field ? lastSelections.value[field] : null
  if (!selection) return '尚未在正文中选择文字'
  const text = selection.text || '（空栏）'
  return `${curriculumFieldLabel(field)} · ${
    text.length > 40 ? `${text.slice(0, 40)}…` : text
  }`
})
const latestDetailFields = computed(() => {
  const value = latestSnapshot.value?.content
  if (!value) return []
  return [
    { label: '目标原稿', value: value.goals_original },
    { label: '目标调整', value: value.goals_adjustment },
    { label: '准备原稿', value: value.preparation_original },
    { label: '准备调整', value: value.preparation_adjustment },
    { label: '过程原稿', value: value.process_original },
    { label: '过程调整', value: value.process_adjustment },
    { label: '调整理由', value: value.reason },
    { label: '原稿教案', value: value.lesson_original },
    { label: '二次修改', value: value.lesson_revised },
  ]
})
const CURRICULUM_MODAL_FIELDS: Record<
  CurriculumModalKind,
  Array<keyof CurriculumContent>
> = {
  basic: [
    'activity_name',
    'activity_date',
    'activity_form',
    'activity_form_other',
    'institution',
    'class_name',
    'child_count',
    'organizer',
    'recorder',
  ],
  lesson_original: ['lesson_original'],
  goals: ['goals_original', 'goals_status', 'goals_adjustment'],
  preparation: [
    'preparation_original',
    'preparation_status',
    'preparation_adjustment',
  ],
  process: ['process_original', 'process_adjustment'],
  reason: ['reason'],
  lesson_revised: ['lesson_revised'],
}

const CURRICULUM_MODAL_LABELS: Record<CurriculumModalKind, string> = {
  basic: '编辑基本信息',
  lesson_original: '编辑原稿教案',
  goals: '编辑活动目标',
  preparation: '编辑活动准备',
  process: '编辑活动过程',
  reason: '编辑调整理由',
  lesson_revised: '编辑二次稿',
}

/** 2026-11-19 left split column: one read/edit entry per deliberation section. */
const CURRICULUM_NAV_SECTIONS: Array<{
  key: CurriculumModalKind
  label: string
}> = [
  { key: 'lesson_original', label: '原稿教案' },
  { key: 'basic', label: '基本信息' },
  { key: 'goals', label: '活动目标' },
  { key: 'preparation', label: '活动准备' },
  { key: 'process', label: '活动过程' },
  { key: 'reason', label: '调整理由' },
  { key: 'lesson_revised', label: '二次稿' },
]

const curriculumSectionAnchors = new Map<CurriculumModalKind, HTMLElement>()

function setCurriculumSectionAnchor(
  key: CurriculumModalKind,
  el: unknown,
): void {
  if (el) {
    curriculumSectionAnchors.set(key, el as HTMLElement)
  } else {
    curriculumSectionAnchors.delete(key)
  }
}

/** Read switching: scroll the main sheet to the section row. */
function scrollToCurriculumSection(key: CurriculumModalKind): void {
  const el = curriculumSectionAnchors.get(key)
  if (el && typeof el.scrollIntoView === 'function') {
    el.scrollIntoView({ block: 'start' })
  }
}

function curriculumModalHasChanges(
  modal: CurriculumModalDraft,
): boolean {
  return modal.fields.some(
    (field) => modal.copy[field] !== modal.snapshot[field],
  )
}

function curriculumModalStillCurrent(
  modal: CurriculumModalDraft,
): boolean {
  if (curriculumModal.value?.token !== modal.token) return false
  if (modal.recordId !== props.recordId) return false
  if (modal.version !== version.value) return false
  if (modal.profileEpoch !== (props.profileEpoch ?? 0)) return false
  if (pendingUnknown.value) return false
  return true
}

function curriculumModalSectionUnchanged(
  modal: CurriculumModalDraft,
): boolean {
  if (!loaded.value) return false
  return modal.fields.every(
    (field) =>
      String(form.value[field] ?? '') === modal.snapshot[field],
  )
}

function openCurriculumModal(kind: CurriculumModalKind): void {
  if (!canEditRecord.value || curriculumModal.value) return
  if (!loaded.value) return
  if (pendingUnknown.value) {
    ElMessage.warning('保存结果待核对：请先处理原保存再编辑')
    return
  }
  if (aiOpen.value || aiBusy.value) {
    ElMessage.warning(
      'AI 任务正在生成或候选尚未处理：请先完成或关闭后再编辑',
    )
    return
  }
  if (
    savePromise.value ||
    exportBusy.value ||
    previewPending.value
  ) {
    ElMessage.warning('保存、预览或导出进行中：请等待结果后再编辑')
    return
  }
  const fields = CURRICULUM_MODAL_FIELDS[kind]
  const copy: Record<string, string> = {}
  for (const field of fields) {
    copy[field] = String(form.value[field] ?? '')
  }
  curriculumModalReturnFocus =
    typeof globalThis.document !== 'undefined' &&
    typeof HTMLElement !== 'undefined' &&
    globalThis.document.activeElement instanceof HTMLElement
      ? globalThis.document.activeElement
      : null
  curriculumModal.value = {
    kind,
    token: `curriculum-modal-${props.recordId}-${++curriculumModalSeq}`,
    recordId: props.recordId,
    version: version.value,
    profileEpoch: props.profileEpoch ?? 0,
    label: CURRICULUM_MODAL_LABELS[kind],
    fields,
    copy,
    snapshot: { ...copy },
  }
}

function setCurriculumModalField(
  field: keyof CurriculumContent,
  value: unknown,
): void {
  const modal = curriculumModal.value
  if (!modal) return
  modal.copy = {
    ...modal.copy,
    [field]: value == null ? '' : String(value),
  }
}

async function confirmCurriculumModal(): Promise<void> {
  const modal = curriculumModal.value
  if (!modal || !canEditRecord.value) return
  await settleComposition()
  if (curriculumModal.value?.token !== modal.token) return
  if (!canEditRecord.value) {
    ElMessage.warning(
      '页面已进入关闭或只读状态：弹窗内容保留，未填入草稿',
    )
    return
  }
  if (!curriculumModalStillCurrent(modal)) {
    ElMessage.warning(
      '记录、版本或本地档案已变化：弹窗内容保留，请取消后重新打开',
    )
    return
  }
  if (!curriculumModalSectionUnchanged(modal)) {
    ElMessage.warning(
      '该栏正文已发生变化：弹窗内容保留，请取消后重新打开',
    )
    return
  }
  if (!applyCurriculumModalDraft(modal, false)) return
  closeCurriculumModal()
  ElMessage.info(`${modal.label}已填入草稿，尚未保存`)
}

function applyCurriculumModalDraft(
  modal: CurriculumModalDraft,
  notify = true,
): boolean {
  if (!canEditRecord.value) return false
  if (curriculumModal.value?.token !== modal.token) return false
  if (!curriculumModalStillCurrent(modal)) {
    ElMessage.warning(
      '记录、版本或本地档案已变化：未填入，请取消后重新打开',
    )
    return false
  }
  if (!curriculumModalSectionUnchanged(modal)) {
    ElMessage.warning(
      '该栏正文已发生变化：未填入，请取消后重新打开',
    )
    return false
  }
  const before = cloneCurriculumContent(form.value)
  const revisionTouched = [
    'goals_adjustment',
    'preparation_adjustment',
    'process_adjustment',
  ].some((field) =>
    modal.fields.includes(field as keyof CurriculumContent),
  )
  for (const field of modal.fields) {
    if (modal.copy[field] !== modal.snapshot[field]) {
      setField(field, modal.copy[field])
    }
  }
  if (revisionTouched) {
    const after = cloneCurriculumContent(form.value)
    form.value = applyCurriculumRevisedDraft(after, before, document.value)
  }
  closeCurriculumModal()
  if (notify) {
    ElMessage.info(`${modal.label}已填入草稿，尚未保存`)
  }
  return true
}

function closeCurriculumModal(): void {
  curriculumModal.value = null
  const target = curriculumModalReturnFocus
  curriculumModalReturnFocus = null
  if (target) {
    void nextTick().then(() => {
      try {
        target.focus()
      } catch {
        // The trigger may have been unmounted by a page change.
      }
    })
  }
}

function beforeCurriculumModalClose(done: () => void): void {
  closeCurriculumModal()
  done()
}

function isCurriculumAiField(field: string): boolean {
  return CURRICULUM_AI_EDIT_FIELDS.some((item) => item.field === field)
}

function curriculumModalFieldRows(field: string): number {
  if (
    field === 'lesson_original' ||
    field === 'lesson_revised' ||
    field === 'process_original' ||
    field === 'process_adjustment'
  ) {
    return 10
  }
  if (
    field === 'goals_original' ||
    field === 'goals_adjustment' ||
    field === 'preparation_original' ||
    field === 'preparation_adjustment'
  ) {
    return 7
  }
  return 4
}

function openCurriculumModalAi(
  field: keyof CurriculumContent,
  whole = false,
): void {
  const modal = curriculumModal.value
  if (!modal) return
  if (!canEditRecord.value) {
    ElMessage.warning(
      '页面已进入关闭或只读状态：未填回，弹窗内容保留',
    )
    return
  }
  if (!isCurriculumAiField(field) || !modal.fields.includes(field)) {
    ElMessage.warning('当前栏不支持 AI 局部修改')
    return
  }
  if (
    pendingUnknown.value ||
    savePromise.value ||
    exportBusy.value ||
    previewPending.value ||
    aiBusy.value
  ) {
    ElMessage.warning('保存、AI 或导出进行中：请等待结果后再修改')
    return
  }
  if (!curriculumModalStillCurrent(modal)) {
    ElMessage.warning(
      '记录、版本或本地档案已变化：未填回，请取消后重新打开',
    )
    return
  }
  if (!curriculumModalSectionUnchanged(modal)) {
    ElMessage.warning(
      '该栏正文已发生变化：未填回，请取消后重新打开',
    )
    return
  }
  const fieldText = modal.copy[field] ?? ''
  let selection: CurriculumAiSelection | null = null
  if (whole) {
    selection = {
      field,
      start: 0,
      end: fieldText.length,
      text: fieldText,
    }
  } else {
    if (lastSelectionModalToken.value[field] !== modal.token) {
      ElMessage.warning('请先在当前弹窗的正文中选中要修改的文字')
      return
    }
    const candidate = lastSelections.value[field] ?? null
    if (!candidate) {
      ElMessage.warning('请先在当前弹窗的正文中选中要修改的文字')
      return
    }
    if (candidate.text === '') {
      ElMessage.warning('请选择要修改的文字，或使用「整栏修改」')
      return
    }
    const content = {
      ...form.value,
      [field]: fieldText,
    } as CurriculumContent
    const selectionError = validateCurriculumSelection(
      content,
      candidate,
    )
    if (selectionError) {
      ElMessage.warning(selectionError)
      return
    }
    selection = candidate
  }
  if (!applyCurriculumModalDraft(modal, false)) return
  ElMessage.info('已填回草稿，尚未保存；AI 候选仍需明确采用')
  aiKind.value = 'edit'
  aiSelection.value = selection
  aiOpen.value = true
}

function displayCurriculumText(value: string): string {
  return value.trim() === '' ? '（尚未填写）' : value
}

function curriculumFormLabel(value: string): string {
  return (
    CURRICULUM_FORM_OPTIONS.find((item) => item.value === value)?.label ??
    (value || '（未选择）')
  )
}

function curriculumStatusLabel(value: string): string {
  return (
    CURRICULUM_STATUS_OPTIONS.find((item) => item.value === value)?.label ??
    '未选择'
  )
}

function releaseComposition(): void {
  composing.value = false
  const waiters = compositionWaiters.splice(0)
  for (const resolve of waiters) resolve()
}

async function settleComposition(): Promise<void> {
  if (composing.value) {
    await new Promise<void>((resolve) => {
      compositionWaiters.push(resolve)
    })
  }
  await nextTick()
  await new Promise<void>((resolve) => setTimeout(resolve, 0))
}

function onCompositionStart(): void {
  composing.value = true
}

function onCompositionEnd(): void {
  composing.value = false
  void nextTick().then(() => {
    const waiters = compositionWaiters.splice(0)
    for (const resolve of waiters) resolve()
  })
}

function setField(field: keyof CurriculumContent, value: unknown): void {
  const text = typeof value === 'string' ? value : ''
  form.value = { ...form.value, [field]: text }
  editEpoch.value += 1
}

function hasConflict(key: 'goals' | 'preparation'): boolean {
  return conflicts.value.some((item) => item.key === key)
}

function applyConflict(conflict: CurriculumConflict, choice: 'keep' | 'clear'): void {
  form.value = applyCurriculumConflictChoice(form.value, conflict, choice)
  editEpoch.value += 1
}
async function load(): Promise<void> {
  const seq = ++loadSeq.value
  const generation = lifecycle.value
  loading.value = true
  loadError.value = ''
  actionError.value = ''
  conflictNotice.value = ''
  pendingUnknown.value = null
  latestSnapshot.value = null
  previewPending.value = false
  try {
    let content: CurriculumContent
    let nextDocument: CurriculumDocument | null = null
    let nextVersion = 0
    let nextUpdatedAt = ''
    let nextPersisted = false
    if (props.isNew) {
      if (props.initialDefaults) {
        content = cloneCurriculumContent(props.initialDefaults)
      } else {
        const listed = await listCurriculumDeliberations()
        if (seq !== loadSeq.value || generation !== lifecycle.value) return
        content = cloneCurriculumContent(listed.defaults)
      }
    } else {
      const record = await getCurriculumDeliberation(props.recordId)
      if (seq !== loadSeq.value || generation !== lifecycle.value) return
      content = record.content
      nextDocument = record.document
      nextVersion = record.version
      nextUpdatedAt = record.updated_at
      nextPersisted = true
    }
    if (seq !== loadSeq.value || generation !== lifecycle.value) return
    form.value = content
    baseline.value = cloneCurriculumContent(content)
    document.value = cloneCurriculumDocument(nextDocument)
    baselineDocument.value = cloneCurriculumDocument(nextDocument)
    version.value = nextVersion
    updatedAt.value = nextUpdatedAt
    persisted.value = nextPersisted
    loaded.value = true
  } catch (error) {
    if (seq !== loadSeq.value || generation !== lifecycle.value) return
    loadError.value = `读取失败：${curriculumErrorMessage(error)}`
  } finally {
    if (seq === loadSeq.value && generation === lifecycle.value) {
      loading.value = false
    }
  }
}
function invalidatePreview(): void {
  previewPending.value = false
  previewSeq.value += 1
  preview.value = null
  exportOpen.value = false
}

function markVersionConflict(message: string): void {
  invalidatePreview()
  previewStale.value = true
  latestSnapshot.value = null
  conflictNotice.value = message
  actionError.value = message
}

async function resolveConflictsForAction(): Promise<boolean> {
  let pending = curriculumConflicts(form.value)
  while (pending.length > 0) {
    const conflict = pending[0]
    try {
      await ElMessageBox.confirm(
        `${conflict.label}已填写调整内容，但修订状态为“保持原设计不变”。请选择如何处理；关闭对话框会保留输入且不继续保存。`,
        '核对修订状态',
        {
          confirmButtonText: '改为有所调整（保留文字）',
          cancelButtonText: '清空调整内容',
          distinguishCancelAndClose: true,
          closeOnClickModal: false,
          type: 'warning',
        },
      )
      applyConflict(conflict, 'keep')
    } catch (action) {
      if (action === 'cancel') {
        applyConflict(conflict, 'clear')
      } else {
        return false
      }
    }
    pending = curriculumConflicts(form.value)
  }
  return true
}

function outcomeMessage(outcome: CurriculumSaveOutcome): string {
  if (outcome === 'conflict') {
    return actionError.value || '内容版本冲突：已保留当前输入'
  }
  if (outcome === 'indeterminate') {
    return actionError.value || '保存结果未知：已保留输入'
  }
  if (outcome === 'failed') {
    return actionError.value || '保存失败：已保留输入'
  }
  return ''
}
async function saveInternal(
  generation: number,
  forceNew: boolean,
): Promise<CurriculumSaveOutcome> {
  if (generation !== lifecycle.value) return 'indeterminate'
  if (!loaded.value) return 'unchanged'
  if (pendingUnknown.value) {
    actionError.value =
      '原保存结果待核对：请重试原保存或核对已保存内容，不能另起普通保存'
    return 'indeterminate'
  }
  if (curriculumConflicts(form.value).length > 0) {
    actionError.value =
      '活动目标或活动准备的修订状态与调整内容冲突：请先明确处理'
    return 'failed'
  }
  const validation = curriculumValidationErrors(form.value)
  if (validation.length > 0) {
    actionError.value = validation[0]
    return 'failed'
  }
  if (
    curriculumContentEquals(form.value, baseline.value) &&
    curriculumDocumentEquals(document.value, baselineDocument.value) &&
    (persisted.value || !forceNew)
  ) {
    return 'unchanged'
  }
  const snapshot = cloneCurriculumContent(form.value)
  const snapshotDocument = cloneCurriculumDocument(document.value)
  const expectedVersion = version.value
  try {
    const result = await saveCurriculumDeliberation(
      props.recordId,
      expectedVersion,
      snapshot,
      snapshotDocument,
    )
    if (generation !== lifecycle.value) return 'indeterminate'
    const savedDocument = cloneCurriculumDocument(result.document)
    version.value = result.version
    baseline.value = snapshot
    document.value = savedDocument
    baselineDocument.value = cloneCurriculumDocument(savedDocument)
    updatedAt.value = result.updated_at
    persisted.value = true
    actionError.value = ''
    conflictNotice.value = ''
    return 'saved'
  } catch (error) {
    if (generation !== lifecycle.value) return 'indeterminate'
    if (isCurriculumVersionConflict(error)) {
      markVersionConflict(
        '内容版本冲突：已保留当前输入；请读取最新版本核对后再保存',
      )
      return 'conflict'
    }
    if (isCurriculumIndeterminateError(error)) {
      pendingUnknown.value = {
        expectedVersion,
        content: snapshot,
        document: snapshotDocument,
      }
      actionError.value =
        '保存结果未知：已保留输入；请重试原保存或核对已保存内容'
      return 'indeterminate'
    }
    actionError.value = `保存失败：${curriculumErrorMessage(error)}`
    return 'failed'
  }
}
function editInlineCurriculumField(field: keyof CurriculumContent): void {
  if (!canEdit.value || props.frozen) return
  inlineCurriculumField.value = field
  void nextTick().then(() => {
    const host = globalThis.document?.querySelector(
      '[data-d1="curriculum-inline-wide-input"]',
    ) as HTMLElement | null
    const input = host?.matches('textarea,input')
      ? host
      : host?.querySelector('textarea,input') as HTMLElement | null
    host?.scrollIntoView?.({ block: 'nearest' })
    input?.focus()
  })
}
function setInlineCurriculumValue(field: keyof CurriculumContent, value: string): void {
  const before = cloneCurriculumContent(form.value)
  setField(field, value)
  if (field === 'goals_adjustment' || field === 'preparation_adjustment' || field === 'process_adjustment') {
    form.value = applyCurriculumRevisedDraft(cloneCurriculumContent(form.value), before, document.value)
  }
  scheduleCurriculumAutoSave()
}
function finishInlineCurriculumField(): void {
  if (inlineCurriculumField.value === null) return
  inlineCurriculumField.value = null
  scheduleCurriculumAutoSave()
  if (canMutate.value && isDirty.value && conflicts.value.length === 0) {
    void saveCurrent(false)
  }
}

async function clearCurrentCurriculum(): Promise<void> {
  if (props.frozen || props.disabled || !loaded.value) return
  try {
    await ElMessageBox.confirm(
      '清空当前这份课程审议的正文并保存为新版本？其它记录、历史版本和已导出文件不会被删除。',
      '清空当前课程审议',
      { confirmButtonText: '清空并保存', cancelButtonText: '取消', type: 'warning' },
    )
  } catch {
    return
  }
  form.value = emptyCurriculumContent()
  document.value = null
  editEpoch.value += 1
  clearCurriculumAutoTimer()
  const outcome = await saveCurrent(false)
  if (outcome === 'saved') {
    ElMessage.success('已清空当前课程审议并保存为新版本；历史版本和其它记录保留')
  } else if (outcome === 'unchanged') {
    ElMessage.info('当前内容已经为空')
  } else {
    ElMessage.warning('清空内容已保留在编辑区，但保存未完成；请按页面提示处理')
  }
}

function saveCurrent(forceNew = false): Promise<CurriculumSaveOutcome> {
  if (savePromise.value) return savePromise.value
  const generation = lifecycle.value
  const promise = saveInternal(generation, forceNew).finally(() => {
    if (generation === lifecycle.value) savePromise.value = null
  })
  savePromise.value = promise
  return promise
}

async function retryUnknownSave(): Promise<void> {
  const pending = pendingUnknown.value
  if (!pending || !canEdit.value || savePromise.value) return
  const generation = lifecycle.value
  const promise = (async (): Promise<CurriculumSaveOutcome> => {
    try {
      const result = await saveCurriculumDeliberation(
        props.recordId,
        pending.expectedVersion,
        pending.content,
        pending.document,
      )
      if (generation !== lifecycle.value) return 'indeterminate'
      version.value = result.version
      baseline.value = pending.content
      document.value = cloneCurriculumDocument(result.document)
      baselineDocument.value = cloneCurriculumDocument(result.document)
      updatedAt.value = result.updated_at
      persisted.value = true
      pendingUnknown.value = null
      latestSnapshot.value = null
      actionError.value = ''
      conflictNotice.value = ''
      ElMessage.success(
        isDirty.value
          ? '原保存已确认；保存期间的新输入仍保留，请再次保存'
          : '原保存已确认',
      )
      return 'saved'
    } catch (error) {
      if (generation !== lifecycle.value) return 'indeterminate'
      if (isCurriculumVersionConflict(error)) {
        markVersionConflict(
          '重试遇到版本冲突：已保留输入和原保存内容；请读取最新版本核对',
        )
        return 'conflict'
      }
      if (isCurriculumIndeterminateError(error)) {
        actionError.value = '原保存重试结果仍未知：请再次重试或核对已保存内容'
        return 'indeterminate'
      }
      actionError.value = `原保存重试失败：${curriculumErrorMessage(error)}`
      return 'failed'
    }
  })()
  savePromise.value = promise
  try {
    await promise
  } finally {
    if (generation === lifecycle.value) savePromise.value = null
  }
}
async function checkUnknownSaved(): Promise<void> {
  const pending = pendingUnknown.value
  if (!pending || !canEdit.value) return
  const generation = lifecycle.value
  try {
    const latest = await getCurriculumDeliberation(props.recordId)
    if (generation !== lifecycle.value) return
    if (
      latest.version >= pending.expectedVersion + 1 &&
      curriculumContentEquals(latest.content, pending.content) &&
      curriculumDocumentEquals(latest.document, pending.document)
    ) {
      version.value = latest.version
      baseline.value = pending.content
      document.value = cloneCurriculumDocument(latest.document)
      baselineDocument.value = cloneCurriculumDocument(latest.document)
      updatedAt.value = latest.updated_at
      persisted.value = true
      pendingUnknown.value = null
      latestSnapshot.value = null
      actionError.value = ''
      conflictNotice.value = ''
      ElMessage.success(
        isDirty.value
          ? '已核对：原保存已写入；当前新输入仍保留，请再次保存'
          : '已核对：原保存已写入',
      )
      return
    }
    if (latest.version === pending.expectedVersion) {
      actionError.value = '尚未发现原保存写入：可重试原保存'
      return
    }
    latestSnapshot.value = latest
    conflictNotice.value =
      `服务器已有版本 ${latest.version}；已保留当前输入，请核对后再保存`
    actionError.value = conflictNotice.value
  } catch (error) {
    if (generation !== lifecycle.value) return
    actionError.value = `核对失败：${curriculumErrorMessage(error)}`
  }
}
async function refreshLatest(): Promise<void> {
  if (!canEdit.value) return
  const generation = lifecycle.value
  try {
    const latest = await getCurriculumDeliberation(props.recordId)
    if (generation !== lifecycle.value) return
    invalidatePreview()
    previewStale.value = true
    latestSnapshot.value = latest
    conflictNotice.value =
      `服务器已有版本 ${latest.version}：请核对最新已保存内容后再决定保存基准`
    actionError.value = conflictNotice.value
    ElMessage.info('已读取最新版本，请核对后选择保存基准')
  } catch (error) {
    if (generation !== lifecycle.value) return
    actionError.value = `读取最新版本失败：${curriculumErrorMessage(error)}`
  }
}
async function useLatestAsBase(): Promise<void> {
  const latest = latestSnapshot.value
  if (!latest || !canEdit.value) return
  try {
    await ElMessageBox.confirm(
      `将以服务器版本 ${latest.version} 作为再次保存的基准；当前输入保留，再次保存会覆盖该版本。继续吗？`,
      '核对最新版本',
      {
        confirmButtonText: '以最新版本为基准',
        cancelButtonText: '取消',
        type: 'warning',
      },
    )
  } catch {
    return
  }
  if (
    !latestSnapshot.value ||
    latestSnapshot.value.version !== latest.version
  ) {
    return
  }
  version.value = latest.version
  baseline.value = cloneCurriculumContent(latest.content)
  baselineDocument.value = cloneCurriculumDocument(latest.document)
  updatedAt.value = latest.updated_at
  persisted.value = true
  pendingUnknown.value = null
  latestSnapshot.value = null
  conflictNotice.value = ''
  actionError.value = ''
  previewStale.value = false
  editEpoch.value += 1
  invalidatePreview()
  ElMessage.success(
    '已以最新版本为保存基准；当前输入保留，请核对并再次保存',
  )
}

async function adoptLatest(): Promise<void> {
  const latest = latestSnapshot.value
  if (!latest || !canEdit.value) return
  try {
    await ElMessageBox.confirm(
      `采用服务器版本 ${latest.version} 会放弃当前未保存的输入，并载入最新已保存内容。继续吗？`,
      '采用服务器内容',
      {
        confirmButtonText: '采用服务器内容',
        cancelButtonText: '取消',
        type: 'warning',
      },
    )
  } catch {
    return
  }
  if (
    !latestSnapshot.value ||
    latestSnapshot.value.version !== latest.version
  ) {
    return
  }
  form.value = cloneCurriculumContent(latest.content)
  baseline.value = cloneCurriculumContent(latest.content)
  document.value = cloneCurriculumDocument(latest.document)
  baselineDocument.value = cloneCurriculumDocument(latest.document)
  version.value = latest.version
  updatedAt.value = latest.updated_at
  persisted.value = true
  pendingUnknown.value = null
  latestSnapshot.value = null
  conflictNotice.value = ''
  actionError.value = ''
  previewStale.value = false
  editEpoch.value += 1
  invalidatePreview()
  ElMessage.info('已采用服务器最新内容')
}

function closeLatestReview(): void {
  latestSnapshot.value = null
}

function setFieldSelection(
  field: string,
  start: number,
  end: number,
): string {
  const modal = curriculumModal.value
  const inModal = Boolean(
    modal &&
      modal.fields.includes(field as keyof CurriculumContent),
  )
  const source = inModal && modal
    ? modal.copy[field] ?? ''
    : String(form.value[field as keyof CurriculumContent] ?? '')
  const content = {
    ...form.value,
    [field]: source,
  } as CurriculumContent
  const captured = captureCurriculumSelection(
    content,
    field,
    start,
    end,
  )
  if (captured.selection) {
    lastSelections.value = {
      ...lastSelections.value,
      [field]: captured.selection,
    }
    lastSelectionField.value = field
    if (inModal && modal) {
      lastSelectionModalToken.value = {
        ...lastSelectionModalToken.value,
        [field]: modal.token,
      }
    } else {
      const next = { ...lastSelectionModalToken.value }
      delete next[field]
      lastSelectionModalToken.value = next
    }
  } else if (inModal && modal) {
    const next = { ...lastSelectionModalToken.value }
    delete next[field]
    lastSelectionModalToken.value = next
  }
  return captured.error
}

function rememberSelectionEvent(event: Event): void {
  const target = event.target as {
    selectionStart?: number
    selectionEnd?: number
    closest?: (selector: string) => Element | null
  } | null
  if (
    !target ||
    typeof target.selectionStart !== 'number' ||
    typeof target.selectionEnd !== 'number' ||
    typeof target.closest !== 'function'
  ) {
    return
  }
  const holder = target.closest(
    '[data-curriculum-field]',
  ) as HTMLElement | null
  const field = holder?.dataset.curriculumField ?? ''
  if (!field) return
  setFieldSelection(field, target.selectionStart, target.selectionEnd)
}

function openEditAiFromSelection(): void {
  if (!canMutate.value) return
  if (!lastSelectionField.value) {
    ElMessage.warning('请先在正文中选择要修改的文字，或使用「整栏修改」')
    return
  }
  openEditAi(lastSelectionField.value)
}

function rememberSelection(field: string, event: Event): void {
  const target = event.target as HTMLTextAreaElement | null
  if (!target || typeof target.selectionStart !== 'number') return
  setFieldSelection(field, target.selectionStart, target.selectionEnd)
}

function openReviewAi(): void {
  if (!canMutate.value) return
  if (!form.value.lesson_original.trim()) {
    ElMessage.warning('请先在「添加原稿教案」粘贴正文，再生成审议建议')
    return
  }
  aiKind.value = 'review'
  aiSelection.value = null
  aiOpen.value = true
}

function openEditAi(field: string, whole = false): void {
  if (!canMutate.value) return
  const selection = whole
    ? wholeCurriculumSelection(form.value, field)
    : lastSelections.value[field] ?? null
  if (!selection) {
    ElMessage.warning('请先在正文中选择要修改的文字，或使用「整栏修改」')
    return
  }
  if (!whole && selection.text === '') {
    ElMessage.warning('请选择要修改的文字，或使用「整栏修改」')
    return
  }
  const error = validateCurriculumSelection(form.value, selection)
  if (error) {
    ElMessage.warning(error)
    return
  }
  aiKind.value = 'edit'
  aiSelection.value = selection
  aiOpen.value = true
}

function selectWholeAndEdit(field: string): void {
  openEditAi(field, true)
}

function onAiOpen(value: boolean): void {
  aiOpen.value = value
  if (!value) {
    aiBusy.value = false
    aiSelection.value = null
  }
}

function onAiBusy(value: boolean): void {
  aiBusy.value = value
}

function onAiAdopt(payload: CurriculumAiAdoptPayload): void {
  if (!loaded.value || !canEdit.value) return
  const current = captureCurriculumAiSnapshot({
    recordId: props.recordId,
    version: version.value,
    content: form.value,
    document: document.value,
    profileEpoch: props.profileEpoch ?? 0,
  })
  if (!curriculumAiSnapshotEquals(payload.snapshot, current)) {
    actionError.value =
      '当前输入已变化：候选保留，但不能采用；请重新生成或重新对照'
    return
  }
  if (payload.mode === 'patch' || payload.mode === 'both') {
    const applied = applyCurriculumAiPatch(form.value, payload.patch)
    if (applied.ignoredHeaderFields.length > 0) {
      actionError.value = '候选试图修改表头，已拒绝采用；请重新生成'
      return
    }
    const before = cloneCurriculumContent(form.value)
    const patchHasRevised = Object.hasOwn(payload.patch, 'lesson_revised')
    const adjustmentChanged = [
      'goals_adjustment',
      'preparation_adjustment',
      'process_adjustment',
    ].some((field) =>
      applied.content[field as keyof CurriculumContent] !==
        before[field as keyof CurriculumContent],
  )
    form.value =
      adjustmentChanged && !patchHasRevised
        ? applyCurriculumRevisedDraft(applied.content, before, document.value)
        : applied.content
    document.value = cloneCurriculumDocument(payload.document)
  }
  if (payload.mode === 'reason' || payload.mode === 'both') {
    const reason = payload.reasonSuggestion
    if (reason.trim() === '') return
    form.value = { ...form.value, reason }
  }
  editEpoch.value += 1
  aiOpen.value = false
  aiBusy.value = false
  aiSelection.value = null
  invalidatePreview()
  actionError.value = ''
  ElMessage.success(
    payload.mode === 'reason'
      ? '已采用理由建议，尚未保存；请核对后保存'
      : payload.mode === 'both'
        ? '已采用候选修改和理由建议，尚未保存；请核对后保存'
        : '已采用候选修改，尚未保存；请核对后保存',
  )
}

async function manualSave(): Promise<void> {
  if (!canMutate.value) return
  if (pendingUnknown.value) {
    ElMessage.warning('保存结果待核对：请先重试原保存或核对已保存内容')
    return
  }
  if (!(await resolveConflictsForAction())) return
  const outcome = await saveCurrent(true)
  if (outcome === 'saved' || outcome === 'unchanged') {
    if (isDirty.value) {
      ElMessage.warning('已保存已确认部分；保存期间的新输入仍保留，请再次保存')
    } else {
      ElMessage.success(
        outcome === 'saved' ? '已保存' : '没有需要保存的修改',
      )
    }
  } else {
    ElMessage.warning(outcomeMessage(outcome))
  }
}

async function startExport(): Promise<void> {
  if (!canMutate.value) return
  if (pendingUnknown.value) {
    ElMessage.warning('保存结果待核对：请先处理原保存，不能导出')
    return
  }
  if (!(await resolveConflictsForAction())) return
  const outcome = await saveCurrent(true)
  if (outcome !== 'saved' && outcome !== 'unchanged') {
    ElMessage.warning(outcomeMessage(outcome))
    return
  }
  if (isDirty.value) {
    ElMessage.warning('保存期间又有新输入：请再次保存后再预览')
    return
  }
  const seq = ++previewSeq.value
  const generation = lifecycle.value
  const expectedVersion = version.value
  const editAtStart = editEpoch.value
  previewPending.value = true
  try {
    const data = await previewCurriculumDeliberation(
      props.recordId,
      expectedVersion,
    )
    if (seq !== previewSeq.value || generation !== lifecycle.value) return
    if (editEpoch.value !== editAtStart || isDirty.value) {
      previewStale.value = true
      ElMessage.warning(
        '预览期间出现新输入：已取消本次预览；请再次保存并预览',
      )
      return
    }
    if (data.version !== version.value || data.version !== expectedVersion) {
      markVersionConflict(
        '版本冲突：预览版本与当前记录不一致，请读取最新版本核对后再导出',
      )
      ElMessage.warning(conflictNotice.value)
      return
    }
    preview.value = data
    previewStale.value = false
    exportOpen.value = true
    actionError.value = ''
  } catch (error) {
    if (seq !== previewSeq.value) return
    if (isCurriculumVersionConflict(error)) {
      markVersionConflict(
        '版本冲突：预览已失效，请读取最新版本核对后再导出',
      )
      ElMessage.warning(conflictNotice.value)
      return
    }
    actionError.value = `预览失败：${curriculumErrorMessage(error)}`
    ElMessage.warning(actionError.value)
  } finally {
    if (seq === previewSeq.value) previewPending.value = false
  }
}
function onExportOpen(value: boolean): void {
  exportOpen.value = value
  if (!value) preview.value = null
}

function onExportBusy(value: boolean): void {
  exportBusy.value = value
}

function onExportStale(): void {
  markVersionConflict(
    '版本冲突：Word 预览已失效，请读取最新版本核对后再导出',
  )
  ElMessage.warning(conflictNotice.value)
}

let curriculumAutoTimer: ReturnType<typeof setTimeout> | null = null
function clearCurriculumAutoTimer(): void {
  if (curriculumAutoTimer !== null) {
    clearTimeout(curriculumAutoTimer)
    curriculumAutoTimer = null
  }
}
function curriculumAutoSaveBlocked(): boolean {
  return !loaded.value
    || !canEdit.value
    || pageBusy.value
    || pendingUnknown.value !== null
    || conflictNotice.value.length > 0
    || curriculumModal.value !== null
    || conflicts.value.length > 0
    || preview.value !== null
    || exportOpen.value
    || props.frozen
    || props.disabled === true
}
function scheduleCurriculumAutoSave(): void {
  clearCurriculumAutoTimer()
  if (curriculumAutoSaveBlocked() || !isDirty.value) return
  curriculumAutoTimer = setTimeout(() => {
    curriculumAutoTimer = null
    if (curriculumAutoSaveBlocked() || !isDirty.value) return
    void saveCurrent(false).then((outcome) => {
      if (outcome === 'saved' || outcome === 'unchanged') {
        actionError.value = ''
      }
    })
  }, 2500)
}
watch(
  isDirty,
  () => scheduleCurriculumAutoSave(),
  { immediate: false },
)

watch(
  form,
  () => {
    if (!loaded.value) return
    if (previewPending.value || preview.value || exportOpen.value) {
      invalidatePreview()
      previewStale.value = true
      ElMessage.warning('表单已修改，本次预览已失效；请重新保存并预览')
    }
    scheduleCurriculumAutoSave()
  },
  { deep: true },
)

const bridge: LeaveEditor = {
  isDirty: () =>
    isDirty.value ||
    pendingUnknown.value !== null ||
    exportBusy.value ||
    aiBusy.value ||
    curriculumModalDirty.value,
  identity: () =>
    `${props.recordId}:${editEpoch.value}:${curriculumModal.value?.token ?? 'none'}`,
  settle: settleComposition,
  saveCurrent: async () => {
    if (curriculumModal.value) {
      actionError.value =
        '编辑弹窗尚未确定或取消：请先处理弹窗后再保存或离开'
      return 'failed'
    }
    if (aiBusy.value) {
      actionError.value = 'AI 任务正在生成或结果待核对：请先处理后再保存或离开'
      return 'failed'
    }
    if (exportBusy.value) {
      actionError.value = 'Word 导出进行中：请等待结果后再保存或离开'
      return 'failed'
    }
    return saveCurrent(false)
  },
  blockingDraft: () => {
    if (curriculumModal.value) {
      return {
        kind: 'material',
        message: curriculumModalDirty.value
          ? '编辑弹窗中有尚未确定的修改：请先确定并填入草稿，或取消弹窗'
          : '编辑弹窗尚未关闭：请先确定或取消弹窗',
      }
    }
    if (pendingUnknown.value) {
      return {
        kind: 'material',
        message:
          actionError.value ||
          '课程审议保存结果待核对：请先重试原保存或核对已保存内容',
      }
    }
    if (aiBusy.value) {
      return {
        kind: 'material',
        message:
          '课程审议 AI 任务正在生成或结果待核对：请先完成或放弃原请求后再离开',
      }
    }
    if (exportBusy.value) {
      return {
        kind: 'material',
        message: '课程审议 Word 导出进行中：请等待结果后再离开',
      }
    }
    if (conflicts.value.length > 0) {
      return {
        kind: 'material',
        message: '修订状态与调整内容冲突：请先明确处理后再离开',
      }
    }
    return null
  },
}
function register(): void {
  emit('register-editor', currentOwner.value, bridge)
}

function unregister(owner = currentOwner.value): void {
  emit('register-editor', owner, null)
  emit('busy', { owner, busy: false })
}

function emitBusy(): void {
  emit('busy', {
    owner: currentOwner.value,
    busy: pageBusy.value || pendingUnknown.value !== null,
  })
}

watch([pageBusy, pendingUnknown], () => emitBusy())

watch(latestSnapshot, (value) => {
  if (!value) showLatestDetails.value = false
})

function resetForContext(): void {
  lifecycle.value += 1
  loadSeq.value += 1
  previewSeq.value += 1
  savePromise.value = null
  pendingUnknown.value = null
  exportBusy.value = false
  exportOpen.value = false
  preview.value = null
  previewPending.value = false
  previewStale.value = false
  latestSnapshot.value = null
  actionError.value = ''
  conflictNotice.value = ''
  loadError.value = ''
  loaded.value = false
  loading.value = false
  version.value = 0
  updatedAt.value = ''
  persisted.value = false
  editEpoch.value = 0
  form.value = emptyCurriculumContent()
  baseline.value = emptyCurriculumContent()
  document.value = null
  baselineDocument.value = null
  curriculumModal.value = null
  curriculumModalReturnFocus = null
  aiOpen.value = false
  aiBusy.value = false
  aiSelection.value = null
  lastSelections.value = {}
  lastSelectionModalToken.value = {}
  lastSelectionField.value = ''
  wholeField.value = 'lesson_original'
  // A context switch must not keep another record's tasks or versions.
  resetTasksPanelState()
  releaseComposition()
  const previous = currentOwner.value
  currentOwner.value = `curriculum:${props.recordId}:${
    props.profileEpoch ?? 0
  }:${instanceId}`
  if (previous !== currentOwner.value) {
    unregister(previous)
    register()
  }
  void load()
}

watch(
  () => props.profileEpoch ?? 0,
  () => resetForContext(),
)

onMounted(() => {
  register()
  emitBusy()
  void load()
})

onBeforeUnmount(() => {
  clearCurriculumAutoTimer()
  lifecycle.value += 1
  loadSeq.value += 1
  previewSeq.value += 1
  savePromise.value = null
  curriculumModal.value = null
  curriculumModalReturnFocus = null
  releaseComposition()
  unregister()
})

defineExpose({
  resetForContext,
  saveCurrent: async () => {
    if (curriculumModal.value) {
      actionError.value =
        '编辑弹窗尚未确定或取消：请先处理弹窗后再保存或离开'
      return 'failed'
    }
    return saveCurrent(false)
  },
})
</script>
<template>
  <div
    class="curriculum-editor"
    @compositionstart="onCompositionStart"
    @compositionend="onCompositionEnd"
    @select.capture="rememberSelectionEvent"
    @mouseup.capture="rememberSelectionEvent"
    @keyup.capture="rememberSelectionEvent"
    @blur.capture="rememberSelectionEvent"
  >
    <div class="topbar">
      <div>
        <h2>课程审议</h2>
        <p class="muted">
          版本 {{ version }} · {{ statusText }} ·
          最近保存 {{ formatCurriculumUpdatedAt(updatedAt) || '—' }}
        </p>
      </div>
    </div>

    <el-alert
      v-if="loadError"
      type="error"
      :closable="false"
      :title="loadError"
      class="block"
      data-d1="curriculum-load-error"
    >
      <el-button size="small" @click="load">重试</el-button>
    </el-alert>
    <div v-else-if="!loaded" v-loading="loading" class="block loading-block">
      正在读取课程审议...
    </div>
    <template v-else>
      <el-alert
        v-if="pendingUnknown"
        type="warning"
        :closable="false"
        :title="actionError"
        class="block"
        data-d1="curriculum-unknown"
      >
        <el-button
          size="small"
          data-d1="curriculum-retry-save"
          :disabled="!canEdit"
          @click="retryUnknownSave"
        >
          重试原保存
        </el-button>
        <el-button
          size="small"
          data-d1="curriculum-check-saved"
          :disabled="!canEdit"
          @click="checkUnknownSaved"
        >
          核对已保存内容
        </el-button>
      </el-alert>
      <el-alert
        v-else-if="actionError"
        type="error"
        :closable="false"
        :title="actionError"
        class="block"
        data-d1="curriculum-error"
      >
        <el-button
          v-if="conflictNotice && !latestSnapshot"
          size="small"
          data-d1="curriculum-refresh-latest"
          :disabled="!canEdit"
          @click="refreshLatest"
        >
          读取最新版本
        </el-button>
      </el-alert>
      <el-alert
        v-if="previewStale && !latestSnapshot"
        type="info"
        :closable="false"
        title="预览已失效：请重新保存并预览。"
        class="block"
        data-d1="curriculum-preview-stale"
      />
      <el-card
        v-if="latestSnapshot"
        shadow="never"
        class="block"
        data-d1="curriculum-latest-review"
      >
        <template #header>
          服务器最新已保存版本 {{ latestSnapshot.version }}
        </template>
        <p>
          <strong>活动名称：</strong>
          {{ latestSnapshot.content.activity_name || '（空）' }}
        </p>
        <p>
          <strong>活动时间：</strong>
          {{ latestSnapshot.content.activity_date || '（空）' }}
        </p>
        <p>
          <strong>最近保存：</strong>
          {{ formatCurriculumUpdatedAt(latestSnapshot.updated_at) || '—' }}
        </p>
        <p>
          <strong>目标修订：</strong>
          {{
            latestSnapshot.content.goals_status === 'adjusted'
              ? '有所调整'
              : latestSnapshot.content.goals_status === 'unchanged'
                ? '保持原设计不变'
                : '未选择'
          }}
        </p>
        <p>
          <strong>准备修订：</strong>
          {{
            latestSnapshot.content.preparation_status === 'adjusted'
              ? '有所调整'
              : latestSnapshot.content.preparation_status === 'unchanged'
                ? '保持原设计不变'
                : '未选择'
          }}
        </p>
        <p class="muted">
          服务器内容已读取；你的当前输入仍保留。请先核对，再选择保存基准或采用服务器内容。
        </p>
        <div class="review-actions">
          <el-button
            size="small"
            data-d1="curriculum-use-latest-base"
            :disabled="!canEdit"
            @click="useLatestAsBase"
          >
            以最新版本为保存基准
          </el-button>
          <el-button
            size="small"
            data-d1="curriculum-adopt-latest"
            :disabled="!canEdit"
            @click="adoptLatest"
          >
            采用服务器内容
          </el-button>
          <el-button
            size="small"
            text
            data-d1="curriculum-close-latest"
            @click="closeLatestReview"
          >
            关闭核对
          </el-button>
        </div>
        <el-button
          size="small"
          text
          data-d1="curriculum-toggle-latest"
          @click="showLatestDetails = !showLatestDetails"
        >
          {{ showLatestDetails ? '收起服务器内容' : '展开服务器内容' }}
        </el-button>
        <div v-if="showLatestDetails" class="latest-details">
          <label v-for="item in latestDetailFields" :key="item.label">
            <span>{{ item.label }}</span>
            <el-input
              type="textarea"
              :rows="3"
              readonly
              :model-value="item.value"
            />
          </label>
        </div>
      </el-card>

      <div
        class="curriculum-layout"
        :class="{ 'curriculum-layout-teleported': !!navigationTarget }"
      >
        <Teleport
          :to="navigationTarget || 'body'"
          :disabled="!navigationTarget"
        >
          <nav
            class="curriculum-sections"
            :class="{ 'curriculum-sections-in-rail': !!navigationTarget }"
            data-d1="curriculum-sections"
            aria-label="审议栏目阅读与编辑"
          >
            <span class="curriculum-sections-label">审议栏目</span>
            <div
              v-for="section in CURRICULUM_NAV_SECTIONS"
              :key="section.key"
              class="curriculum-nav-row"
            >
              <el-button
                size="small"
                class="curriculum-nav-read"
                :data-d1="`curriculum-nav-read-${section.key}`"
                @click="scrollToCurriculumSection(section.key)"
              >
                {{ section.label }}
              </el-button>
              <el-button
                size="small"
                class="curriculum-nav-edit"
                :data-d1="`curriculum-nav-edit-${section.key}`"
                :disabled="!canMutate"
                @click="openCurriculumModal(section.key)"
              >
                编辑
              </el-button>
            </div>
          </nav>
        </Teleport>
        <div class="curriculum-main-grid">
        <div
          class="preview-section curriculum-sheet curriculum-sheet-top"
          data-d1="curriculum-lesson-original-card"
        >
        <div class="curriculum-sheet-title">
          {{ form.activity_name || '课程审议' }} · 课程审议
        </div>
        <p class="muted">正文可直接点击修改，失焦后自动保存；含状态、日期等非文本控件的栏目仍用“编辑”按钮打开。</p>
        <div
          v-if="inlineCurriculumField && inlineCurriculumField !== 'lesson_revised'"
          class="curriculum-inline-wide"
          data-d1="curriculum-inline-wide"
        >
          <div class="curriculum-inline-wide-head">
            <strong>正在编辑：{{ curriculumFieldLabel(inlineCurriculumField) }}</strong>
            <span class="muted">失焦后自动保存；Esc 结束编辑。</span>
          </div>
          <div
            v-if="inlineCurriculumSource && inlineCurriculumSourceText.trim()"
            class="curriculum-inline-reference"
            data-d1="curriculum-inline-reference"
          >
            <span>参考原稿：{{ curriculumFieldLabel(inlineCurriculumSource) }}</span>
            <pre>{{ inlineCurriculumSourceText }}</pre>
          </div>
          <el-input
            :model-value="form[inlineCurriculumField]"
            type="textarea"
            :rows="inlineCurriculumRows"
            :disabled="!canMutate"
            data-d1="curriculum-inline-wide-input"
            @input="(value: string) => setInlineCurriculumValue(inlineCurriculumField!, value)"
            @blur="finishInlineCurriculumField"
            @keydown.esc.prevent="inlineCurriculumField = null"
          />
        </div>
        <div class="table-scroll">
          <table class="read-table curriculum-preview-table">
            <thead>
              <tr>
                <th>栏目</th>
                <th>原稿 / 当前内容</th>
                <th>调整 / 结果</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              <tr data-d1="curriculum-lesson-original-row" :ref="(el) => setCurriculumSectionAnchor('lesson_original', el)">
                <th scope="row">原稿教案</th>
                <td colspan="2">
                  <el-input
                    v-if="inlineCurriculumField === 'lesson_original'"
                    :model-value="form.lesson_original"
                    type="textarea"
                    :rows="8"
                    :disabled="!canMutate"
                    data-d1="curriculum-inline-lesson_original"
                    @input="(value: string) => setInlineCurriculumValue('lesson_original', value)"
                    @blur="finishInlineCurriculumField"
                    @keydown.esc.prevent="inlineCurriculumField = null"
                  />
                  <div
                    v-else
                    class="read-text read-long read-click-edit"
                    data-curriculum-field="lesson_original"
                    data-d1="curriculum-read-lesson-original"
                    role="button"
                    tabindex="0"
                    title="点击直接编辑原稿教案"
                    @click="editInlineCurriculumField('lesson_original')"
                    @keydown.enter.prevent="editInlineCurriculumField('lesson_original')"
                    @keydown.space.prevent="editInlineCurriculumField('lesson_original')"
                  >
                    {{ displayCurriculumText(form.lesson_original) }}
                  </div>
                </td>
                <td class="preview-action-cell">
                  <el-button
                    size="small"
                    data-d1="curriculum-edit-original"
                    :disabled="!canMutate"
                    @click="openCurriculumModal('lesson_original')"
                  >
                    编辑原稿教案
                  </el-button>
                </td>
              </tr>
              <tr data-d1="curriculum-basic-card" :ref="(el) => setCurriculumSectionAnchor('basic', el)">
                <th scope="row">基本信息</th>
                <td colspan="2">
                  <div class="read-grid preview-grid">
                    <div class="read-item">
                      <span class="read-label">活动名称</span>
                      <span class="read-value">{{ displayCurriculumText(form.activity_name) }}</span>
                    </div>
                    <div class="read-item">
                      <span class="read-label">活动时间</span>
                      <span class="read-value">{{ form.activity_date || '（尚未填写）' }}</span>
                    </div>
                    <div class="read-item">
                      <span class="read-label">活动形式</span>
                      <span class="read-value">
                        {{ curriculumFormLabel(form.activity_form) }}
                        <template v-if="form.activity_form === 'other' && form.activity_form_other">
                          ：{{ form.activity_form_other }}
                        </template>
                      </span>
                    </div>
                    <div class="read-item">
                      <span class="read-label">实施单位</span>
                      <span class="read-value">{{ displayCurriculumText(form.institution) }}</span>
                    </div>
                    <div class="read-item">
                      <span class="read-label">班级（年龄段）</span>
                      <span class="read-value">{{ displayCurriculumText(form.class_name) }}</span>
                    </div>
                    <div class="read-item">
                      <span class="read-label">幼儿人数</span>
                      <span class="read-value">{{ displayCurriculumText(form.child_count) }}</span>
                    </div>
                    <div class="read-item">
                      <span class="read-label">组织教师</span>
                      <span class="read-value">{{ displayCurriculumText(form.organizer) }}</span>
                    </div>
                    <div class="read-item">
                      <span class="read-label">记录人</span>
                      <span class="read-value">{{ displayCurriculumText(form.recorder) }}</span>
                    </div>
                  </div>
                </td>
                <td class="preview-action-cell">
                  <el-button
                    size="small"
                    data-d1="curriculum-edit-basic"
                    :disabled="!canMutate"
                    @click="openCurriculumModal('basic')"
                  >
                    编辑基本信息
                  </el-button>
                </td>
              </tr>

              <tr data-d1="curriculum-goals-card" :ref="(el) => setCurriculumSectionAnchor('goals', el)">
                <th scope="row">活动目标</th>
                <td data-d1="curriculum-goals-original">
                  <span class="read-label">原稿</span>
                  <el-input
                    v-if="inlineCurriculumField === 'goals_original'"
                    :model-value="form.goals_original"
                    type="textarea"
                    :rows="curriculumModalFieldRows('goals_original')"
                    :disabled="!canMutate"
                    data-d1="curriculum-inline-goals_original"
                    @input="(value: string) => setInlineCurriculumValue('goals_original', value)"
                    @blur="finishInlineCurriculumField"
                    @keydown.esc.prevent="inlineCurriculumField = null"
                  />
                  <div v-else class="read-text read-click-edit" role="button" tabindex="0" title="点击直接编辑目标原稿" @click="editInlineCurriculumField('goals_original')" @keydown.enter.prevent="editInlineCurriculumField('goals_original')" @keydown.space.prevent="editInlineCurriculumField('goals_original')">
                    {{ displayCurriculumText(form.goals_original) }}
                  </div>
                </td>
                <td>
                  <span class="read-label">
                    修订状态：{{ curriculumStatusLabel(form.goals_status) }}
                  </span>
                  <el-input
                    v-if="inlineCurriculumField === 'goals_adjustment'"
                    :model-value="form.goals_adjustment"
                    type="textarea"
                    :rows="curriculumModalFieldRows('goals_adjustment')"
                    :disabled="!canMutate"
                    data-d1="curriculum-inline-goals_adjustment"
                    @input="(value: string) => setInlineCurriculumValue('goals_adjustment', value)"
                    @blur="finishInlineCurriculumField"
                    @keydown.esc.prevent="inlineCurriculumField = null"
                  />
                  <div v-else class="read-text read-click-edit" role="button" tabindex="0" title="点击直接编辑目标调整" @click="editInlineCurriculumField('goals_adjustment')" @keydown.enter.prevent="editInlineCurriculumField('goals_adjustment')" @keydown.space.prevent="editInlineCurriculumField('goals_adjustment')">
                    {{ displayCurriculumText(form.goals_adjustment) }}
                  </div>
                  <p
                    v-if="hasConflict('goals')"
                    class="conflict"
                    data-d1="curriculum-goals-conflict"
                  >
                    已填写调整内容但选择“保持原设计不变”；保存前会请你明确处理。
                  </p>
                </td>
                <td class="preview-action-cell">
                  <el-button
                    size="small"
                    data-d1="curriculum-edit-goals"
                    :disabled="!canMutate"
                    @click="openCurriculumModal('goals')"
                  >
                    编辑活动目标
                  </el-button>
                </td>
              </tr>
              <tr data-d1="curriculum-preparation-card" :ref="(el) => setCurriculumSectionAnchor('preparation', el)">
                <th scope="row">活动准备</th>
                <td data-d1="curriculum-preparation-original">
                  <span class="read-label">原稿</span>
                  <el-input
                    v-if="inlineCurriculumField === 'preparation_original'"
                    :model-value="form.preparation_original"
                    type="textarea"
                    :rows="curriculumModalFieldRows('preparation_original')"
                    :disabled="!canMutate"
                    data-d1="curriculum-inline-preparation_original"
                    @input="(value: string) => setInlineCurriculumValue('preparation_original', value)"
                    @blur="finishInlineCurriculumField"
                    @keydown.esc.prevent="inlineCurriculumField = null"
                  />
                  <div v-else class="read-text read-click-edit" role="button" tabindex="0" title="点击直接编辑准备原稿" @click="editInlineCurriculumField('preparation_original')" @keydown.enter.prevent="editInlineCurriculumField('preparation_original')" @keydown.space.prevent="editInlineCurriculumField('preparation_original')">
                    {{ displayCurriculumText(form.preparation_original) }}
                  </div>
                </td>
                <td>
                  <span class="read-label">
                    修订状态：{{ curriculumStatusLabel(form.preparation_status) }}
                  </span>
                  <el-input
                    v-if="inlineCurriculumField === 'preparation_adjustment'"
                    :model-value="form.preparation_adjustment"
                    type="textarea"
                    :rows="curriculumModalFieldRows('preparation_adjustment')"
                    :disabled="!canMutate"
                    data-d1="curriculum-inline-preparation_adjustment"
                    @input="(value: string) => setInlineCurriculumValue('preparation_adjustment', value)"
                    @blur="finishInlineCurriculumField"
                    @keydown.esc.prevent="inlineCurriculumField = null"
                  />
                  <div v-else class="read-text read-click-edit" role="button" tabindex="0" title="点击直接编辑准备调整" @click="editInlineCurriculumField('preparation_adjustment')" @keydown.enter.prevent="editInlineCurriculumField('preparation_adjustment')" @keydown.space.prevent="editInlineCurriculumField('preparation_adjustment')">
                    {{ displayCurriculumText(form.preparation_adjustment) }}
                  </div>
                  <p
                    v-if="hasConflict('preparation')"
                    class="conflict"
                    data-d1="curriculum-preparation-conflict"
                  >
                    已填写调整内容但选择“保持原设计不变”；保存前会请你明确处理。
                  </p>
                </td>
                <td class="preview-action-cell">
                  <el-button
                    size="small"
                    data-d1="curriculum-edit-preparation"
                    :disabled="!canMutate"
                    @click="openCurriculumModal('preparation')"
                  >
                    编辑活动准备
                  </el-button>
                </td>
              </tr>
              <tr data-d1="curriculum-process-card" :ref="(el) => setCurriculumSectionAnchor('process', el)">
                <th scope="row">活动过程</th>
                <td data-d1="curriculum-process-original">
                  <span class="read-label">原稿</span>
                  <el-input
                    v-if="inlineCurriculumField === 'process_original'"
                    :model-value="form.process_original"
                    type="textarea"
                    :rows="curriculumModalFieldRows('process_original')"
                    :disabled="!canMutate"
                    data-d1="curriculum-inline-process_original"
                    @input="(value: string) => setInlineCurriculumValue('process_original', value)"
                    @blur="finishInlineCurriculumField"
                    @keydown.esc.prevent="inlineCurriculumField = null"
                  />
                  <div v-else class="read-text read-click-edit" role="button" tabindex="0" title="点击直接编辑过程原稿" @click="editInlineCurriculumField('process_original')" @keydown.enter.prevent="editInlineCurriculumField('process_original')" @keydown.space.prevent="editInlineCurriculumField('process_original')">
                    {{ displayCurriculumText(form.process_original) }}
                  </div>
                </td>
                <td data-d1="curriculum-process-adjustment">
                  <span class="read-label">调整内容</span>
                  <el-input
                    v-if="inlineCurriculumField === 'process_adjustment'"
                    :model-value="form.process_adjustment"
                    type="textarea"
                    :rows="curriculumModalFieldRows('process_adjustment')"
                    :disabled="!canMutate"
                    data-d1="curriculum-inline-process_adjustment"
                    @input="(value: string) => setInlineCurriculumValue('process_adjustment', value)"
                    @blur="finishInlineCurriculumField"
                    @keydown.esc.prevent="inlineCurriculumField = null"
                  />
                  <div v-else class="read-text read-click-edit" role="button" tabindex="0" title="点击直接编辑过程调整" @click="editInlineCurriculumField('process_adjustment')" @keydown.enter.prevent="editInlineCurriculumField('process_adjustment')" @keydown.space.prevent="editInlineCurriculumField('process_adjustment')">
                    {{ displayCurriculumText(form.process_adjustment) }}
                  </div>
                </td>
                <td class="preview-action-cell">
                  <el-button
                    size="small"
                    data-d1="curriculum-edit-process"
                    :disabled="!canMutate"
                    @click="openCurriculumModal('process')"
                  >
                    编辑活动过程
                  </el-button>
                </td>
              </tr>

              <tr data-d1="curriculum-reason-card" :ref="(el) => setCurriculumSectionAnchor('reason', el)">
                <th scope="row">调整理由</th>
                <td colspan="2">
                  <el-input
                    v-if="inlineCurriculumField === 'reason'"
                    :model-value="form.reason"
                    type="textarea"
                    :rows="curriculumModalFieldRows('reason')"
                    :disabled="!canMutate"
                    data-d1="curriculum-inline-reason"
                    @input="(value: string) => setInlineCurriculumValue('reason', value)"
                    @blur="finishInlineCurriculumField"
                    @keydown.esc.prevent="inlineCurriculumField = null"
                  />
                  <div v-else class="read-text read-click-edit" role="button" tabindex="0" title="点击直接编辑调整理由" @click="editInlineCurriculumField('reason')" @keydown.enter.prevent="editInlineCurriculumField('reason')" @keydown.space.prevent="editInlineCurriculumField('reason')">
                    {{ displayCurriculumText(form.reason) }}
                  </div>
                </td>
                <td class="preview-action-cell">
                  <el-button
                    size="small"
                    data-d1="curriculum-edit-reason"
                    :disabled="!canMutate"
                    @click="openCurriculumModal('reason')"
                  >
                    编辑调整理由
                  </el-button>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <el-card
        shadow="never"
        class="block curriculum-rail"
        data-d1="curriculum-ai-review"
      >
        <template #header>
          <div class="rail-head">
            <strong>生成与操作</strong>
            <span class="muted">拆分、核对、审议建议与局部修改</span>
          </div>
        </template>
        <div class="curriculum-page-actions" data-d1="curriculum-page-actions">
          <div class="rail-head">
            <strong>本页操作</strong>
            <span class="muted">保存、导出和任务针对当前审议记录。</span>
          </div>
          <div class="rail-actions">
            <el-button
              data-d1="curriculum-tasks-open"
              :disabled="!loaded"
              @click="tasksOpen = true"
            >
              任务
            </el-button>
            <el-button
              type="primary"
              data-d1="curriculum-save"
              :loading="savePromise !== null"
              :disabled="!canMutate"
              @click="manualSave"
            >
              保存
            </el-button>
            <el-button
              data-d1="curriculum-export"
              :disabled="!canMutate || !loaded"
              @click="startExport"
            >
              导出 Word
            </el-button>
            <el-button
              data-d1="curriculum-back"
              :disabled="pageBusy"
              @click="emit('back')"
            >
              返回列表
            </el-button>
            <el-button
              type="danger"
              plain
              :disabled="!canMutate"
              data-d1="curriculum-clear-content"
              @click="clearCurrentCurriculum"
            >
              清空当前课程审议
            </el-button>
          </div>
        </div>
        <el-divider />
        <div class="rail-head">
          <strong>生成与修改</strong>
          <span class="muted">拆分、核对、审议建议与局部修改</span>
        </div>
        <p class="muted">
          生成成功后直接带入当前草稿；任务、来源和修改前内容保留供核对。未知受理不会自动重发。
        </p>
        <el-button
          type="primary"
          data-d1="curriculum-ai-generate"
          :disabled="!canMutate || !form.lesson_original.trim()"
          @click="openReviewAi"
        >
          生成审议建议
        </el-button>
        <span v-if="!form.lesson_original.trim()" class="muted">
          请先在「原稿教案」粘贴正文
        </span>
        <div class="ai-selection-row">
          <el-button
            size="small"
            data-d1="curriculum-ai-edit-selection"
            :disabled="!canMutate"
            @click="openEditAiFromSelection"
          >
            让 AI 修改这里
          </el-button>
          <span class="muted" data-d1="curriculum-ai-selection-summary">
            {{ lastSelectionSummary }}
          </span>
        </div>
        <div class="ai-selection-row">
          <select
            v-model="wholeField"
            class="rail-field-select curriculum-native-select"
            data-d1="curriculum-ai-whole-field"
            :disabled="!canMutate"
          >
            <option
              v-for="item in CURRICULUM_AI_EDIT_FIELDS"
              :key="item.field"
              :value="item.field"
            >
              {{ item.label }}
            </option>
          </select>
          <el-button
            size="small"
            data-d1="curriculum-ai-edit-whole"
            :disabled="!canMutate || !wholeField"
            @click="selectWholeAndEdit(wholeField)"
          >
            整栏修改
          </el-button>
        </div>
      </el-card>

        <div
          class="preview-section curriculum-sheet curriculum-sheet-bottom"
          data-d1="curriculum-lesson-revised-card"
        >
        <div
          v-if="inlineCurriculumField === 'lesson_revised'"
          class="curriculum-inline-wide"
          data-d1="curriculum-inline-wide"
        >
          <div class="curriculum-inline-wide-head">
            <strong>正在编辑：二次修改</strong>
            <span class="muted">失焦后自动保存；Esc 结束编辑。</span>
          </div>
          <div
            v-if="inlineCurriculumSourceText.trim()"
            class="curriculum-inline-reference"
            data-d1="curriculum-inline-reference"
          >
            <span>参考原稿：{{ curriculumFieldLabel(inlineCurriculumSource || 'lesson_original') }}</span>
            <pre>{{ inlineCurriculumSourceText }}</pre>
          </div>
          <el-input
            :model-value="form.lesson_revised"
            type="textarea"
            :rows="inlineCurriculumRows"
            :disabled="!canMutate"
            data-d1="curriculum-inline-wide-input"
            @input="(value: string) => setInlineCurriculumValue('lesson_revised', value)"
            @blur="finishInlineCurriculumField"
            @keydown.esc.prevent="inlineCurriculumField = null"
          />
        </div>
        <div class="table-scroll">
          <table class="read-table curriculum-preview-table">
            <tbody>
              <tr data-d1="curriculum-lesson-revised-row" :ref="(el) => setCurriculumSectionAnchor('lesson_revised', el)">
                <th scope="row">二次稿</th>
                <td colspan="2">
                  <el-input
                    v-if="inlineCurriculumField === 'lesson_revised'"
                    :model-value="form.lesson_revised"
                    type="textarea"
                    :rows="curriculumModalFieldRows('lesson_revised')"
                    :disabled="!canMutate"
                    data-d1="curriculum-inline-lesson_revised"
                    @input="(value: string) => setInlineCurriculumValue('lesson_revised', value)"
                    @blur="finishInlineCurriculumField"
                    @keydown.esc.prevent="inlineCurriculumField = null"
                  />
                  <div v-else class="read-text read-long read-click-edit" role="button" tabindex="0" title="点击直接编辑二次稿" @click="editInlineCurriculumField('lesson_revised')" @keydown.enter.prevent="editInlineCurriculumField('lesson_revised')" @keydown.space.prevent="editInlineCurriculumField('lesson_revised')">
                    {{ displayCurriculumText(form.lesson_revised) }}
                  </div>
                </td>
                <td class="preview-action-cell">
                    <el-tag size="small" :type="form.lesson_revised.trim() ? 'success' : 'info'">
                      {{ form.lesson_revised.trim() ? '已有二次稿' : '未填写' }}
                    </el-tag>
                    <el-button
                    size="small"
                    data-d1="curriculum-edit-revised"
                    :disabled="!canMutate"
                    @click="openCurriculumModal('lesson_revised')"
                  >
                    编辑二次稿
                  </el-button>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        </div>
      </div>
      </div>
    </template>

    <el-dialog
      v-if="curriculumModal"
      v-model="curriculumModalOpen"
      :title="curriculumModal.label"
      align-center
      width="min(820px, calc(100vw - 32px))"
      :close-on-click-modal="false"
      :before-close="beforeCurriculumModalClose"
      data-d1="curriculum-edit-dialog"
    >
      <div
        class="curriculum-modal"
        @compositionstart="onCompositionStart"
        @compositionend="onCompositionEnd"
        @select.capture="rememberSelectionEvent"
        @mouseup.capture="rememberSelectionEvent"
        @keyup.capture="rememberSelectionEvent"
        @blur.capture="rememberSelectionEvent"
      >
        <template v-if="curriculumModal.kind === 'basic'">
          <div class="form-grid">
            <label class="wide">
              <span>活动名称</span>
              <el-input
                :model-value="curriculumModal.copy.activity_name"
                maxlength="200"
                data-d1="curriculum-activity-name"
                :disabled="!canEditRecord"
                @update:model-value="
                  setCurriculumModalField('activity_name', $event)
                "
              />
            </label>
            <label>
              <span>活动时间</span>
              <el-date-picker
                :model-value="curriculumModal.copy.activity_date"
                type="date"
                value-format="YYYY-MM-DD"
                placeholder="选择日期"
                style="width: 100%"
                data-d1="curriculum-date"
                :disabled="!canEditRecord"
                @update:model-value="
                  setCurriculumModalField('activity_date', $event)
                "
              />
            </label>
            <label>
              <span>活动形式</span>
              <el-select
                :model-value="curriculumModal.copy.activity_form"
                style="width: 100%"
                data-d1="curriculum-form"
                :disabled="!canEditRecord"
                @update:model-value="
                  setCurriculumModalField('activity_form', $event)
                "
              >
                <el-option label="（未选择）" value="" />
                <el-option
                  v-for="option in CURRICULUM_FORM_OPTIONS"
                  :key="option.value"
                  :label="option.label"
                  :value="option.value"
                />
              </el-select>
            </label>
            <label v-if="curriculumModal.copy.activity_form === 'other'">
              <span>其他形式说明</span>
              <el-input
                :model-value="curriculumModal.copy.activity_form_other"
                data-d1="curriculum-form-other"
                :disabled="!canEditRecord"
                @update:model-value="
                  setCurriculumModalField('activity_form_other', $event)
                "
              />
            </label>
            <label>
              <span>实施单位</span>
              <el-input
                :model-value="curriculumModal.copy.institution"
                data-d1="curriculum-institution"
                :disabled="!canEditRecord"
                @update:model-value="
                  setCurriculumModalField('institution', $event)
                "
              />
            </label>
            <label>
              <span>班级（年龄段）</span>
              <el-input
                :model-value="curriculumModal.copy.class_name"
                data-d1="curriculum-class"
                :disabled="!canEditRecord"
                @update:model-value="
                  setCurriculumModalField('class_name', $event)
                "
              />
            </label>
            <label>
              <span>幼儿人数</span>
              <el-input
                :model-value="curriculumModal.copy.child_count"
                inputmode="numeric"
                placeholder="非负整数"
                data-d1="curriculum-child-count"
                :disabled="!canEditRecord"
                @update:model-value="
                  setCurriculumModalField('child_count', $event)
                "
              />
            </label>
            <label>
              <span>组织教师</span>
              <el-input
                :model-value="curriculumModal.copy.organizer"
                data-d1="curriculum-organizer"
                :disabled="!canEditRecord"
                @update:model-value="
                  setCurriculumModalField('organizer', $event)
                "
              />
            </label>
            <label>
              <span>记录人</span>
              <el-input
                :model-value="curriculumModal.copy.recorder"
                data-d1="curriculum-recorder"
                :disabled="!canEditRecord"
                @update:model-value="
                  setCurriculumModalField('recorder', $event)
                "
              />
            </label>
          </div>
        </template>

        <template v-else>
          <template
            v-for="field in curriculumModal.fields"
            :key="field"
          >
            <label
              v-if="
                field === 'goals_status' ||
                field === 'preparation_status'
              "
              class="modal-field"
            >
              <span>{{ curriculumFieldLabel(field) }}</span>
              <el-radio-group
                :model-value="curriculumModal.copy[field]"
                :disabled="!canEditRecord"
                @update:model-value="
                  setCurriculumModalField(field, $event)
                "
              >
                <el-radio
                  v-for="option in CURRICULUM_STATUS_OPTIONS"
                  :key="option.value"
                  :value="option.value"
                >
                  {{ option.label }}
                </el-radio>
              </el-radio-group>
            </label>
            <label v-else class="modal-field">
              <span>{{ curriculumFieldLabel(field) }}</span>
              <el-input
                :model-value="curriculumModal.copy[field]"
                type="textarea"
                :rows="curriculumModalFieldRows(field)"
                :data-curriculum-field="field"
                :disabled="!canEditRecord"
                @update:model-value="
                  setCurriculumModalField(field, $event)
                "
              />
              <div
                v-if="isCurriculumAiField(field)"
                class="modal-ai-row"
              >
                <el-button
                  size="small"
                  data-d1="curriculum-modal-ai-selection"
                  :disabled="!canEditRecord"
                  @click="openCurriculumModalAi(field)"
                >
                  填回草稿并修改选段
                </el-button>
                <el-button
                  size="small"
                  data-d1="curriculum-modal-ai-whole"
                  :disabled="!canEditRecord"
                  @click="openCurriculumModalAi(field, true)"
                >
                  填回草稿并整栏修改
                </el-button>
              </div>
            </label>
          </template>
        </template>
        <p class="muted">
          取消保持打开前的草稿；确定只把本栏内容填入草稿，不保存业务版本。
          AI 操作会先把本栏独立副本显式填回草稿，再打开候选；取消本弹窗不会填回。AI 候选仍需明确采用。
        </p>
      </div>
      <template #footer>
        <el-button
          data-d1="curriculum-modal-cancel"
          @click="closeCurriculumModal"
        >
          取消（保留原草稿）
        </el-button>
        <el-button
          type="primary"
          data-d1="curriculum-modal-confirm"
          :disabled="!canEditRecord"
          @click="confirmCurriculumModal"
        >
          确定并填入草稿
        </el-button>
      </template>
    </el-dialog>

    <CurriculumAiDialog
      :open="aiOpen"
      :record-id="props.recordId"
      :mode="aiKind"
      :version="version"
      :content="form"
      :document="document"
      :profile-epoch="props.profileEpoch ?? 0"
      :default-age-group="props.defaultAgeGroup ?? ''"
      :selection="aiSelection"
      :disabled="!canEdit"
      @update:open="onAiOpen"
      @busy="onAiBusy"
      @adopt="onAiAdopt"
    />

    <CurriculumExportDialog
      :open="exportOpen"
      :record-id="props.recordId"
      :preview="preview"
      :disabled="!canEdit"
      @update:open="onExportOpen"
      @busy="onExportBusy"
      @stale="onExportStale"
    />

    <RecordTasksDialog
      :open="tasksOpen"
      :disabled="!canEditRecord"
      title="任务"
      :tasks="taskRows"
      :tasks-loading="tasksLoading"
      :tasks-error="tasksError"
      :versions="versionRows"
      :versions-loading="versionsLoading"
      :versions-error="versionsError"
      :selected-version="selectedVersion"
      history-label="版本历史"
      history-hint="只读；显示当时实际保存的审议内容、修订状态与教案正文。最近任务会显示供应商实际返回且可显示的思考过程；过期或未返回时明确标注。"
      @update:open="tasksOpen = $event"
      @refresh="refreshTasksPanel"
      @select-version="selectRecordVersion"
    >
      <template #version-detail>
        <p
          v-if="versionDetailLoading"
          class="muted"
          data-d1="curriculum-version-loading"
        >
          正在读取版本内容…
        </p>
        <el-alert
          v-else-if="versionDetailError"
          type="error"
          :closable="false"
          :title="versionDetailError"
          data-d1="curriculum-version-error"
        />
        <div
          v-else-if="versionDetail"
          class="curriculum-version-detail"
          data-d1="curriculum-version-detail"
        >
          <p class="muted" data-d1="curriculum-version-meta">
            v{{ versionDetail.version }} · 保存于
            {{ formatCurriculumUpdatedAt(versionDetail.saved_at) || '—' }}
          </p>
          <!-- Retained structured document: the saved 原稿/二次稿 block
               paragraphs (and their source quotes) are teacher-legible here;
               technical ids/hashes/columns are never rendered. -->
          <div
            v-if="versionDetail.document"
            class="curriculum-version-document"
            data-d1="curriculum-version-document"
          >
            <template v-if="curriculumVersionDocument">
              <p class="muted curriculum-version-document-note">
                该次保存同时保留以下结构化教案文档（只读；顺序与段落按当时保存）：
              </p>
              <details
                v-if="curriculumVersionDocument.original.length"
                open
                class="curriculum-version-document-section"
                data-d1="curriculum-version-document-original"
              >
                <summary>原稿结构</summary>
                <div
                  v-for="block in curriculumVersionDocument.original"
                  :key="block.key"
                  class="curriculum-version-document-block"
                  :data-d1="`curriculum-version-document-original-block-${block.key}`"
                >
                  <p v-if="block.showSectionLabel" class="doc-section-label">
                    {{ block.sectionLabel }}
                  </p>
                  <p
                    class="doc-text"
                    :class="block.kind === 'heading' ? 'heading' : undefined"
                  >
                    {{ block.text || '（空段落）' }}
                  </p>
                  <p v-if="block.quote" class="doc-quote">来源摘录：{{ block.quote }}</p>
                </div>
              </details>
              <p v-else class="muted curriculum-version-document-note">
                该版本未保留原稿结构块。
              </p>
              <details
                v-if="curriculumVersionDocument.revised.length"
                open
                class="curriculum-version-document-section"
                data-d1="curriculum-version-document-revised"
              >
                <summary>二次稿结构</summary>
                <div
                  v-for="block in curriculumVersionDocument.revised"
                  :key="block.key"
                  class="curriculum-version-document-block"
                  :data-d1="`curriculum-version-document-revised-block-${block.key}`"
                >
                  <p v-if="block.showSectionLabel" class="doc-section-label">
                    {{ block.sectionLabel }}
                  </p>
                  <p
                    class="doc-text"
                    :class="block.kind === 'heading' ? 'heading' : undefined"
                  >
                    {{ block.text || '（空段落）' }}
                  </p>
                  <p v-if="block.quote" class="doc-quote">来源摘录：{{ block.quote }}</p>
                </div>
              </details>
              <p v-else class="muted curriculum-version-document-note">
                该版本未保留二次稿结构块。
              </p>
            </template>
            <p
              v-else
              class="muted curriculum-version-document-note"
              data-d1="curriculum-version-document-notice"
            >
              该次保存同时保留审议联结文档（只读，暂无可展示段落）。
            </p>
          </div>
          <section
            v-for="group in CURRICULUM_VERSION_GROUPS"
            :key="group.label"
            class="curriculum-version-group"
            :data-d1="`curriculum-version-group-${group.label}`"
          >
            <h5>{{ group.label }}</h5>
            <div
              v-for="row in group.rows"
              :key="row.key"
              class="curriculum-version-row"
              :data-d1="`curriculum-version-row-${row.key}`"
            >
              <span class="row-label">{{ row.label }}</span>
              <span class="row-value" :class="{ long: row.long }">{{
                curriculumVersionRowText(versionDetail.content, row)
              }}</span>
            </div>
          </section>
        </div>
      </template>
    </RecordTasksDialog>
  </div>
</template>
<style scoped>
.curriculum-editor {
  padding: 16px;
}
.topbar {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
}
.actions {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}
.actions :deep(.el-button) {
  min-height: 42px;
}
.block {
  margin-top: 12px;
}
.loading-block {
  padding: 24px;
  color: var(--kgm-muted);
}
.form-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(180px, 1fr));
  gap: 12px;
}
.form-grid label,
.pair-grid label,
.adjust-column label {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.form-grid .wide {
  grid-column: 1 / -1;
}
.pair-grid {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
  gap: 14px;
}
.adjust-column {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.conflict {
  color: #b45309;
  font-size: 0.85rem;
  margin: 0;
}
.review-actions {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 6px;
}
.ai-selection-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-top: 8px;
}
.latest-details {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-top: 8px;
}
.latest-details label {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.curriculum-version-detail {
  margin-top: 10px;
  display: grid;
  gap: 10px;
}
.curriculum-version-group {
  border: 1px solid var(--kgm-border);
  border-radius: 8px;
  padding: 10px;
  min-width: 0;
}
.curriculum-version-group h5 {
  margin: 0.1rem 0 0.5rem;
  font-size: 0.95rem;
}
.curriculum-version-row {
  display: grid;
  grid-template-columns: 120px minmax(0, 1fr);
  gap: 10px;
  align-items: start;
  padding: 0.25rem 0;
  border-top: 1px dashed var(--kgm-border);
}
.curriculum-version-row:first-of-type {
  border-top: 0;
}
.curriculum-version-row .row-label {
  color: var(--kgm-muted);
  font-size: 0.82rem;
}
.curriculum-version-row .row-value {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  font-size: 0.88rem;
}
.curriculum-version-row .row-value.long {
  max-height: 16em;
  overflow-y: auto;
}
.curriculum-version-document {
  display: grid;
  gap: 6px;
}
.curriculum-version-document-note {
  margin: 0.1rem 0;
}
.curriculum-version-document-section {
  border: 1px solid var(--kgm-border);
  border-radius: 8px;
  padding: 8px 10px;
  background: var(--kgm-bg);
  min-width: 0;
}
.curriculum-version-document-section summary {
  cursor: pointer;
  font-weight: 600;
  font-size: 0.9rem;
  color: var(--kgm-text);
}
.curriculum-version-document-block {
  margin: 0.4rem 0;
}
.doc-section-label {
  margin: 0.2rem 0 0.1rem;
  color: var(--kgm-accent);
  font-size: 0.82rem;
}
.doc-text {
  margin: 0.15rem 0;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  font-size: 0.88rem;
}
.doc-text.heading {
  font-weight: 600;
}
.doc-quote {
  margin: 0.1rem 0 0.2rem;
  color: var(--kgm-muted);
  font-size: 0.8rem;
  border-left: 2px solid var(--kgm-border);
  padding-left: 8px;
}
.muted {
  color: var(--kgm-muted);
  font-size: 0.85rem;
}
@media (max-width: 900px) {
  .form-grid,
  .pair-grid {
    grid-template-columns: 1fr;
  }
  .form-grid .wide {
    grid-column: auto;
  }
}
.reading-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}
.reading-head h3 {
  margin: 0 0 4px;
}
.reading-head > .el-button {
  flex-shrink: 0;
}
.read-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(160px, 1fr));
  gap: 12px 18px;
  margin-top: 12px;
}
.read-item {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
}
.read-label {
  color: var(--kgm-muted);
  font-size: 0.85rem;
}
.read-value {
  white-space: pre-wrap;
  word-break: break-word;
}
.read-block {
  display: flex;
  flex-direction: column;
  gap: 6px;
  min-width: 0;
}
.read-text {
  white-space: pre-wrap;
  word-break: break-word;
  line-height: 1.65;
  min-height: 1.5em;
}
.read-long {
  margin-top: 10px;
}
.read-pair {
  margin-top: 12px;
}
.curriculum-modal {
  display: flex;
  flex-direction: column;
  gap: 12px;
  max-height: 65vh;
  overflow-y: auto;
  padding-right: 4px;
}
.curriculum-modal .form-grid {
  margin-top: 0;
}
.modal-field {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.modal-ai-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
@media (max-width: 900px) {
  .read-grid {
    grid-template-columns: 1fr;
  }
  .read-pair {
    grid-template-columns: 1fr;
  }
}
.preview-section {
  margin-top: 12px;
}
.table-scroll {
  width: 100%;
  overflow-x: auto;
}
.read-click-edit { cursor: text; border-radius: 4px; }
.read-click-edit:hover,
.read-click-edit:focus-visible { outline: 1px solid var(--kgm-accent); outline-offset: 2px; }
.read-table {
  width: 100%;
  min-width: 860px;
  border-collapse: collapse;
}
.read-table th,
.read-table td {
  padding: 10px 8px;
  border-bottom: 1px solid var(--kgm-border);
  text-align: left;
  vertical-align: top;
}
.read-table thead th {
  color: var(--kgm-muted);
  font-weight: 600;
  white-space: nowrap;
}
.read-table tbody th[scope='row'] {
  width: 130px;
  color: var(--kgm-text);
  font-weight: 600;
  white-space: nowrap;
}
.read-table tr:last-child td,
.read-table tr:last-child th {
  border-bottom: none;
}
.preview-grid {
  grid-template-columns: repeat(2, minmax(180px, 1fr));
  margin-top: 0;
}
.preview-action-cell {
  white-space: nowrap;
}
.curriculum-preview-table .read-label {
  display: block;
}
.curriculum-layout {
  display: grid;
  grid-template-columns: 190px minmax(0, 1fr);
  gap: 18px;
  align-items: start;
  margin-top: 12px;
}
.curriculum-sections {
  position: sticky;
  top: 16px;
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px;
  background: var(--kgm-surface);
  border: 1px solid var(--kgm-border);
  border-radius: 12px;
}
.curriculum-sections-label {
  color: var(--kgm-muted);
  font-size: 0.8rem;
  font-weight: 600;
  letter-spacing: 0.04em;
}
.curriculum-nav-row {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  gap: 6px;
  align-items: center;
}
.curriculum-nav-row :deep(.el-button + .el-button) {
  margin-left: 0;
}
.curriculum-nav-read {
  min-height: 36px;
  justify-content: flex-start;
  text-align: left;
  white-space: normal;
}
.curriculum-nav-edit {
  min-height: 36px;
}
/* Embedded in the shell rail the local column collapses: the read/edit nav
   lives in #d1-page-navigation and the sheets keep the full content width. */
.curriculum-layout-teleported {
  grid-template-columns: minmax(0, 1fr);
}
.curriculum-sections.curriculum-sections-in-rail {
  position: static;
  margin-top: 0;
  padding: 0.6rem;
}
.curriculum-main-grid {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(240px, 280px);
  column-gap: 18px;
  row-gap: 0;
  align-items: start;
}
.curriculum-main-grid .preview-section {
  margin-top: 0;
}
.curriculum-sheet {
  background: var(--kgm-surface);
  border: 1px solid var(--kgm-border);
  padding: 0 16px 12px;
}
.curriculum-sheet-top {
  grid-column: 1;
  grid-row: 1;
  border-radius: 12px 12px 0 0;
  border-bottom: none;
}
.curriculum-sheet-bottom {
  grid-column: 1;
  grid-row: 2;
  border-radius: 0 0 12px 12px;
  border-top: 1px solid var(--kgm-border);
  padding-top: 0;
}
.curriculum-sheet-title {
  text-align: center;
  font-size: 1.15rem;
  font-weight: 600;
  padding: 16px 0 12px;
  border-bottom: 1px solid var(--kgm-border);
}
.curriculum-sheet-intro {
  padding-top: 12px;
}
.curriculum-sheet .table-scroll {
  margin-top: 0;
}
.curriculum-preview-table {
  min-width: 0;
  table-layout: fixed;
}
.curriculum-preview-table :deep([data-d1^="curriculum-inline-"]) {
  display: none;
}
.curriculum-inline-wide {
  display: flex;
  flex-direction: column;
  gap: 10px;
  margin: 14px 0;
  padding: 14px;
  border: 1px solid var(--kgm-accent);
  border-radius: 10px;
  background: var(--kgm-bg);
}
.curriculum-inline-wide-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}
.curriculum-inline-reference {
  display: flex;
  flex-direction: column;
  gap: 4px;
  color: var(--kgm-muted);
  font-size: 0.86rem;
}
.curriculum-inline-reference pre {
  margin: 0;
  max-height: 11rem;
  overflow: auto;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  color: var(--kgm-text);
  font-family: inherit;
}
.curriculum-inline-wide :deep(.el-textarea__inner) {
  width: 100%;
  min-height: 11rem;
  font-size: 0.95rem;
  line-height: 1.6;
}
.curriculum-preview-table th:first-child {
  width: 112px;
}
.curriculum-preview-table .preview-action-cell {
  width: 190px;
}
.curriculum-preview-table .read-text {
  overflow-wrap: anywhere;
}
.curriculum-rail {
  grid-column: 2;
  grid-row: 1 / span 2;
  position: sticky;
  top: 16px;
  margin-top: 0;
  border-radius: 12px;
}
.rail-head {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.curriculum-page-actions {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.curriculum-page-actions .rail-actions {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.curriculum-page-actions .el-button {
  margin-left: 0;
  width: 100%;
}
.curriculum-rail .ai-selection-row {
  flex-direction: column;
  align-items: stretch;
  gap: 10px;
}
.curriculum-rail .rail-field-select {
  width: 100%;
}
.curriculum-native-select {
  width: 100%;
  min-height: 34px;
  padding: 4px 8px;
  border: 1px solid var(--kgm-border);
  border-radius: 6px;
  background: var(--kgm-surface);
  color: var(--kgm-text);
  font: inherit;
}
.curriculum-native-select:focus-visible {
  outline: 2px solid var(--kgm-focus);
  outline-offset: 1px;
}
.curriculum-rail :deep(.el-button) {
  width: 100%;
  min-height: 42px;
}
.curriculum-rail :deep(.el-card__body) {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
@media (max-width: 980px) {
  .curriculum-layout {
    grid-template-columns: 150px minmax(0, 1fr);
    gap: 12px;
  }
  .curriculum-main-grid {
    grid-template-columns: 1fr;
  }
  .curriculum-sheet-bottom {
    grid-column: 1;
    grid-row: 2;
  }
  .curriculum-rail {
    grid-column: 1;
    grid-row: 3;
    position: static;
    margin-top: 16px;
  }
}
@media (max-width: 900px) {
  .preview-grid {
    grid-template-columns: 1fr;
  }
}
@media (max-width: 720px) {
  .curriculum-layout {
    grid-template-columns: 132px minmax(0, 1fr);
    gap: 10px;
  }
}
</style>