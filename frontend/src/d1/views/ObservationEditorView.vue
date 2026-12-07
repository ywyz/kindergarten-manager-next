<script setup lang="ts">
/**
 * D4 E09 observation editor: hand-written local HTTP page flow over the
 * reviewed observation services (product C1-C33, Contract §2-§6).
 *
 * The server draft is the content authority. The page keeps a form, saves
 * with the server revision/hash, retains un-adopted candidates without
 * blocking leave, and treats import / adopt / restore as explicit in-flight
 * writes that must settle before leaving. Photos are read through the
 * authenticated binary endpoint as bounded Blob chunks.
 */
import {
  computed,
  nextTick,
  onBeforeUnmount,
  watch,
  onMounted,
  ref,
} from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  apiDelete,
  apiGet,
  apiGetBlob,
  apiPatch,
  apiPost,
  apiUpload,
  ApiError,
  pathSegment,
} from '../client'
import { isIndeterminate } from '../operations'
import { taskStatusLabel, taskTypeLabel } from '../ai'
import { progressPhaseLabel } from '../ai-progress'
import AiInlineProgress, { type AiInlineItem } from '../ai-inline-progress.vue'
import type { AiTaskProgress, LocalContext } from '../types'
import type { BlockingDraft, SaveOutcome } from '../leave'
import {
  EVALUATION_KEYS,
  EVALUATION_LABELS,
  OBSERVATION_RECORD_TYPES,
  OBSERVATION_TARGETS,
  RECORD_TYPE_LABELS,
  TARGET_LABELS,
  ObservationFormError,
  availableTargets,
  candidateEditFromRaw,
  candidateEditSignature,
  chunkPhotos,
  editedCandidateFromEdit,
  emptyObservationForm,
  BASIC_FIELD_LABELS,
  observationAiMinimumMissing,
  observationBaselineFromPayload,
  observationBasicMissing,
  observationContradictions,
  observationFormFromPayload,
  observationIdentity,
  observationIsDirty,
  observationPayloadFromForm,
  isSupportedObservationPhoto,
  subjectNames,
  type EvaluationKey,
  type ObservationCandidateEdit,
  type ObservationCurrent,
  type ObservationForm,
  type ObservationHistoryDetail,
  type ObservationHistoryItem,
  type ObservationListItem,
  type ObservationListPayload,
  type ObservationPayload,
  type ObservationPhoto,
  type ObservationRecordType,
  type ObservationSaveResult,
  type ObservationTarget,
} from '../observation'
import { PhotoUrlCache } from '../observation-photos'
import {
  OBSERVATION_SECTIONS,
  observationDisplay,
  observationEvaluationRows,
  observationSectionInfo,
  observationSectionSignature,
  observationSubjectList,
  type ObservationSectionKey,
} from '../observation-layout-sections'

const props = defineProps<{
  context: LocalContext
  observationId: string
  frozen: boolean
  /** Shell left-rail target (#d1-page-navigation); empty renders inline. */
  navigationTarget?: string
}>()

const emit = defineEmits<{
  (e: 'register-editor', bridge: EditorBridge | null): void
  (
    e: 'leave',
    kind: 'observations' | 'settings',
    run: () => Promise<'left' | 'stayed'> | 'left' | 'stayed',
  ): void
  (e: 'refresh-context'): void
  (e: 'busy', value: boolean): void
  (e: 'request-export', item: ObservationListItem): void
}>()

interface EditorBridge {
  isDirty: () => boolean
  identity: () => string
  settle: () => Promise<void>
  saveCurrent: () => Promise<SaveOutcome>
  blockingDraft?: () => BlockingDraft | null
}

type Phase = 'loading' | 'ready' | 'saving' | 'conflict' | 'save_failed' | 'failed'
type SaveReason = 'auto' | 'manual' | 'leave' | 'pre_restore' | 'pre_export'
type TermDecision = 'keep_current' | 'assign_selected' | 'unassigned'

interface SaveResult {
  status: SaveOutcome
  message?: string
}

interface ConflictState {
  server: ObservationCurrent | null
}

interface IndeterminateState {
  requestId: string
  expectedRevision: number
  submitted: ObservationPayload
  submittedPhotos: { asset_id: string; caption: string | null }[]
  reason: SaveReason
  epochAtSubmit: number
  decision: { decision: TermDecision; selectedTermId: string | null } | null
}

interface PendingMaterial {
  kind: 'import' | 'caption' | 'order' | 'remove'
  requestId: string
  expectedRevision: number
  assetId: string
  label: string
  body?: Record<string, unknown>
  file?: File
}

interface PendingAdopt {
  requestId: string
  candidateId: string
  targets: ObservationTarget[]
  previewToken: string
  reviewDecision: 'adopt_reviewed' | null
  epoch: number
  revision: number
  hash: string
}

interface AdoptionIntent {
  candidateId: string
  targets: ObservationTarget[]
  edited: Record<string, unknown>
  editSignature: string
  epoch: number
}

interface ObservationAiTask {
  id: string
  task_type: 'game_observation_generate' | 'game_observation_rewrite'
  status: string
  reason: string | null
  candidate_id: string | null
  created_at?: string | null
  retry_requires_ack?: boolean
  execution?: { id: string; attempt_no?: number | null } | null
}

interface AiRetryState {
  taskId: string
  executionId: string
  taskType: 'game_observation_generate' | 'game_observation_rewrite'
  status: string
  reason: string
  requiresAck: boolean
  candidateId: string | null
}

interface AiRetryPending {
  requestId: string
  taskId: string
  executionId: string
  ack: boolean
}

interface TermDialogState {
  visible: boolean
  options: { id: string; name: string; start_date: string; end_date: string }[]
  reason: string
  choice: string
  standalone: boolean
  resolve: ((value: { decision: TermDecision; selectedTermId: string | null } | null) => void) | null
}

interface CandidateDetail {
  id: string
  candidate_hash: string
  task_type: string
  available_targets: string[]
  adoption_state: string
  review_warning: { code?: string; message?: string } | null
  review_fragments: { target: string; text: string; start: number; end: number }[]
  source_change?: Record<string, unknown> | null
  source?: {
    source_revision?: number
    dependency_hash?: string
    target?: string | null
    dependencies?: {
      observation_process?: string | null
      rewrite_source?: string | null
      target?: string | null
      [key: string]: unknown
    }
    internal_context?: {
      missing_fields?: string[]
      warnings?: { code?: string; message?: string }[]
    }
  } | null
  raw_candidate: Record<string, unknown>
}

interface AdoptionPreview {
  adoption_token: string
  expires_at: string
  candidate_id: string
  candidate_hash: string
  draft_revision: number
  draft_hash: string
  selected_targets: string[]
  before: Record<string, unknown>
  after: Record<string, unknown>
  changed: boolean
  source_state: string
  requires_review_decision: boolean
  allowed_review_decisions: string[]
  diff: Record<string, unknown>
  warning: { code?: string; message?: string } | null
  fragments: { target: string; text: string }[]
}

interface RestoreRequest {
  requestId: string
  sourceVersion: number
  baseRevision: number
  baseHash: string
  termDecision: 'keep_history' | 'keep_current' | 'assign_selected' | 'unassigned'
  selectedTermId: string | null
  useCurrentTermName: boolean
  token: string
}

interface RestorePreview {
  restore_token: string
  source_version: number
  base_draft_revision: number
  base_draft_hash: string
  effective_payload_hash: string
  effective_term_id: string | null
  effective_payload: ObservationPayload
  photos: ObservationPhoto[]
  source_term_name?: string | null
  target_term_name?: string | null
  expires_at: string
  warnings: string[]
}

const phase = ref<Phase>('loading')
const current = ref<ObservationCurrent | null>(null)
const form = ref<ObservationForm>(emptyObservationForm())
const baseline = ref<ObservationPayload | null>(null)
const recordType = ref<ObservationRecordType>('public')
const errorText = ref('')
const locked = ref(false)
const autoSaving = ref(false)
const composing = ref(false)
const epoch = ref(0)
const conflict = ref<ConflictState | null>(null)
const indeterminate = ref<IndeterminateState | null>(null)
const retainPending = ref(false)
const latestVersionHash = ref<string | null>(null)
const termNotice = ref('')
const autoTimer = ref<ReturnType<typeof setTimeout> | null>(null)
type InlineObservationField =
  | 'goal'
  | 'process'
  | 'environment'
  | 'support'
  | `eval.${EvaluationKey}`
const inlineBodyField = ref<InlineObservationField | null>(null)
const autoSaveDeferred = ref(false)
let inFlight: Promise<SaveResult> | null = null
let inFlightReason: SaveReason | null = null
let editorAlive = true
let saveGeneration = 0
let loadSeq = 0
let candidateSeq = 0
let candidateListSeq = 0
let historySeq = 0
let photoSeq = 0
let taskListSeq = 0

const termDialog = ref<TermDialogState>({
  visible: false,
  options: [],
  reason: '',
  choice: 'keep_current',
  standalone: false,
  resolve: null,
})

const photos = ref<ObservationPhoto[]>([])
const photoChunk = ref(0)
const photoUrls = ref<Record<string, string>>({})
const photoFailures = ref<Record<string, string>>({})
const photoLoadError = ref('')
const uploadBusy = ref(false)
const photoDragActive = ref(false)
let photoDragDepth = 0
const exportBusy = ref(false)
const photoBusy = ref(false)
const photoDialogOpen = ref(false)
const photoDialogFocus = ref<HTMLElement | null>(null)
const fileInput = ref<HTMLInputElement | null>(null)
const photoSection = ref<HTMLElement | null>(null)
const candidateAudit = ref<HTMLElement | null>(null)
const PHOTO_CHUNK_SIZE = 8
const photoChunks = computed(() => chunkPhotos(photos.value, PHOTO_CHUNK_SIZE))
const visiblePhotos = computed(
  () => photoChunks.value[photoChunk.value] ?? [],
)
const photoCache = new PhotoUrlCache({
  load: (assetId, signal) =>
    apiGetBlob(
      `/api/observations/${pathSegment(props.observationId)}/photos/${pathSegment(assetId)}/derivatives/ai/content`,
      signal,
    ),
})

const aiTaskId = ref('')
const aiTaskStatus = ref('')
const aiTaskPhase = ref('')
const aiTaskReason = ref('')
const aiTaskElapsedMs = ref(0)
// Provider-returned displayable reasoning for the bound task/execution/attempt.
// It is diagnostic text only and never becomes draft content.
const aiTaskReasoning = ref('')
const aiTaskProgressAvailable = ref(false)
const aiTaskProgressTruncated = ref(false)

const aiTaskExecutionId = ref('')
const aiTaskAttemptNo = ref<number | null>(null)
const aiTaskSeq = ref(0)
const aiBusy = ref(false)
const aiIntent = ref(false)
const aiSubmitBusy = ref(false)
const aiUnknown = ref<{ requestId: string } | null>(null)

const aiRetryState = ref<AiRetryState | null>(null)
const aiRetryAck = ref(false)
const aiRetryBusy = ref(false)
const aiRetryIntent = ref(false)
const aiRetryUnknown = ref<AiRetryPending | null>(null)
const aiRetryNotice = ref('')
const aiAwaitingNewExecution = ref(false)
const aiPreviousExecutionId = ref('')
interface AiAutoAdoptOrigin {
  taskId: string
  observationId: string
  taskType: 'game_observation_generate' | 'game_observation_rewrite'
  epoch: number
  revision: number
  hash: string
}
const aiAutoAdoptOrigin = ref<AiAutoAdoptOrigin | null>(null)
const aiAutoAdoptBusy = ref(false)
const aiAutoAdoptHandled = new Set<string>()
const aiAutoAdoptResult = ref<'applied' | 'skipped' | 'none' | ''>('')
const autoAdoptNotice = ref('')
const candidates = ref<{ id: string; task_type: string; created_at: string }[]>([])
const candidateCursor = ref<string | null>(null)
const candidateId = ref('')
const candidateDetail = ref<CandidateDetail | null>(null)
const candidateOpen = ref(false)
const candidateOriginalSource = computed<string | null>(() => {
  const detail = candidateDetail.value
  const dependencies = detail?.source?.dependencies
  if (!detail || !dependencies) return null
  if (detail.task_type === 'game_observation_generate') {
    return typeof dependencies.observation_process === 'string'
      ? dependencies.observation_process
      : ''
  }
  if (detail.task_type === 'game_observation_rewrite') {
    return typeof dependencies.rewrite_source === 'string'
      ? dependencies.rewrite_source
      : null
  }
  return null
})
const candidateOriginalLabel = computed(() =>
  candidateDetail.value?.task_type === 'game_observation_rewrite'
    ? '生成前已保存原文（只读，单栏重写来源）'
    : '生成前已保存原文（只读）',
)
const candidateDetailLoading = ref(false)
const candidateDetailError = ref('')
const candidateTargets = ref<ObservationTarget[]>([])
const candidateEdit = ref<ObservationCandidateEdit>({})
const candidateEditBaseline = ref('')
const candidateEditSignatureAtPreview = ref('')
const adoptionPreview = ref<AdoptionPreview | null>(null)
const reviewChecked = ref(false)
const adoptBusy = ref(false)
const adoptionFlowBusy = ref(false)
const previewEpoch = ref(-1)
const previewCandidateId = ref('')
const adoptUnknown = ref<PendingAdopt | null>(null)
const adoptCommitted = ref<{
  result: {
    changed: boolean
    revision: number
    payload_hash: string
    current_version: number | null
    result_version: number
    selected_targets: string[]
  }
  snapshotEpoch: number
  candidateId: string
  targets: string[]
} | null>(null)
const adoptReadBusy = ref(false)
const regenerateInstruction = ref('')
const regenerateBaseCandidateId = ref('')
const regeneratedCandidateId = ref('')

const historyOpen = ref(false)
const historyItems = ref<ObservationHistoryItem[]>([])
const historyDetail = ref<ObservationHistoryDetail | null>(null)
const historyBusy = ref(false)
const historySettling = ref(false)
// 2026-11-22 repair: the single auxiliary "任务" dialog carries this record's
// AI task list next to the version history. Read-only; retries and candidate
// review keep living in the record rail.
const aiTaskRows = ref<ObservationAiTask[]>([])
const aiTaskListLoading = ref(false)
const aiTaskListError = ref('')
let aiTaskListSeq = 0
interface AiTaskRowProgress {
  progress: AiTaskProgress | null
  error: string
}
// Task-history diagnostics are read once per explicit load for a bounded number
// of newest rows. This is not a polling loop over all historical tasks.
const AI_TASK_PROGRESS_ROW_LIMIT = 20
const aiTaskRowProgress = ref<Record<string, AiTaskRowProgress>>({})
const restorePreview = ref<RestorePreview | null>(null)
const restoreTermDecision = ref<
  'keep_history' | 'keep_current' | 'assign_selected' | 'unassigned'
>('keep_history')
const restoreTermId = ref('')
const restoreUseCurrentTermName = ref(false)
const restoreBusy = ref(false)
const restoreUnknown = ref(false)
const restoreNotice = ref('')
const restoreLocked = computed(
  () => restoreBusy.value || restoreUnknown.value || historySettling.value,
)
let historyRequestId = ''

const restoreHistoryTermName = computed(() => {
  const termId = historyDetail.value?.payload.term_id ?? null
  if (!termId) return '未归属学期'
  return props.context.terms.find((term) => term.id === termId)?.name ?? '历史学期已移除'
})
const restoreTargetTermName = computed(
  () => restorePreview.value?.target_term_name ?? '目标学期（预览后显示）',
)
const restoreCanReissueTermName = computed(() => {
  const termId = historyDetail.value?.payload.term_id ?? null
  return Boolean(
    termId && props.context.terms.some((term) => term.id === termId),
  )
})

watch([restoreTermDecision, restoreTermId, restoreUseCurrentTermName], () => {
  if (restoreUnknown.value) return
  if (restorePreview.value || restoreRequest.value) {
    restorePreview.value = null
    restoreRequest.value = null
    restoreNotice.value = '学期选择已变化：请重新预览恢复'
  }
})
const restoreEpoch = ref(-1)
const restoreRequest = ref<RestoreRequest | null>(null)
const historyPhotoUrls = ref<Record<string, string>>({})
const historyPhotoChunk = ref(0)
const historyPhotoFailures = ref<Record<string, string>>({})
const historyPhotoCache = new PhotoUrlCache({
  load: (assetId, signal) =>
    apiGetBlob(
      `/api/observations/${pathSegment(props.observationId)}/photos/${pathSegment(assetId)}/derivatives/ai/content`,
      signal,
    ),
  max: 8,
})

const pendingMaterial = ref<PendingMaterial | null>(null)

// -- left section directory + independent modal copy -------------------------
interface ObservationSectionModal {
  key: ObservationSectionKey
  observationId: string
  identity: string
  epoch: number
  generation: number
  revision: number | null
  baseline: string
  focusTarget: HTMLElement | null
  form: ObservationForm
}

const activeObservationSection = ref<ObservationSectionKey>('basic')
const sectionDialogOpen = ref(false)
const sectionModal = ref<ObservationSectionModal | null>(null)
const sectionConflict = ref(false)
/** Exact draft-section signature the teacher acknowledged at the last warning. */
const sectionConflictSignature = ref<string | null>(null)
const sectionNotice = ref('')
const modalComposing = ref(false)
const sectionApplying = ref(false)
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

const activeObsSectionInfo = computed(() => observationSectionInfo(activeObservationSection.value))
const activeObsSectionEditable = computed(() => activeObsSectionInfo.value.editable)
const sectionModalTitle = computed(() => (
  sectionModal.value ? `编辑本栏 · ${observationSectionInfo(sectionModal.value.key).label}` : '编辑本栏'
))

function cloneObservationForm(source: ObservationForm): ObservationForm {
  return {
    observation_date: source.observation_date,
    start_time: source.start_time,
    end_time: source.end_time,
    school_name: source.school_name,
    class_name: source.class_name,
    observer_name: source.observer_name,
    adult_count: source.adult_count,
    child_count: source.child_count,
    age_years: source.age_years,
    subjects: [...source.subjects],
    environment: source.environment,
    observation_goal: source.observation_goal,
    observation_process: source.observation_process,
    support_strategy: source.support_strategy,
    analysis_evaluation: { ...source.analysis_evaluation },
  }
}

/** Pending modal input is not part of the body draft yet; leave must not drop it. */
const sectionModalDirty = computed(() => {
  const modal = sectionModal.value
  if (!modal) return false
  return observationSectionSignature(modal.key, modal.form) !== modal.baseline
})

const observationSectionNav = computed(() => OBSERVATION_SECTIONS.map((section) => ({
  ...section,
  badge: observationSectionBadge(section.key),
})))

/** Six direct section entries: five text sections plus independent photo management. */
const observationQuickSections = computed(() =>
  observationSectionNav.value.filter((section) => section.key !== 'ai'),
)

const sectionBasicMissing = computed(() => (
  sectionModal.value ? observationBasicMissing(sectionModal.value.form) : []
))
const sectionContradictions = computed(() => (
  sectionModal.value ? observationContradictions(sectionModal.value.form) : []
))

function observationSectionBadge(key: ObservationSectionKey): string {
  if (key === 'basic') return form.value.observation_date || '无日期'
  if (key === 'subjects') {
    const names = observationSubjectList(form.value.subjects)
    return names.length ? `${names.length} 位幼儿` : '未填写'
  }
  if (key === 'body') {
    return form.value.observation_goal.trim() || form.value.observation_process.trim() ? '已填写' : '未填写'
  }
  if (key === 'evaluation') {
    const filled = observationEvaluationRows(form.value).filter((row) => row.value.trim()).length
    return `${filled}/5`
  }
  if (key === 'support') return form.value.support_strategy.trim() ? '已填写' : '未填写'
  if (key === 'photos') return `${photos.value.length} 张`
  return aiBusy.value ? '进行中' : '候选与任务'
}

function selectObservationSection(key: ObservationSectionKey): void {
  if (sectionDialogOpen.value) return
  activeObservationSection.value = key
}

function openObservationSection(key: ObservationSectionKey, event?: MouseEvent): void {
  if (key === 'photos') {
    openPhotoManager(event)
    return
  }
  openSectionEditor(key, event)
}

function inlineObservationMarker(field: InlineObservationField): string {
  if (field === 'goal') return 'obs-goal-inline'
  if (field === 'process') return 'obs-process-inline'
  if (field === 'environment') return 'obs-environment-inline'
  if (field === 'support') return 'obs-support-inline'
  return `obs-eval-inline-${field.slice('eval.'.length)}`
}
function editInlineBody(field: InlineObservationField): void {
  if (props.frozen || editDisabled.value || sectionDialogOpen.value) return
  inlineBodyField.value = field
  void nextTick().then(() => {
    const host = document.querySelector(
      `[data-d1="${inlineObservationMarker(field)}"]`,
    ) as HTMLElement | null
    const input = host?.matches('input,textarea')
      ? host
      : host?.querySelector('input,textarea') as HTMLElement | null
    input?.focus()
  })
}
function finishInlineBody(): void {
  if (!inlineBodyField.value) return
  inlineBodyField.value = null
  onUserInput()
  if (!autoSaveBlocked() && needsSave.value) void saveCurrent('auto')
}
function setInlineEvaluation(key: EvaluationKey, value: string): void {
  form.value.analysis_evaluation[key] = value
  onUserInput()
}

function openSectionEditor(key: ObservationSectionKey, event?: MouseEvent): void {
  const info = observationSectionInfo(key)
  if (!info.editable || props.frozen || editDisabled.value || sectionDialogOpen.value) return
  activeObservationSection.value = key
  // Keep the opening version stable while the modal owns its independent copy:
  // remember a pending body auto-save so it can resume after the modal closes
  // and any temporary blocker (e.g. frozen) clears.
  if (autoTimer.value !== null) {
    clearTimeout(autoTimer.value)
    autoTimer.value = null
    if (needsSave.value) autoSaveDeferred.value = true
  }
  releaseModalComposition()
  sectionModalSeq += 1
  sectionConflict.value = false
  sectionConflictSignature.value = null
  sectionNotice.value = ''
  sectionModal.value = {
    key,
    observationId: props.observationId,
    identity: identity.value,
    epoch: epoch.value,
    generation: sectionModalSeq,
    revision: current.value?.revision ?? null,
    baseline: observationSectionSignature(key, form.value),
    focusTarget: (event?.currentTarget as HTMLElement | null) ?? null,
    form: cloneObservationForm(form.value),
  }
  sectionDialogOpen.value = true
}

function closeSectionEditor(): void {
  const modal = sectionModal.value
  sectionModal.value = null
  sectionConflict.value = false
  sectionConflictSignature.value = null
  sectionNotice.value = ''
  releaseModalComposition()
  sectionModalSeq += 1
  const target = modal?.focusTarget
  if (target && typeof target.focus === 'function') {
    void nextTick(() => {
      try { target.focus() } catch { /* detached node */ }
    })
  }
  // Resume the original deferred auto-save contract: scheduleAutoSave decides
  // whether a temporary blocker (frozen/modal/locked/receipt) must defer it.
  if (editorAlive) scheduleAutoSave()
}

function cancelSectionEditor(): void {
  sectionDialogOpen.value = false
}

watch(sectionDialogOpen, (open) => {
  if (!open) closeSectionEditor()
}, { flush: 'sync' })

function addSectionSubject(): void {
  const modal = sectionModal.value
  if (!modal) return
  modal.form.subjects.push('')
}

function removeSectionSubject(index: number): void {
  const modal = sectionModal.value
  if (!modal) return
  modal.form.subjects.splice(index, 1)
}

async function applySectionEditor(): Promise<void> {
  if (sectionApplying.value) return
  const initial = sectionModal.value
  if (!initial) return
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
  commitSectionEditor()
}

function commitSectionEditor(): void {
  const modal = sectionModal.value
  if (!modal) return
  if (modal.generation !== sectionModalSeq) return
  if (props.frozen || editDisabled.value) {
    sectionNotice.value = '当前还有保存或其他操作正在进行：请等待完成后再填回，弹窗内容已保留'
    return
  }
  if (modal.observationId !== props.observationId || modal.key !== activeObservationSection.value) {
    sectionNotice.value = '记录或栏目已变化：弹窗内容未填回，请取消后重新打开本栏'
    return
  }
  if (modal.identity !== identity.value) {
    sectionNotice.value = '本份记录的编辑状态已变化：弹窗内容未填回，请取消后重新打开本栏'
    return
  }
  if ((current.value?.revision ?? null) !== modal.revision) {
    sectionNotice.value = '观察记录版本已变化：弹窗内容未填回，请取消后重新打开本栏'
    return
  }
  const currentSignature = observationSectionSignature(modal.key, form.value)
  if (sectionConflict.value) {
    if (sectionConflictSignature.value !== currentSignature) {
      sectionConflictSignature.value = currentSignature
      sectionNotice.value = '本栏内容又发生变化：请核对最新内容后再次点“仍然填回”'
      return
    }
  } else if (currentSignature !== modal.baseline) {
    sectionConflict.value = true
    sectionConflictSignature.value = currentSignature
    sectionNotice.value = '本栏内容在弹窗打开后已变化：请核对后再次点“仍然填回”'
    return
  }
  if (!sectionModalDirty.value && !sectionConflict.value) {
    sectionDialogOpen.value = false
    return
  }
  if (modal.key === 'basic') {
    form.value.observation_date = modal.form.observation_date
    form.value.start_time = modal.form.start_time
    form.value.end_time = modal.form.end_time
    form.value.school_name = modal.form.school_name
    form.value.class_name = modal.form.class_name
    form.value.observer_name = modal.form.observer_name
    form.value.adult_count = modal.form.adult_count
    form.value.child_count = modal.form.child_count
    form.value.age_years = modal.form.age_years
  } else if (modal.key === 'subjects') {
    form.value.subjects = [...modal.form.subjects]
    form.value.environment = modal.form.environment
  } else if (modal.key === 'body') {
    form.value.observation_goal = modal.form.observation_goal
    form.value.observation_process = modal.form.observation_process
  } else if (modal.key === 'evaluation') {
    form.value.analysis_evaluation = { ...modal.form.analysis_evaluation }
  } else if (modal.key === 'support') {
    form.value.support_strategy = modal.form.support_strategy
  }
  sectionDialogOpen.value = false
  onUserInput()
}

const recordLabel = computed(
  () => RECORD_TYPE_LABELS[recordType.value] ?? recordType.value,
)
const dirty = computed(() =>
  observationIsDirty(form.value, recordType.value, baseline.value),
)
const captionDirty = computed(() => {
  if (!current.value) return false
  const server = new Map(
    current.value.photos.map((item) => [item.asset_id, item.caption ?? null]),
  )
  return photos.value.some(
    (item) => (server.get(item.asset_id) ?? null) !== (item.caption ?? null),
  )
})
const candidateEditDirty = computed(
  () =>
    candidateOpen.value &&
    candidateDetail.value !== null &&
    candidateEditSignature(candidateEdit.value) !== candidateEditBaseline.value,
)
const needsSave = computed(
  () => dirty.value || captionDirty.value || retainPending.value,
)
const writeBlocked = computed(
  () =>
    uploadBusy.value ||
    photoBusy.value ||
    adoptBusy.value ||
    restoreBusy.value ||
    historySettling.value ||
    pendingMaterial.value !== null ||
    adoptUnknown.value !== null ||
    adoptCommitted.value !== null ||
    restoreUnknown.value ||
    aiUnknown.value !== null ||
    aiRetryUnknown.value !== null,
)
const externalBusy = computed(
  () =>
    locked.value ||
    writeBlocked.value ||
    adoptionFlowBusy.value ||
    aiIntent.value ||
    aiSubmitBusy.value ||
    aiRetryIntent.value ||
    aiRetryBusy.value ||
    exportBusy.value ||
    indeterminate.value !== null ||
    phase.value === 'saving',
)
watch(externalBusy, (value) => emit('busy', value), { immediate: true })
watch(
  [
    () => props.frozen,
    sectionDialogOpen,
    locked,
    exportBusy,
    phase,
    conflict,
    indeterminate,
    adoptCommitted,
    () => termDialog.value.visible,
    writeBlocked,
  ],
  () => { resumeDeferredAutoSave() },
)
const editBlocked = computed(
  () =>
    props.frozen ||
    exportBusy.value ||
    phase.value === 'loading' ||
    writeBlocked.value,
)
const editDisabled = computed(
  () => editBlocked.value || locked.value || autoSaving.value,
)
// Automatic saves must never disable or replace the text the teacher is
// typing. Manual/leave saves and other active mutations still block editing.
const typingDisabled = computed(
  () => editBlocked.value || locked.value,
)
const termLabel = computed(() => {
  const termId = current.value?.payload?.term_id ?? null
  if (!termId) return '未归属学期'
  const term = props.context.terms.find((item) => item.id === termId)
  return term?.name ?? '学期已移除'
})
const identity = computed(() =>
  current.value
    ? `observation:${observationIdentity(current.value.observation_id, epoch.value)}`
    : 'none',
)
const subjectText = computed(() => subjectNames(current.value?.payload ?? null))
const basicMissing = computed(() => observationBasicMissing(form.value))
const contradictions = computed(() => observationContradictions(form.value))
const aiMinimumMissing = computed(() =>
  observationAiMinimumMissing(form.value, photos.value.length),
)
const aiMinimumReady = computed(() => aiMinimumMissing.value.length === 0)

const AI_STATUS_LABELS: Record<string, string> = {
  pending: '排队中',
  claimed: '已领取',
  dispatching: '正在请求',
  retry_wait: '等待安全重试',
  paused: '已暂停',
  succeeded: '已完成',
  failed: '失败',
  outcome_unknown: '结果不明',
  cancelled: '已取消',
}
const AI_REASON_LABELS: Record<string, string> = {
  provider_error: '供应商请求失败',
  source_changed: '输入资料已变化',
  output_invalid: '模型输出无法使用',
  input_invalid: '发送资料不符合要求',
  timeout: '请求超时',
  network: '网络不可用',
  credential: 'AI 配置或凭据不可用',
  material: '照片或正文材料不可用',
  contract: '提示词或输出合同不可用',
  cancelled: '任务已取消',
  paused: '任务已暂停',
  auth_rejected: 'AI 配置或凭据被拒绝',
  rate_limited: '供应商限流',
  endpoint_blocked: '端点被安全策略拒绝',
  response_header_timeout: '已发出请求，但等待供应商响应头超时；结果不确定，不会自动重发',
  malformed_response: '供应商响应格式异常，无法解析；不会自动重发',
  incomplete_transfer: '响应传输中断；结果不确定，不会自动重发',
  wire_framing_invalid: '响应分帧无效，传输未完整结束；结果不确定，不会自动重发',
  reasoning_only: '只收到思考过程，没有可用的四栏正文；首次已自动重试一次',
  output_length: '供应商输出达到长度上限，四栏正文被截断；首次已自动重试一次',
  candidate_contract_invalid: '响应已完整收到，但四栏结构校验未通过；首次已自动重试一次',
  user_stop: '用户停止',
}
const aiTaskStatusLabel = computed(
  () => AI_STATUS_LABELS[aiTaskStatus.value] ?? '状态未知',
)
const aiTaskReasonLabel = computed(
  () => AI_REASON_LABELS[aiTaskReason.value] ?? '未识别原因',
)
const aiRetryBlockedBySource = computed(
  () => aiRetryState.value?.reason === 'source_changed',
)
const aiRetryActionLabel = computed(() =>
  aiRetryState.value?.taskType === 'game_observation_rewrite'
    ? '重试本次单栏重写'
    : '重试本次生成',
)
const aiRetryReasonLabel = computed(
  () => AI_REASON_LABELS[aiRetryState.value?.reason ?? ''] ?? '未识别原因',
)
const aiRetryTitle = computed(() => {
  const status = aiRetryState.value?.status
  if (status === 'outcome_unknown') return 'AI 结果不明'
  if (status === 'paused') return 'AI 任务已暂停'
  return 'AI 任务失败'
})
const aiRetryAlertType = computed(() =>
  aiRetryState.value?.status === 'failed' ? 'error' : 'warning',
)

const aiInlineDismissed = ref(false)
const aiInlineReasoning = computed(() =>
  aiTaskReasoning.value.trim() === '' ? '' : aiTaskReasoning.value,
)
const aiInlineReasoningTruncated = computed(
  () => aiInlineReasoning.value !== '' && aiTaskProgressTruncated.value,
)
const aiInlineReasoningUnavailable = computed(() => {
  if (aiInlineReasoning.value !== '') return false
  if (!aiTaskStatus.value) return false
  if (['pending', 'claimed', 'dispatching', 'retry_wait'].includes(aiTaskStatus.value)) {
    return false
  }
  return (
    aiTaskProgressAvailable.value
    || ['unavailable', 'completed', 'failed', 'unknown', 'cancelled', 'paused'].includes(aiTaskPhase.value)
    || ['succeeded', 'failed', 'outcome_unknown', 'paused', 'cancelled'].includes(aiTaskStatus.value)
  )
})
const aiSuccessSummary = computed(() => {
  if (aiAutoAdoptResult.value === 'applied') {
    return autoAdoptNotice.value
      ? `生成完成：${autoAdoptNotice.value}`
      : '生成成功已自动填入当前草稿；任务和来源提示保留，请核对后保存。'
  }
  if (aiAutoAdoptResult.value === 'skipped') {
    return '生成已完成，但当前草稿或页面状态已变化：未自动覆盖；候选已保留在右侧候选列表。'
  }
  return '生成已完成；候选与任务记录已保留。'
})
const aiInlineItems = computed<AiInlineItem[]>(() => {
  if (!aiTaskStatus.value || aiInlineDismissed.value) return []
  const type = aiRetryState.value?.taskType
  const title =
    type === 'game_observation_rewrite'
      ? '游戏观察 · 单栏重写'
      : type === 'game_observation_generate'
        ? '游戏观察 · 四栏生成'
        : '游戏观察 · AI 生成'
  const actions: AiInlineItem['actions'] = []
  if (
    aiTaskStatus.value === 'failed'
    && aiRetryState.value
    && !aiRetryBlockedBySource.value
  ) {
    actions.push({
      key: 'retry',
      label: aiRetryState.value?.requiresAck ? '确认可能重复计费并重试' : '手动重试',
      kind: 'danger',
      disabled: aiBusy.value || aiRetryBusy.value,
    })
  }
  if (aiTaskStatus.value === 'outcome_unknown' || aiTaskStatus.value === 'paused') {
    actions.push({ key: 'reveal', label: '核对任务' })
  }
  return [
    {
      key: 'observation-ai',
      title,
      phase: aiTaskPhase.value || aiTaskStatus.value,
      status: aiTaskStatus.value,
      detail: aiTaskAttemptNo.value ? `第 ${aiTaskAttemptNo.value} 次尝试` : '',
      summary:
        aiTaskStatus.value === 'retry_wait'
          ? '本次未生成候选，正在用同一输入自动重试；请勿重复提交。'
          : aiTaskStatus.value === 'failed'
            ? `失败原因：${aiTaskReasonLabel.value}；原正文、照片与已保存版本已保留。`
            : aiTaskStatus.value === 'outcome_unknown'
              ? '无法确认供应商是否已处理；不会自动重发，请先核对回执。'
              : aiTaskStatus.value === 'succeeded'
                ? aiSuccessSummary.value
                : '',
      reasoning: aiInlineReasoning.value || undefined,
      reasoningTruncated: aiInlineReasoningTruncated.value || undefined,
      reasoningUnavailable: aiInlineReasoningUnavailable.value || undefined,
      elapsedSeconds: aiTaskElapsedMs.value
        ? Math.max(0, Math.round(aiTaskElapsedMs.value / 1000))
        : undefined,
      attemptNo: aiTaskAttemptNo.value,
      actions,
      dismissible: !['pending', 'claimed', 'dispatching', 'retry_wait'].includes(aiTaskStatus.value),
    },
  ]
})

function onAiInlineAction(_key: string, action: string): void {
  if (action === 'retry') {
    // A definite failed task's inline “手动重试” is the explicit confirmation
    // for one new request; unknown outcomes never expose this action.
    if (aiTaskStatus.value === 'failed') aiRetryAck.value = true
    void retryAiTask()
    return
  }
  if (action === 'reveal') {
    const rail = document.querySelector('[data-d1="obs-ai"]')
    rail?.scrollIntoView?.({ block: 'center', behavior: 'smooth' })
  }
}

function touchEpoch(): void {
  epoch.value += 1
}

function onUserInput(): void {
  touchEpoch()
  if (adoptionPreview.value) invalidateAdoptionPreview()
  if (!restoreUnknown.value && (restorePreview.value || restoreRequest.value)) {
    restorePreview.value = null
    restoreRequest.value = null
    restoreNotice.value = '当前稿已变化：请重新预览恢复'
  }
  scheduleAutoSave()
}

/**
 * Only real draft-model events advance the epoch. Review controls, history
 * dialogs and term pickers live inside the same page but are not body input;
 * their native change events must never clear an adoption preview.
 */
function onDraftInput(event: Event): void {
  const target = event.target as HTMLElement | null
  if (!target || typeof target.closest !== 'function') return
  if (
    target.closest(
      'input[type="checkbox"], [data-d1="obs-ai"], [data-d1="obs-candidate"], [data-d1="obs-history"], [data-d1="obs-term-dialog"], .el-dialog, .el-select-dropdown, .el-picker-panel',
    )
  ) {
    return
  }
  onUserInput()
}

function invalidateAdoptionPreview(): void {
  adoptionPreview.value = null
  reviewChecked.value = false
  previewEpoch.value = -1
  previewCandidateId.value = ''
  candidateEditSignatureAtPreview.value = ''
}

function autoSaveBlocked(): boolean {
  return (
    !editorAlive ||
    sectionDialogOpen.value ||
    phase.value !== 'ready' ||
    locked.value ||
    conflict.value !== null ||
    indeterminate.value !== null ||
    adoptCommitted.value !== null ||
    termDialog.value.visible ||
    exportBusy.value ||
    props.frozen ||
    writeBlocked.value
  )
}

function scheduleAutoSave(): void {
  if (autoTimer.value !== null) clearTimeout(autoTimer.value)
  autoTimer.value = null
  if (!editorAlive) return
  if (!needsSave.value) {
    autoSaveDeferred.value = false
    return
  }
  if (autoSaveBlocked()) {
    // Remember the intent without setting a timer: the blocker's clear
    // watcher resumes it, so nothing is scheduled while the modal or a
    // write/receipt guard is active.
    autoSaveDeferred.value = true
    return
  }
  autoSaveDeferred.value = false
  autoTimer.value = setTimeout(() => {
    autoTimer.value = null
    if (autoSaveBlocked()) {
      if (needsSave.value) autoSaveDeferred.value = true
      return
    }
    void saveCurrent('auto')
  }, 1200)
}

function resumeDeferredAutoSave(): void {
  if (!editorAlive || !autoSaveDeferred.value) return
  if (autoSaveBlocked()) return
  if (!needsSave.value) {
    autoSaveDeferred.value = false
    return
  }
  if (autoTimer.value !== null) return
  autoSaveDeferred.value = false
  scheduleAutoSave()
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms))
}

async function settleComposition(): Promise<void> {
  while (composing.value) await sleep(30)
  await nextTick()
  await sleep(0)
}

function applyCurrent(next: ObservationCurrent, resetRetain = true): void {
  current.value = next
  recordType.value = next.payload.record_type
  form.value = observationFormFromPayload(next.payload)
  baseline.value = observationBaselineFromPayload(next.payload)
  photos.value = next.photos.map((item) => ({ ...item }))
  conflict.value = null
  indeterminate.value = null
  latestVersionHash.value = next.latest_version_hash ?? null
  if (resetRetain) {
    // Contract §5.1: retain when there is no latest node or the aggregate
    // differs from it. The Word empty-record threshold never limits saving.
    retainPending.value =
      latestVersionHash.value == null ||
      next.payload_hash !== latestVersionHash.value
  }
  termNotice.value = ''
  errorText.value = ''
  phase.value = 'ready'
  photoChunk.value = 0
  photoUrls.value = {}
  photoFailures.value = {}
  photoCache.invalidate()
  invalidateAdoptionPreview()
  historyPhotoUrls.value = {}
  historyPhotoFailures.value = {}
  historyPhotoCache.invalidate()
  historyPhotoChunk.value = 0
  void refreshPhotoChunk()
}

async function load(): Promise<void> {
  const seq = ++loadSeq
  phase.value = 'loading'
  errorText.value = ''
  try {
    const found = await apiGet<ObservationCurrent>(
      `/api/observations/${pathSegment(props.observationId)}`,
    )
    if (!editorAlive || seq !== loadSeq) return
    applyCurrent(found)
    await restorePersistentState()
  } catch (err) {
    if (!editorAlive || seq !== loadSeq) return
    errorText.value =
      err instanceof ApiError ? err.message : `读取观察记录失败：${String(err)}`
    phase.value = 'failed'
  }
}

/**
 * Reopen the persisted task/candidate state without triggering AI. A live
 * task may be polled read-only; an unknown/paused task is displayed and stays
 * visible across a page reopen.
 */
async function restorePersistentState(): Promise<void> {
  const listSeq = ++taskListSeq
  try {
    const items: ObservationAiTask[] = []
    let cursor: string | null = null
    let pages = 0
    do {
      const suffix: string = cursor
        ? `&cursor=${encodeURIComponent(cursor)}`
        : ''
      const page: {
        items: ObservationAiTask[]
        next_cursor: string | null
      } = await apiGet<{
        items: ObservationAiTask[]
        next_cursor: string | null
      }>(
        `/api/observations/${pathSegment(props.observationId)}/ai-tasks?limit=100${suffix}`,
      )
      if (listSeq !== taskListSeq || !editorAlive) return
      items.push(...page.items)
      cursor = page.next_cursor
      pages += 1
    } while (cursor && pages < 100)
    if (listSeq !== taskListSeq || !editorAlive) return
    const latest = items[items.length - 1]
    if (latest) {
      aiTaskId.value = latest.id
      aiTaskStatus.value = latest.status
      aiTaskReason.value = latest.reason ?? ''
      if (
        ['pending', 'claimed', 'dispatching'].includes(latest.status)
      ) {
        if (latest.status === 'pending') {
          // A retried task still points at its previous execution until the
          // new claim commits. Do not show that old execution's progress.
          beginAwaitingNewExecution(latest.execution?.id ?? '')
        } else {
          clearAwaitingNewExecution()
          resetAiProgress()
        }
        aiRetryState.value = null
        void pollTask(latest.id)
      } else if (['failed', 'outcome_unknown', 'paused'].includes(latest.status)) {
        setAiRetryState(latest)
      }
    }
  } catch {
    // Persistent task state is optional display; never blocks the editor.
  }
  await loadCandidates(undefined, true)
}

async function refreshPhotoChunk(): Promise<void> {
  const seq = ++photoSeq
  const chunk = photoChunk.value
  const keep = visiblePhotos.value.map((item) => item.asset_id)
  photoCache.releaseExcept(keep)
  const next: Record<string, string> = {}
  const failures: Record<string, string> = {}
  for (const assetId of keep) {
    try {
      const url = await photoCache.ensure(assetId)
      if (!editorAlive || seq !== photoSeq || chunk !== photoChunk.value) {
        if (url) photoCache.release(assetId)
        return
      }
      if (url) next[assetId] = url
      else failures[assetId] = '图片未就绪'
    } catch (err) {
      if (!editorAlive || seq !== photoSeq) return
      failures[assetId] =
        err instanceof ApiError ? err.message : `图片读取失败：${String(err)}`
    }
  }
  if (!editorAlive || seq !== photoSeq || chunk !== photoChunk.value) return
  photoUrls.value = next
  photoFailures.value = failures
  photoLoadError.value = Object.values(failures)[0] ?? ''
}

function changePhotoChunk(delta: number): void {
  const target = photoChunk.value + delta
  if (target < 0 || target >= photoChunks.value.length) return
  photoChunk.value = target
  // Old pending reads must never repopulate the new chunk's URLs.
  photoCache.invalidate()
  photoUrls.value = {}
  photoFailures.value = {}
  void refreshPhotoChunk()
}

function openPhotoManager(event?: MouseEvent): void {
  if (props.frozen || editDisabled.value || sectionDialogOpen.value) return
  photoDialogFocus.value = (event?.currentTarget as HTMLElement | null) ?? null
  photoDialogOpen.value = true
}

function closePhotoManager(): void {
  if (uploadBusy.value || photoBusy.value) return
  photoDialogOpen.value = false
}

watch(photoDialogOpen, (open) => {
  if (!editorAlive) return
  if (open) {
    void nextTick(() => {
      photoSection.value?.focus?.()
    })
    return
  }
  const target = photoDialogFocus.value
  photoDialogFocus.value = null
  if (target && typeof target.focus === 'function') {
    void nextTick(() => {
      try { target.focus() } catch { /* detached node */ }
    })
  }
})

function retryPhoto(assetId: string): void {
  delete photoFailures.value[assetId]
  photoCache.release(assetId)
  void refreshPhotoChunk()
}

async function runPhotoOperation<T>(operation: () => Promise<T>): Promise<T | null> {
  if (photoBusy.value) {
    ElMessage.info('照片操作正在进行：请等待当前结果')
    return null
  }
  photoBusy.value = true
  try {
    return await operation()
  } finally {
    photoBusy.value = false
  }
}

/**
 * Material writes are separate from the body save; protect the current UI
 * text first so the material revision is based on what the teacher sees.
 */
async function ensureBodySavedForMaterial(): Promise<boolean> {
  const outcome = await saveCurrent('manual')
  if (outcome !== 'saved' && outcome !== 'unchanged') {
    ElMessage.warning('正文未保存成功：请先处理保存结果再修改照片')
    return false
  }
  return true
}

async function uploadPhotoFiles(files: File[]): Promise<void> {
  if (!files.length || !current.value || editDisabled.value) return
  if (!(await ensureBodySavedForMaterial())) return
  uploadBusy.value = true
  try {
    for (const file of files) {
      if (!current.value) break
      const requestId = crypto.randomUUID()
      const expectedRevision = current.value.revision
      const data = new FormData()
      data.set('request_id', requestId)
      data.set('expected_revision', String(expectedRevision))
      data.set('display_name', file.name || 'photo')
      data.set('file', file)
      try {
        const result = await apiUpload<
          ObservationSaveResult & { asset_id: string }
        >(`/api/observations/${pathSegment(props.observationId)}/photos`, data)
        applyPhotoResult(result)
      } catch (err) {
        if (err instanceof ApiError && err.status === 0) {
          pendingMaterial.value = {
            kind: 'import',
            requestId,
            expectedRevision,
            assetId: '',
            label: '照片导入',
            file,
          }
          ElMessage.warning('照片导入结果未知：请先查询回执，不要重复添加')
          return
        }
        if (err instanceof ApiError && err.code === 'OBS_REVISION_CONFLICT') {
          await enterConflict()
          return
        }
        throw err
      }
    }
    ElMessage.success('照片已添加')
  } catch (err) {
    ElMessage.error(
      err instanceof ApiError ? err.message : `照片导入失败：${String(err)}`,
    )
  } finally {
    uploadBusy.value = false
  }
}

async function onFilesPicked(event: Event): Promise<void> {
  const input = event.target as HTMLInputElement
  const files = Array.from(input.files ?? [])
  input.value = ''
  await uploadPhotoFiles(files)
}

function canEditPhotoTarget(): boolean {
  return Boolean(current.value) && !editDisabled.value
}

function isEditableDropTarget(target: EventTarget | null): boolean {
  const element = target as {
    tagName?: string
    isContentEditable?: boolean
  } | null
  if (!element) return false
  return (
    element.tagName === 'INPUT'
    || element.tagName === 'TEXTAREA'
    || element.isContentEditable === true
  )
}

function dropTypes(dataTransfer: DataTransfer | null): string[] {
  return Array.from(dataTransfer?.types ?? [])
}

function dropHasFiles(dataTransfer: DataTransfer | null): boolean {
  return (
    dropTypes(dataTransfer).includes('Files')
    || (dataTransfer?.files?.length ?? 0) > 0
  )
}

function dropHasTextOrLink(dataTransfer: DataTransfer | null): boolean {
  return dropTypes(dataTransfer).some((type) =>
    type === 'text/plain' || type === 'text/uri-list' || type === 'text/html',
  )
}

function dropHasDirectory(dataTransfer: DataTransfer | null): boolean {
  for (const item of Array.from(dataTransfer?.items ?? [])) {
    const getter = (item as {
      webkitGetAsEntry?: () => { isDirectory?: boolean } | null
    }).webkitGetAsEntry
    if (typeof getter !== 'function') continue
    try {
      if (getter.call(item)?.isDirectory === true) return true
    } catch {
      // A browser that cannot expose an entry must not be treated as a folder.
    }
  }
  return false
}

function onPhotoDragEnter(event: DragEvent): void {
  if (isEditableDropTarget(event.target) && !dropHasFiles(event.dataTransfer)) {
    return
  }
  event.preventDefault()
  photoDragDepth += 1
  photoDragActive.value = true
  if (event.dataTransfer) event.dataTransfer.dropEffect = 'copy'
}

function onPhotoDragOver(event: DragEvent): void {
  if (isEditableDropTarget(event.target) && !dropHasFiles(event.dataTransfer)) {
    return
  }
  event.preventDefault()
  if (event.dataTransfer) event.dataTransfer.dropEffect = 'copy'
}

function onPhotoDragLeave(event: DragEvent): void {
  if (isEditableDropTarget(event.target) && !dropHasFiles(event.dataTransfer)) {
    return
  }
  photoDragDepth = Math.max(0, photoDragDepth - 1)
  if (photoDragDepth === 0) photoDragActive.value = false
}

async function onPhotoDrop(event: DragEvent): Promise<void> {
  const dataTransfer = event.dataTransfer
  const editableTarget = isEditableDropTarget(event.target)
  const hasFiles = dropHasFiles(dataTransfer)
  // Text/link dropped into a focused editable control keeps the browser's
  // normal insertion behavior; it is never claimed as a photo.
  if (editableTarget && !hasFiles) return
  event.preventDefault()
  photoDragDepth = 0
  photoDragActive.value = false
  if (!canEditPhotoTarget()) return
  if (!dataTransfer) {
    ElMessage.warning('未检测到可用的图片文件')
    return
  }
  if (dropHasDirectory(dataTransfer)) {
    ElMessage.warning('不支持拖入文件夹；请拖入图片文件')
    return
  }
  if (uploadBusy.value) {
    ElMessage.info('正在添加照片，请稍候')
    return
  }
  const files = Array.from(dataTransfer.files ?? [])
  if (!files.length) {
    if (dropHasTextOrLink(dataTransfer)) {
      ElMessage.warning('文本或链接不能作为照片；请拖入图片文件')
    } else {
      ElMessage.warning('未检测到可用的图片文件')
    }
    return
  }
  const supported = files.filter((file) => isSupportedObservationPhoto(file))
  if (!supported.length) {
    ElMessage.warning('仅支持 JPG、PNG、WebP、GIF、BMP 图片；文本、链接和文件夹不能作为照片')
    return
  }
  if (supported.length !== files.length) {
    ElMessage.warning('已忽略不支持的来源；仅添加图片文件')
  }
  await uploadPhotoFiles(supported)
}

function applyPhotoResult(result: {
  revision: number
  payload_hash: string
  photos: ObservationPhoto[]
  current_version?: number | null
}): void {
  if (!current.value) return
  current.value = {
    ...current.value,
    revision: result.revision,
    payload_hash: result.payload_hash,
    photos: result.photos,
    current_version:
      result.current_version === undefined
        ? current.value.current_version
        : result.current_version,
  }
  photos.value = result.photos.map((item) => ({ ...item }))
  retainPending.value =
    latestVersionHash.value == null ||
    result.payload_hash !== latestVersionHash.value
  if (photoChunk.value >= photoChunks.value.length) {
    photoChunk.value = Math.max(0, photoChunks.value.length - 1)
  }
  photoCache.invalidate()
  photoUrls.value = {}
  photoFailures.value = {}
  void refreshPhotoChunk()
}

async function saveCaption(_photo: ObservationPhoto): Promise<void> {
  if (!current.value || editDisabled.value) return
  // Captions participate in the draft aggregate; the shared save queue
  // persists them together with the current text and keeps leave ordering.
  const outcome = await saveCurrent('manual')
  if (outcome === 'conflict') {
    ElMessage.warning('服务端草稿已更新：照片说明保留在本地，请比较后处理')
  } else if (outcome === 'indeterminate') {
    ElMessage.warning('照片说明保存结果待核对：请先查询回执')
  } else if (outcome === 'failed') {
    ElMessage.error(errorText.value || '照片说明保存失败')
  }
}

async function movePhoto(index: number, delta: number): Promise<void> {
  if (!current.value || editDisabled.value) return
  const chunkStart = photoChunk.value * PHOTO_CHUNK_SIZE
  const from = chunkStart + index
  const to = from + delta
  if (to < 0 || to >= photos.value.length) return
  const ids = photos.value.map((item) => item.asset_id)
  const [moved] = ids.splice(from, 1)
  ids.splice(to, 0, moved)
  if (!(await ensureBodySavedForMaterial())) return
  const requestId = crypto.randomUUID()
  const expectedRevision = current.value.revision
  const body = {
    request_id: requestId,
    expected_revision: expectedRevision,
    asset_ids: ids,
  }
  await runPhotoOperation(async () => {
    try {
      const result = await apiPost<{
        revision: number
        payload_hash: string
        photos: ObservationPhoto[]
      }>(`/api/observations/${pathSegment(props.observationId)}/photos/order`, body)
      applyPhotoResult(result)
    } catch (err) {
      if (err instanceof ApiError && err.status === 0) {
        pendingMaterial.value = {
          kind: 'order',
          requestId,
          expectedRevision,
          assetId: '',
          label: '照片排序',
          body,
        }
        ElMessage.warning('照片排序结果未知：请先查询回执，不要重复提交')
        return
      }
      if (err instanceof ApiError && err.code === 'OBS_REVISION_CONFLICT') {
        await enterConflict()
        return
      }
      ElMessage.error(
        err instanceof ApiError ? err.message : `照片排序失败：${String(err)}`,
      )
    }
  })
}

async function removePhoto(photo: ObservationPhoto): Promise<void> {
  if (!current.value || editDisabled.value) return
  if (!(await ensureBodySavedForMaterial())) return
  const requestId = crypto.randomUUID()
  const expectedRevision = current.value.revision
  const body = {
    request_id: requestId,
    expected_revision: expectedRevision,
  }
  await runPhotoOperation(async () => {
    try {
      const result = await apiDelete<{
        revision: number
        payload_hash: string
        photos: ObservationPhoto[]
      }>(
        `/api/observations/${pathSegment(props.observationId)}/photos/${pathSegment(photo.asset_id)}`,
        body,
      )
      photoCache.release(photo.asset_id)
      applyPhotoResult(result)
    } catch (err) {
      if (err instanceof ApiError && err.status === 0) {
        pendingMaterial.value = {
          kind: 'remove',
          requestId,
          expectedRevision,
          assetId: photo.asset_id,
          label: '照片移除',
          body,
        }
        ElMessage.warning('照片移除结果未知：请先查询回执，不要重复提交')
        return
      }
      if (err instanceof ApiError && err.code === 'OBS_REVISION_CONFLICT') {
        await enterConflict()
        return
      }
      ElMessage.error(
        err instanceof ApiError ? err.message : `照片移除失败：${String(err)}`,
      )
    }
  })
}

async function reconcileMaterial(): Promise<void> {
  const pending = pendingMaterial.value
  if (!pending) return
  try {
    const receipt = await apiGet<{
      result: {
        revision: number
        payload_hash: string
        photos: ObservationPhoto[]
      }
    }>(
      `/api/observations/${pathSegment(props.observationId)}/operations/${pathSegment(pending.requestId)}`,
    )
    applyPhotoResult(receipt.result)
    pendingMaterial.value = null
    ElMessage.success('已确认照片操作结果')
  } catch (err) {
    if (err instanceof ApiError && err.status === 404) {
      ElMessage.warning('服务端尚无该请求回执：可重新提交同一请求（不会重复执行）')
      return
    }
    ElMessage.error(
      err instanceof ApiError ? err.message : `照片回执查询失败：${String(err)}`,
    )
  }
}

async function retryMaterial(): Promise<void> {
  const pending = pendingMaterial.value
  if (!pending || !current.value) return
  try {
    let result: {
      revision: number
      payload_hash: string
      photos: ObservationPhoto[]
    }
    if (pending.kind === 'import') {
      const data = new FormData()
      data.set('request_id', pending.requestId)
      data.set('expected_revision', String(pending.expectedRevision))
      data.set('display_name', pending.file?.name || 'photo')
      if (pending.file) data.set('file', pending.file)
      result = await apiUpload(
        `/api/observations/${pathSegment(props.observationId)}/photos`,
        data,
      )
    } else if (pending.kind === 'order') {
      result = await apiPost(
        `/api/observations/${pathSegment(props.observationId)}/photos/order`,
        pending.body ?? {},
      )
    } else if (pending.kind === 'remove') {
      result = await apiDelete(
        `/api/observations/${pathSegment(props.observationId)}/photos/${pathSegment(pending.assetId)}`,
        pending.body ?? {},
      )
    } else {
      result = await apiPatch(
        `/api/observations/${pathSegment(props.observationId)}/photos/${pathSegment(pending.assetId)}`,
        pending.body ?? {},
      )
    }
    applyPhotoResult(result)
    pendingMaterial.value = null
    ElMessage.success('已提交同一照片请求')
  } catch (err) {
    if (err instanceof ApiError && err.status === 0) {
      ElMessage.warning('照片请求结果仍未知：请稍后再次查询回执')
      return
    }
    ElMessage.error(
      err instanceof ApiError ? err.message : `照片请求重试失败：${String(err)}`,
    )
  }
}

// -- save --------------------------------------------------------------------

/** Clear only the narrative body; identity, children, photos and history stay. */
async function clearCurrentObservation(): Promise<void> {
  if (props.frozen || editDisabled.value || !current.value) return
  const keep = form.value
  form.value = {
    ...keep,
    environment: '',
    observation_goal: '',
    observation_process: '',
    support_strategy: '',
    analysis_evaluation: {
      health: '',
      language: '',
      social: '',
      science: '',
      arts: '',
    },
  }
  // Remove this draft's photo references; the asset files, older versions and
  // other records remain untouched.
  photos.value = []
  onUserInput()
  const outcome = await saveCurrent('manual')
  if (outcome === 'saved') {
    ElMessage.success('已清空当前观察正文并解除本稿照片引用；基本资料、原始照片文件和历史保留')
  } else if (outcome !== 'unchanged') {
    ElMessage.warning('观察正文已清空在编辑区，但保存未完成；请按页面提示处理')
  }
}
async function requestClearCurrentObservation(): Promise<void> {
  try {
    await ElMessageBox.confirm(
      '清空当前这份观察记录的叙述正文并解除本稿照片引用，保存为新版本？基本资料、幼儿名单、原始照片文件、其它记录和历史版本不会被删除。',
      '清空当前观察正文',
      { confirmButtonText: '清空并保存', cancelButtonText: '取消', type: 'warning' },
    )
  } catch {
    return
  }
  await clearCurrentObservation()
}

async function saveCurrent(reason: SaveReason = 'manual'): Promise<SaveOutcome> {
  if (writeBlocked.value) return 'failed'
  if (inFlight) {
    const activeReason = inFlightReason
    const result = await inFlight
    if (reason !== 'auto' && activeReason === 'auto') {
      // A manual/leave request must never be satisfied by an auto save's
      // result: after the auto finishes, promote the reason and retain the
      // pending node when the draft changed without a history node.
      if (result.status === 'saved' || result.status === 'unchanged') {
        if (needsSave.value) return startSave(reason)
        return result.status
      }
      return result.status
    }
    return result.status
  }
  if (!current.value) return 'failed'
  if (conflict.value) return 'conflict'
  if (indeterminate.value) return 'indeterminate'
  return startSave(reason)
}

async function startSave(reason: SaveReason): Promise<SaveOutcome> {
  const promise = runSave(reason)
  inFlight = promise
  inFlightReason = reason
  try {
    return (await promise).status
  } finally {
    inFlight = null
    inFlightReason = null
  }
}

async function runSave(reason: SaveReason): Promise<SaveResult> {
  await settleComposition()
  if (!current.value) return { status: 'failed' }
  if (!needsSave.value) return { status: 'unchanged' }
  let payload: ObservationPayload
  try {
    payload = observationPayloadFromForm(form.value, recordType.value)
  } catch (err) {
    errorText.value =
      err instanceof ObservationFormError ? err.message : String(err)
    phase.value = 'save_failed'
    return { status: 'failed', message: errorText.value }
  }
  return performSave(reason, payload, crypto.randomUUID(), null)
}

function submittedPhotoList(): { asset_id: string; caption: string | null }[] {
  return photos.value.map((item) => ({
    asset_id: item.asset_id,
    caption: item.caption ?? null,
  }))
}

async function performSave(
  reason: SaveReason,
  payload: ObservationPayload,
  requestId: string,
  decision: { decision: TermDecision; selectedTermId: string | null } | null,
  expectedRevisionOverride?: number,
  submittedPhotosOverride?: { asset_id: string; caption: string | null }[],
  epochAtSubmitOverride?: number,
  interactive = false,
): Promise<SaveResult> {
  const record = current.value
  if (!record) return { status: 'failed' }
  if (adoptCommitted.value) return { status: 'failed' }
  const expectedRevision = expectedRevisionOverride ?? record.revision
  const snapshotEpoch = epochAtSubmitOverride ?? epoch.value
  const submittedPhotos = submittedPhotosOverride ?? submittedPhotoList()
  const generation = ++saveGeneration
  // A teacher-triggered replay keeps the original wire save_reason='auto', but
  // must still hold the manual interaction lock while its request is in flight.
  const automatic = reason === 'auto' && !interactive
  if (automatic) autoSaving.value = true
  else locked.value = true
  phase.value = 'saving'
  try {
    const result = await apiPatch<ObservationSaveResult>(
      `/api/observations/${pathSegment(record.observation_id)}`,
      {
        request_id: requestId,
        expected_revision: expectedRevision,
        payload,
        photos: submittedPhotos,
        save_reason: reason,
        term_decision: decision?.decision ?? null,
        selected_term_id: decision?.selectedTermId ?? null,
      },
    )
    if (!editorAlive) return { status: 'failed' }
    applySaveResult(
      result,
      payload,
      snapshotEpoch,
      submittedPhotos,
      generation,
      reason,
    )
    return {
      status: result.changed ? 'saved' : 'unchanged',
    }
  } catch (err) {
    if (!editorAlive) return { status: 'failed' }
    if (err instanceof ApiError) {
      if (err.code === 'OBS_TERM_DECISION_REQUIRED') {
        if (reason === 'auto') {
          termNotice.value =
            '日期变更涉及学期归属：请点击保存并选择学期后再继续'
          phase.value = 'ready'
          return { status: 'failed', message: termNotice.value }
        }
        const choice = await promptTermDecision(err.details, payload, reason)
        if (!choice) {
          phase.value = 'ready'
          return { status: 'failed', message: '未选择学期归属' }
        }
        return performSave(
          reason,
          payload,
          requestId,
          choice,
          expectedRevision,
          submittedPhotos,
          snapshotEpoch,
          interactive,
        )
      }
      if (
        err.code === 'OBS_REVISION_CONFLICT' ||
        (err.status === 409 && !err.code)
      ) {
        await enterConflict()
        return { status: 'conflict' }
      }
      if (err.status === 0) {
        indeterminate.value = {
          requestId,
          expectedRevision,
          submitted: payload,
          submittedPhotos,
          reason,
          epochAtSubmit: snapshotEpoch,
          decision,
        }
        phase.value = 'save_failed'
        return { status: 'indeterminate', message: err.message }
      }
      errorText.value = err.message
      phase.value = 'save_failed'
      return { status: 'failed', message: err.message }
    }
    indeterminate.value = {
      requestId,
      expectedRevision,
      submitted: payload,
      submittedPhotos,
      reason,
      epochAtSubmit: snapshotEpoch,
      decision,
    }
    phase.value = 'save_failed'
    return { status: 'indeterminate', message: String(err) }
  } finally {
    if (automatic) autoSaving.value = false
    else locked.value = false
  }
}

function applySaveResult(
  result: ObservationSaveResult,
  submitted: ObservationPayload,
  snapshotEpoch: number,
  submittedPhotos: { asset_id: string; caption: string | null }[],
  generation: number,
  reason: SaveReason,
): void {
  const record = current.value
  if (!record) return
  if (generation !== saveGeneration) return
  const submittedMap = new Map(
    submittedPhotos.map((item) => [item.asset_id, item.caption ?? null]),
  )
  const localCaptions = new Map(
    photos.value.map((item) => [item.asset_id, item.caption ?? null]),
  )
  const mergedPhotos =
    epoch.value === snapshotEpoch
      ? result.photos
      : result.photos.map((item) => {
          const local = localCaptions.get(item.asset_id)
          const sent = submittedMap.get(item.asset_id)
          return local !== undefined && local !== sent
            ? { ...item, caption: local }
            : item
        })
  current.value = {
    ...record,
    revision: result.revision,
    payload_hash: result.payload_hash,
    photos: result.photos,
    current_version: result.current_version,
    updated_at: result.saved_at,
  }
  photos.value = mergedPhotos.map((item) => ({ ...item }))
  baseline.value = observationBaselineFromPayload(submitted)
  conflict.value = null
  indeterminate.value = null
  termNotice.value = ''
  errorText.value = ''
  phase.value = 'ready'
  if (result.history_created) {
    latestVersionHash.value = result.payload_hash
  }
  // A repeated unchanged auto must not erase an earlier pending node.
  retainPending.value =
    latestVersionHash.value == null ||
    result.payload_hash !== latestVersionHash.value
  if (epoch.value === snapshotEpoch) {
    void reconcileServerCopy(
      result.revision,
      result.payload_hash,
      snapshotEpoch,
      generation,
      reason,
    )
  } else {
    // Late input stays in the form and remains dirty against the submitted
    // baseline; the saved revision is still the next expected revision.
    scheduleAutoSave()
  }
}

async function reconcileServerCopy(
  revision: number,
  payloadHash: string,
  snapshotEpoch: number,
  generation: number,
  reason: SaveReason,
): Promise<void> {
  try {
    const server = await apiGet<ObservationCurrent>(
      `/api/observations/${pathSegment(props.observationId)}`,
    )
    if (!editorAlive || !current.value) return
    if (generation !== saveGeneration) return
    if (server.observation_id !== props.observationId) return
    if (!current.value) return
    if (current.value.revision !== revision) return
    if (current.value.payload_hash !== payloadHash) return
    if (server.revision !== revision) return
    if (server.payload_hash !== payloadHash) return
    if (epoch.value !== snapshotEpoch) return
    if (reason === 'auto') {
      // Refresh the saved authority without replacing the live form. The
      // server may trim outer whitespace; the teacher's text, caret and IME
      // state must survive an automatic save.
      current.value = {
        ...current.value,
        payload: server.payload,
        current_version: server.current_version,
        latest_version_hash: server.latest_version_hash ?? null,
        updated_at: server.updated_at,
      }
      return
    }
    applyCurrent(server, false)
  } catch {
    // The save itself already succeeded; a read-back failure keeps the
    // submitted baseline and never blocks editing.
  }
}

async function manualSave(): Promise<void> {
  const result = await saveCurrent('manual')
  switch (result) {
    case 'saved':
      ElMessage.success('已保存')
      break
    case 'unchanged':
      ElMessage.info('没有需要保存的修改')
      break
    case 'conflict':
      ElMessage.warning('服务端草稿已更新：请比较后选择载入或覆盖')
      break
    case 'indeterminate':
      ElMessage.warning('保存结果待核对：请先查询回执再离开')
      break
    default:
      ElMessage.error(errorText.value || termNotice.value || '保存失败')
  }
}

// -- conflict / indeterminate -------------------------------------------------

async function enterConflict(): Promise<void> {
  let server: ObservationCurrent | null = null
  try {
    server = await apiGet<ObservationCurrent>(
      `/api/observations/${pathSegment(props.observationId)}`,
    )
  } catch {
    server = null
  }
  conflict.value = { server }
  indeterminate.value = null
  phase.value = 'conflict'
}

async function discardLocal(): Promise<void> {
  const server =
    conflict.value?.server ??
    (await apiGet<ObservationCurrent>(
      `/api/observations/${pathSegment(props.observationId)}`,
    ).catch(() => null))
  if (server) {
    applyCurrent(server)
    ElMessage.info('已载入服务端草稿')
  }
}

async function overwriteWithLocal(): Promise<void> {
  const server = conflict.value?.server
  if (!server || !current.value || locked.value) return
  current.value = {
    ...current.value,
    revision: server.revision,
    payload_hash: server.payload_hash,
  }
  conflict.value = null
  phase.value = 'ready'
  // The form equals the previous baseline; force the retain/save path so the
  // explicit overwrite is not mistaken for "unchanged".
  retainPending.value = true
  const outcome = await saveCurrent('manual')
  if (outcome === 'saved' || outcome === 'unchanged') {
    ElMessage.success('已按本地内容覆盖保存')
  }
}

async function reconcileIndeterminate(): Promise<void> {
  const state = indeterminate.value
  if (!state) return
  try {
    const receipt = await apiGet<{
      status: string
      result: ObservationSaveResult
    }>(
      `/api/observations/${pathSegment(props.observationId)}/operations/${pathSegment(state.requestId)}`,
    )
    applySaveResult(
      receipt.result,
      state.submitted,
      state.epochAtSubmit,
      state.submittedPhotos,
      saveGeneration,
      state.reason,
    )
    ElMessage.success('已确认服务端保存了本次提交')
  } catch (err) {
    if (err instanceof ApiError && err.status === 404) {
      ElMessage.warning('服务端尚无该请求回执：可再次保存，同一请求不会重复执行')
      return
    }
    ElMessage.error(
      err instanceof ApiError ? err.message : `回执查询失败：${String(err)}`,
    )
  }
}

async function retryIndeterminate(): Promise<void> {
  const state = indeterminate.value
  if (!state) return
  indeterminate.value = null
  phase.value = 'ready'
  const outcome = await performSave(
    state.reason,
    state.submitted,
    state.requestId,
    state.decision,
    state.expectedRevision,
    state.submittedPhotos,
    state.epochAtSubmit,
    true,
  )
  if (outcome.status === 'saved' || outcome.status === 'unchanged') {
    ElMessage.success('已保存')
  }
}

// -- term decision ------------------------------------------------------------

function promptTermDecision(
  details: Record<string, unknown> | undefined,
  payload: ObservationPayload,
  reason: SaveReason,
): Promise<{ decision: TermDecision; selectedTermId: string | null } | null> {
  const rawOptions = Array.isArray(details?.options) ? details?.options : []
  const options = (rawOptions as Record<string, unknown>[])
    .filter((item) => typeof item?.term_id === 'string')
    .map((item) => ({
      id: String(item.term_id),
      name: String(item.name ?? ''),
      start_date: String(item.start_date ?? ''),
      end_date: String(item.end_date ?? ''),
    }))
  const currentTermId = current.value?.payload?.term_id ?? null
  termDialog.value = {
    visible: true,
    options,
    reason,
    choice: currentTermId ? 'keep_current' : 'unassigned',
    standalone: false,
    resolve: null,
  }
  return new Promise((resolve) => {
    termDialog.value.resolve = resolve
  })
}

function chooseTerm(): void {
  const dialog = termDialog.value
  const resolve = dialog.resolve
  if (!resolve) return
  let decision: TermDecision = 'keep_current'
  let selectedTermId: string | null = null
  if (dialog.choice === 'unassigned') {
    decision = 'unassigned'
  } else if (dialog.choice.startsWith('assign:')) {
    decision = 'assign_selected'
    selectedTermId = dialog.choice.slice('assign:'.length)
  }
  termDialog.value = { ...dialog, visible: false, resolve: null }
  resolve({ decision, selectedTermId })
}

function cancelTerm(): void {
  const dialog = termDialog.value
  const resolve = dialog.resolve
  termDialog.value = { ...dialog, visible: false, resolve: null }
  resolve?.(null)
}

/** Explicit term attribution for an existing record (including no-date). */
async function openTermDialogManual(): Promise<void> {
  if (editDisabled.value || !current.value) return
  const options = props.context.terms.map((term) => ({
    term_id: term.id,
    name: term.name,
    start_date: term.start_date,
    end_date: term.end_date,
  }))
  const choice = await promptTermDecision({ options }, formPayloadOrEmpty(), 'manual')
  if (!choice) return
  let payload: ObservationPayload
  try {
    payload = observationPayloadFromForm(form.value, recordType.value)
  } catch (err) {
    errorText.value =
      err instanceof ObservationFormError ? err.message : String(err)
    phase.value = 'save_failed'
    return
  }
  const outcome = await performSave(
    'manual',
    payload,
    crypto.randomUUID(),
    choice,
  )
  if (outcome.status === 'saved' || outcome.status === 'unchanged') {
    ElMessage.success('学期归属已保存')
  } else if (outcome.status === 'conflict') {
    ElMessage.warning('服务端草稿已更新：学期归属未保存')
  }
}

function formPayloadOrEmpty(): ObservationPayload {
  try {
    return observationPayloadFromForm(form.value, recordType.value)
  } catch {
    return {
      record_type: recordType.value,
      observation_date: null,
      start_time: null,
      end_time: null,
      school_name: null,
      class_name: null,
      observer_name: null,
      adult_count: null,
      child_count: null,
      age_years: null,
      subjects: [],
      environment: null,
      observation_goal: '',
      observation_process: '',
      support_strategy: '',
      analysis_evaluation: {
        health: '',
        language: '',
        social: '',
        science: '',
        arts: '',
      },
    }
  }
}

// -- subjects -----------------------------------------------------------------

function addSubject(): void {
  if (editDisabled.value) return
  form.value.subjects.push('')
  onUserInput()
}

function removeSubject(index: number): void {
  if (editDisabled.value) return
  form.value.subjects.splice(index, 1)
  onUserInput()
}

// -- AI tasks and candidates ---------------------------------------------------

const SOURCE_FIELD_LABELS: Record<string, string> = {
  record_type: '记录类型',
  observation_date: '观察日期',
  start_time: '起始时间',
  end_time: '结束时间',
  adult_count: '成人数目',
  child_count: '儿童数目',
  age_years: '统一年龄',
  subjects: '重点幼儿',
  environment: '观察环境',
  photos: '照片顺序或说明',
  observation_goal: '观察目标',
  observation_process: '观察记录',
  analysis_evaluation: '评价分析',
  support_strategy: '支持策略',
  rewrite_source: '重写来源正文',
  target: '重写目标',
  source: '来源资料',
}

function sourceChangeLabels(diff: Record<string, unknown> | null): string[] {
  const raw = Array.isArray(diff?.changed_fields)
    ? (diff?.changed_fields as unknown[])
    : []
  return raw.map((field) => SOURCE_FIELD_LABELS[String(field)] ?? '来源资料')
}

function adoptionStateLabel(state: string): string {
  if (state === 'eligible') return '可直接采用'
  if (state === 'source_changed') return '来源已变化，需要复核'
  if (state === 'contract_obsolete') return '合同版本已过时，只能查看'
  return state
}

function targetLabel(target: string): string {
  return TARGET_LABELS[target as ObservationTarget] ?? '观察内容'
}

function missingFieldLabel(field: string): string {
  const evaluation = field.match(
    /^analysis_evaluation\.(health|language|social|science|arts)$/,
  )
  if (evaluation) {
    return `评价分析·${EVALUATION_LABELS[evaluation[1] as EvaluationKey]}`
  }
  return (
    BASIC_FIELD_LABELS[field] ??
    TARGET_LABELS[field as ObservationTarget] ??
    '来源资料'
  )
}

function onPhotoError(assetId: string): void {
  photoFailures.value[assetId] = '图片无法显示'
  photoCache.release(assetId)
  delete photoUrls.value[assetId]
}

function candidateLabel(candidate: { task_type: string; created_at: string }): string {
  const type =
    candidate.task_type === 'game_observation_generate' ? '四栏生成' : '单栏重写'
  return `${type} · ${candidate.created_at.replace('T', ' ').slice(0, 19)}`
}

function resetCandidateEdit(detail: CandidateDetail | null = candidateDetail.value): void {
  if (!detail) {
    candidateEdit.value = {}
    candidateEditBaseline.value = ''
    return
  }
  candidateEdit.value = candidateEditFromRaw(
    detail.task_type,
    detail.raw_candidate,
    detail.available_targets,
  )
  candidateEditBaseline.value = candidateEditSignature(candidateEdit.value)
}

function candidateTextValue(target: string): string {
  const value = candidateEdit.value[target]
  return typeof value === 'string' ? value : ''
}

function candidateEvaluationValue(key: EvaluationKey): string {
  const value = candidateEdit.value.analysis_evaluation
  if (!value || typeof value !== 'object') return ''
  return String((value as Record<EvaluationKey, string>)[key] ?? '')
}

function onCandidateEditInput(): void {
  if (adoptionPreview.value) invalidateAdoptionPreview()
}

function setCandidateTextValue(target: string, value: string): void {
  candidateEdit.value = { ...candidateEdit.value, [target]: value }
  onCandidateEditInput()
}

function setCandidateEvaluationValue(
  key: EvaluationKey,
  value: string,
): void {
  const currentValue = candidateEdit.value.analysis_evaluation
  const evaluation = Object.fromEntries(
    EVALUATION_KEYS.map((name) => [
      name,
      currentValue && typeof currentValue === 'object'
        ? String((currentValue as Record<string, string>)[name] ?? '')
        : '',
    ]),
  ) as Record<EvaluationKey, string>
  evaluation[key] = value
  candidateEdit.value = {
    ...candidateEdit.value,
    analysis_evaluation: evaluation,
  }
  onCandidateEditInput()
}

function buildEditedCandidate(): Record<string, unknown> | null {
  const detail = candidateDetail.value
  if (!detail) return null
  return editedCandidateFromEdit(
    detail.task_type,
    detail.raw_candidate,
    candidateEdit.value,
  )
}

function cancelCandidateEdit(): void {
  if (
    adoptionFlowBusy.value ||
    adoptBusy.value ||
    adoptUnknown.value ||
    adoptCommitted.value
  ) {
    ElMessage.warning(
      adoptCommitted.value
        ? '采用已保存，但正文读取待完成：请先重试读取'
        : adoptUnknown.value
          ? '采用结果待核对：请先查询回执后再取消'
          : '采用操作仍在进行：请等待结果后再取消',
    )
    return
  }
  invalidateAdoptionPreview()
  resetCandidateEdit()
  candidateOpen.value = false
  candidateId.value = ''
  candidateDetailLoading.value = false
  candidateDetailError.value = ''
  regeneratedCandidateId.value = ''
  ElMessage.info('已取消本次候选编辑；正文未写入')
}

async function createAiTask(
  taskType: 'game_observation_generate' | 'game_observation_rewrite',
  target?: ObservationTarget,
  options?: { baseCandidateId?: string; revisionInstruction?: string },
): Promise<void> {
  if (
    aiIntent.value ||
    aiBusy.value ||
    aiUnknown.value ||
    aiRetryUnknown.value ||
    editDisabled.value ||
    !current.value
  ) {
    return
  }
  regenerateBaseCandidateId.value = options?.baseCandidateId ?? ''
  regeneratedCandidateId.value = ''
  // Claim the submit intent before the protective save await: two rapid
  // triggers share one save promise but must never mint two AI requests.
  aiIntent.value = true
  aiRetryState.value = null
  aiRetryAck.value = false
  aiRetryNotice.value = ''
  autoAdoptNotice.value = ''
  aiInlineDismissed.value = false
  let taskToPoll: string | null = null
  try {
    const outcome = await saveCurrent('manual')
    if (outcome !== 'saved' && outcome !== 'unchanged') {
      ElMessage.warning('正文未保存成功：请先处理保存结果再生成')
      return
    }
    if (!editorAlive || props.frozen) return
    if (!current.value || needsSave.value) {
      ElMessage.warning('正文仍有未保存输入：请先保存后再生成')
      return
    }
    const requestId = crypto.randomUUID()
    const autoOriginBase = {
      observationId: props.observationId,
      epoch: epoch.value,
      revision: current.value.revision,
      hash: current.value.payload_hash,
    }
    const body: Record<string, unknown> = {
      request_id: requestId,
      task_type: taskType,
      expected_revision: current.value.revision,
      expected_hash: current.value.payload_hash,
      target: target ?? null,
    }
    if (options?.baseCandidateId) {
      body.base_candidate_id = options.baseCandidateId
    }
    const instruction = options?.revisionInstruction?.trim() ?? ''
    if (instruction) body.revision_instruction = instruction
    aiBusy.value = true
    aiSubmitBusy.value = true
    resetAiProgress()
    aiAutoAdoptResult.value = ''
    aiTaskStatus.value = 'pending'
    aiTaskPhase.value = ''
    aiTaskReason.value = ''
    try {
      const task = await apiPost<{ id: string }>(
      `/api/observations/${pathSegment(props.observationId)}/ai-tasks`,
      body,
    )
    aiSubmitBusy.value = false
    taskListSeq += 1
    clearAwaitingNewExecution()
    aiTaskId.value = task.id
    aiAutoAdoptOrigin.value = {
      ...autoOriginBase,
      taskId: task.id,
      taskType,
    }
    taskToPoll = task.id
  } catch (err) {
    aiSubmitBusy.value = false
    aiBusy.value = false
    if (err instanceof ApiError && err.status === 0) {
      // The task may have been created. Keep the request for receipt readback;
      // never auto-submit a second AI request.
      aiUnknown.value = { requestId }
      ElMessage.warning('AI 提交结果未知：请先查询回执，不要重复提交')
      return
    }
    if (err instanceof ApiError && Array.isArray(err.details?.missing_fields)) {
      ElMessage.warning(
        `AI 生成前还需补充：${(err.details?.missing_fields as string[])
          .map(missingFieldLabel)
          .join('、')}`,
      )
      return
    }
      ElMessage.error(
        err instanceof ApiError ? err.message : `AI 任务提交失败：${String(err)}`,
      )
    }
  } finally {
    aiIntent.value = false
  }
  // The preparation barrier ends at the committed/unknown POST result. The
  // read-only poll keeps aiBusy but must not keep the host page-write barrier.
  if (taskToPoll && editorAlive) {
    await pollTask(taskToPoll)
  }
}

async function regenerateCandidate(): Promise<void> {
  const detail = candidateDetail.value
  if (!detail || !current.value) return
  if (
    aiBusy.value ||
    aiIntent.value ||
    adoptBusy.value ||
    adoptionFlowBusy.value ||
    adoptCommitted.value ||
    aiUnknown.value
  ) {
    ElMessage.warning('当前有 AI 操作进行或待核对：请先处理后再重新生成')
    return
  }
  if (detail.adoption_state !== 'eligible') {
    ElMessage.warning('来源已变化：原候选不能作为重新生成基准；请用当前资料生成')
    return
  }
  if (
    typeof detail.source?.source_revision === 'number' &&
    detail.source.source_revision !== current.value.revision
  ) {
    ElMessage.warning('当前正文已变化：请先保存并按最新内容重新生成')
    return
  }
  let target: ObservationTarget | undefined
  if (detail.task_type === 'game_observation_rewrite') {
    const value = detail.raw_candidate.target
    if (!OBSERVATION_TARGETS.includes(value as ObservationTarget)) {
      ElMessage.warning('原候选重写目标不可用')
      return
    }
    target = value as ObservationTarget
  }
  invalidateAdoptionPreview()
  const taskBefore = aiTaskId.value
  await createAiTask(
    detail.task_type as 'game_observation_generate' | 'game_observation_rewrite',
    target,
    {
      baseCandidateId: detail.id,
      revisionInstruction: regenerateInstruction.value,
    },
  )
  if (aiTaskId.value === taskBefore && !aiUnknown.value) {
    regenerateBaseCandidateId.value = ''
  }
}

async function openRegeneratedCandidate(): Promise<void> {
  const target = regeneratedCandidateId.value
  if (!target) return
  regeneratedCandidateId.value = ''
  await openCandidate(target)
}

async function reconcileAiCreate(): Promise<void> {
  const unknown = aiUnknown.value
  if (!unknown) return
  try {
    const receipt = await apiGet<{
      result: { id?: string; status?: string; candidate_id?: string | null }
    }>(
      `/api/observations/${pathSegment(props.observationId)}/ai-operations/${pathSegment(unknown.requestId)}`,
    )
    const taskId = receipt.result?.id
    if (!taskId) {
      ElMessage.warning('回执存在但缺少任务标识：请人工核对')
      return
    }
    aiUnknown.value = null
    taskListSeq += 1
    aiTaskId.value = taskId
    aiTaskStatus.value = receipt.result?.status ?? 'pending'
    ElMessage.success('已确认 AI 任务提交')
    await pollTask(taskId)
  } catch (err) {
    if (err instanceof ApiError && err.status === 404) {
      ElMessage.warning('服务端尚无该 AI 请求回执：请稍后重试查询')
      return
    }
    ElMessage.error(
      err instanceof ApiError ? err.message : `AI 回执查询失败：${String(err)}`,
    )
  }
}

function resetAiProgress(): void {
  aiTaskExecutionId.value = ''
  aiTaskAttemptNo.value = null
  aiTaskSeq.value = 0
  aiTaskPhase.value = ''
  aiTaskElapsedMs.value = 0
  aiTaskReasoning.value = ''
  aiTaskProgressAvailable.value = false
  aiTaskProgressTruncated.value = false
}

function beginAwaitingNewExecution(previousExecutionId: string): void {
  aiAwaitingNewExecution.value = true
  aiPreviousExecutionId.value = previousExecutionId
  resetAiProgress()
}

function clearAwaitingNewExecution(): void {
  aiAwaitingNewExecution.value = false
  aiPreviousExecutionId.value = ''
}

function setAiRetryState(task: ObservationAiTask): void {
  const executionId = task.execution?.id ?? ''
  if (!executionId) {
    aiRetryState.value = null
    aiRetryNotice.value = '无法确认本次执行，请用当前资料重新生成'
    return
  }
  aiRetryState.value = {
    taskId: task.id,
    executionId,
    taskType: task.task_type,
    status: task.status,
    reason: task.reason ?? '',
    requiresAck:
      Boolean(task.retry_requires_ack) || task.status === 'outcome_unknown',
    candidateId: task.candidate_id ?? null,
  }
  aiRetryAck.value = false
  aiRetryNotice.value =
    task.reason === 'source_changed'
      ? '输入资料已变化：请用当前资料重新生成'
      : ''
}

/**
 * 2026-12-01: the exact teacher-initiated observation task adopts its own
 * candidate once on success, without the preview dialog. Every identity and
 * live-draft guard is rechecked before and after the candidate read; a record
 * switch, mid-generation edit or source review requirement leaves the
 * candidate available instead of overwriting newer input.
 */
async function autoAdoptSucceededTask(task: ObservationAiTask): Promise<'applied' | 'skipped' | 'none'> {
  const origin = aiAutoAdoptOrigin.value
  if (
    !origin
    || origin.taskId !== task.id
    || origin.observationId !== props.observationId
    || task.status !== 'succeeded'
    || !task.candidate_id
  ) return 'none'
  const candidateIdAtStart = task.candidate_id
  if (aiAutoAdoptHandled.has(candidateIdAtStart)) return 'skipped'
  const stillCurrent = (): boolean =>
    editorAlive
    && !!current.value
    && props.observationId === origin.observationId
    && epoch.value === origin.epoch
    && current.value.revision === origin.revision
    && current.value.payload_hash === origin.hash
    && !needsSave.value
    && !adoptBusy.value
    && !adoptionFlowBusy.value
    && !adoptUnknown.value
    && !adoptCommitted.value
    && phase.value === 'ready'
    && !candidateEditDirty.value
    && !restoreLocked.value
    && !props.frozen
  if (!stillCurrent()) {
    aiAutoAdoptOrigin.value = null
    ElMessage.warning(
      '生成已完成，但期间有新输入、记录或页面状态变化：未自动覆盖当前正文；候选已保留在右侧候选列表',
    )
    return 'skipped'
  }
  aiAutoAdoptHandled.add(candidateIdAtStart)
  aiAutoAdoptBusy.value = true
  try {
    const detail = await apiGet<CandidateDetail>(
      `/api/observations/${pathSegment(origin.observationId)}/ai-candidates/${pathSegment(candidateIdAtStart)}`,
    )
    if (!stillCurrent() || !current.value) return 'skipped'
    if (
      detail.id !== candidateIdAtStart
      || detail.task_type !== origin.taskType
      || detail.adoption_state !== 'eligible'
      || (detail.source?.source_revision != null
        && detail.source.source_revision !== origin.revision)
    ) {
      aiAutoAdoptOrigin.value = null
      ElMessage.warning('生成结果与本次任务或当前正文不一致：未自动填入；候选已保留在右侧候选列表')
      return 'skipped'
    }
    const targets = availableTargets(detail.task_type, detail.raw_candidate)
    if (targets.length === 0) {
      aiAutoAdoptOrigin.value = null
      ElMessage.warning('本次没有可采用的观察内容：当前正文保持不变')
      return 'skipped'
    }
    const edit = candidateEditFromRaw(
      detail.task_type,
      detail.raw_candidate,
      detail.available_targets,
    )
    const edited = editedCandidateFromEdit(
      detail.task_type,
      detail.raw_candidate,
      edit,
    )
    if (!edited) {
      aiAutoAdoptOrigin.value = null
      ElMessage.warning('生成结果结构不完整：未自动填入；候选已保留在右侧候选列表')
      return 'skipped'
    }
    const expectedRevision = current.value.revision
    const expectedHash = current.value.payload_hash
    const preview = await apiPost<AdoptionPreview>(
      `/api/observations/${pathSegment(origin.observationId)}/ai-candidates/${pathSegment(candidateIdAtStart)}/preview-adoption`,
      {
        request_id: crypto.randomUUID(),
        expected_revision: expectedRevision,
        expected_hash: expectedHash,
        selected_targets: targets,
        edited_candidate: edited,
      },
    )
    if (
      !stillCurrent()
      || !current.value
      || current.value.revision !== expectedRevision
      || current.value.payload_hash !== expectedHash
    ) return 'skipped'
    if (preview.requires_review_decision) {
      aiAutoAdoptOrigin.value = null
      ElMessage.warning('来源有变化，需要教师核对后才能采用；生成结果已保留为候选')
      return 'skipped'
    }
    const adoptTargets = preview.selected_targets.filter(
      (target): target is ObservationTarget => targets.includes(target as ObservationTarget),
    )
    if (adoptTargets.length !== targets.length) {
      aiAutoAdoptOrigin.value = null
      ElMessage.warning('采用预览的目标与本次生成不一致：未自动填入；候选已保留在右侧候选列表')
      return 'skipped'
    }
    const result = await apiPost<{
      candidate_id?: string
      changed: boolean
      revision: number
      payload_hash: string
      current_version: number | null
      result_version: number
      selected_targets: string[]
    }>(
      `/api/observations/${pathSegment(origin.observationId)}/ai-candidates/${pathSegment(candidateIdAtStart)}/adopt`,
      {
        request_id: crypto.randomUUID(),
        expected_revision: expectedRevision,
        expected_hash: expectedHash,
        selected_targets: adoptTargets,
        preview_token: preview.adoption_token,
        review_decision: null,
      },
    )
    if (!adoptResultMatches(result, candidateIdAtStart, adoptTargets)) {
      ElMessage.warning('采用回执与当前生成不一致：请核对保留的候选，不会重复写入')
      return 'skipped'
    }
    aiAutoAdoptOrigin.value = null
    const warningText = detail.review_warning?.message
      || (detail.review_warning?.code === 'AI_SUPPLEMENT'
        ? '候选包含 AI 补写的幼儿原话，请逐字核对'
        : '')
    autoAdoptNotice.value = warningText
      ? `AI 拟写，待教师核对：${warningText}`
      : 'AI 生成内容已自动填入当前草稿；请核对后继续修改。'
    await applyAdoptResult(result, epoch.value, candidateIdAtStart)
    return 'applied'
  } catch (err) {
    if (!editorAlive) return 'skipped'
    ElMessage.warning(
      err instanceof ApiError
        ? `自动采用未完成：${err.message}；候选已保留在右侧候选列表`
        : '自动采用未完成；候选已保留在右侧候选列表',
    )
    return 'skipped'
  } finally {
    aiAutoAdoptBusy.value = false
  }
}

async function pollTask(taskId: string): Promise<void> {
  while (editorAlive) {
    await sleep(700)
    try {
      const task = await apiGet<ObservationAiTask>(
        `/api/observations/${pathSegment(props.observationId)}/ai-tasks/${pathSegment(taskId)}`,
      )
      if (taskId !== aiTaskId.value) return
      aiTaskStatus.value = task.status
      aiTaskReason.value = task.reason ?? ''
      const executionId = task.execution?.id ?? ''
      const attemptNo = task.execution?.attempt_no ?? null
      if (aiAwaitingNewExecution.value) {
        if (!executionId || executionId === aiPreviousExecutionId.value) {
          // A pending retry keeps the old execution id as history. It must
          // never become this pending activity's progress binding.
          resetAiProgress()
        } else {
          clearAwaitingNewExecution()
        }
      }
      if (
        !aiAwaitingNewExecution.value &&
        executionId &&
        (aiTaskExecutionId.value !== executionId ||
          aiTaskAttemptNo.value !== attemptNo)
      ) {
        aiTaskExecutionId.value = executionId
        aiTaskAttemptNo.value = attemptNo
        aiTaskSeq.value = 0
        aiTaskPhase.value = ''
        aiTaskElapsedMs.value = 0
        aiTaskReasoning.value = ''
        aiTaskProgressAvailable.value = false
        aiTaskProgressTruncated.value = false
      }
      // Pending has no current activity even when the backend still exposes
      // the previous execution id. A live attempt or the final terminal status
      // may project progress, and it must match the bound execution exactly.
      const canReadProgress =
        aiTaskExecutionId.value !== '' &&
        [
          'claimed',
          'dispatching',
          'retry_wait',
          'succeeded',
          'failed',
          'outcome_unknown',
          'paused',
          'cancelled',
        ].includes(task.status)
      if (canReadProgress) {
        try {
          const progress = await apiGet<{
            available?: boolean
            task_id?: string
            phase: string
            reasoning?: string
            truncated?: boolean
            elapsed_ms?: number
            execution_id?: string | null
            attempt_no?: number | null
            seq?: number
          }>(
            `/api/observations/${pathSegment(props.observationId)}/ai-tasks/${pathSegment(taskId)}/progress`,
          )
          if (taskId !== aiTaskId.value) return
          const staleProgress =
            (progress.task_id != null && progress.task_id !== taskId) ||
            progress.execution_id !== aiTaskExecutionId.value ||
            (progress.attempt_no != null &&
              aiTaskAttemptNo.value != null &&
              progress.attempt_no !== aiTaskAttemptNo.value) ||
            (progress.seq ?? 0) < aiTaskSeq.value
          if (!staleProgress) {
            aiTaskSeq.value = progress.seq ?? 0
            aiTaskPhase.value = progress.phase
            aiTaskElapsedMs.value = progress.elapsed_ms ?? 0
            const available =
              progress.available === true ||
              (progress.available === undefined && typeof progress.reasoning === 'string')
            if (available) {
              aiTaskReasoning.value = progress.reasoning ?? ''
              aiTaskProgressAvailable.value = true
              aiTaskProgressTruncated.value = progress.truncated === true
            }
          }
        } catch {
          // Display progress is optional; the persistent task status governs.
        }
      }
      if (taskId !== aiTaskId.value) return
      if (task.status === 'succeeded') {
        aiBusy.value = false
        clearAwaitingNewExecution()
        aiRetryState.value = null
        aiRetryAck.value = false
        aiRetryNotice.value = ''
        const regenerateFrom = regenerateBaseCandidateId.value
        if (regenerateFrom) {
          regenerateBaseCandidateId.value = ''
          regenerateInstruction.value = ''
          const newCandidateId = task.candidate_id ?? ''
          await loadCandidates(undefined, true, false)
          if (newCandidateId && newCandidateId !== regenerateFrom) {
            regeneratedCandidateId.value = newCandidateId
            ElMessage.success(
              '新候选已生成：可明确打开查看；原候选与当前编辑保持不变',
            )
          } else {
            ElMessage.warning(
              '重新生成已完成，但未产生新的候选；原候选与当前编辑保持不变',
            )
          }
          return
        }
        const autoAdoption = await autoAdoptSucceededTask(task)
        aiAutoAdoptResult.value = autoAdoption
        await loadCandidates(
          task.candidate_id,
          true,
          autoAdoption === 'none',
        )
        return
      }
      if (['failed', 'outcome_unknown', 'paused'].includes(task.status)) {
        aiBusy.value = false
        clearAwaitingNewExecution()
        setAiRetryState(task)
        if (regenerateBaseCandidateId.value) {
          regenerateBaseCandidateId.value = ''
          ElMessage.warning(
            task.status === 'failed'
              ? '重新生成失败：原候选与当前编辑已保留；未自动重发'
              : task.status === 'outcome_unknown'
                ? '重新生成结果未知：原候选与当前编辑已保留；未自动重发'
                : '重新生成已暂停：原候选与当前编辑已保留；请查看原因后再决定',
          )
          return
        }
        ElMessage.warning(
          task.status === 'failed'
            ? 'AI 任务失败：原内容已保留，可主动重试'
            : task.status === 'outcome_unknown'
              ? 'AI 结果不明：请确认可能已处理后再重试'
              : 'AI 任务已暂停：请查看原因后再决定是否重试',
        )
        return
      }
      if (task.status === 'cancelled') {
        aiBusy.value = false
        clearAwaitingNewExecution()
        aiRetryState.value = null
        if (regenerateBaseCandidateId.value) {
          regenerateBaseCandidateId.value = ''
          ElMessage.warning('重新生成已取消：原候选与当前编辑已保留')
          return
        }
        ElMessage.warning('AI 任务已取消：可重新生成')
        return
      }
    } catch (err) {
      if (taskId !== aiTaskId.value) return
      aiBusy.value = false
      ElMessage.error(
        err instanceof ApiError ? err.message : `AI 任务状态读取失败：${String(err)}`,
      )
      return
    }
  }
}

async function retryAiTask(): Promise<void> {
  const state = aiRetryState.value
  if (!state || aiRetryBusy.value || aiRetryIntent.value) return
  if (aiRetryUnknown.value) {
    ElMessage.warning('上一次重试回执未知：请先再次提交同一请求核对回执')
    return
  }
  if (aiRetryBlockedBySource.value) {
    ElMessage.warning('输入资料已变化：请用当前资料重新生成')
    return
  }
  if (state.requiresAck && !aiRetryAck.value) {
    ElMessage.warning('请先确认结果可能已处理／重复计费，再重试')
    return
  }
  aiRetryIntent.value = true
  try {
    const outcome = await saveCurrent('manual')
    if (outcome !== 'saved' && outcome !== 'unchanged') {
      ElMessage.warning('正文未保存成功：请先处理保存结果再重试')
      return
    }
    if (!editorAlive || props.frozen) return
    if (!current.value || needsSave.value) {
      ElMessage.warning('正文仍有未保存输入：请先保存后再重试')
      return
    }
    const requestId = crypto.randomUUID()
    const autoOriginBase = current.value
      ? {
          observationId: props.observationId,
          epoch: epoch.value,
          revision: current.value.revision,
          hash: current.value.payload_hash,
        }
      : null
    const body = {
      request_id: requestId,
      expected_execution_id: state.executionId,
      ack_duplicate_cost: state.requiresAck,
    }
    aiRetryBusy.value = true
    try {
      const task = await apiPost<ObservationAiTask>(
        `/api/observations/${pathSegment(props.observationId)}/ai-tasks/${pathSegment(state.taskId)}/retry`,
        body,
      )
      if (!editorAlive || props.frozen) return
      aiRetryUnknown.value = null
      aiRetryState.value = null
      aiRetryAck.value = false
      aiRetryNotice.value = ''
      aiAutoAdoptResult.value = ''
      aiTaskId.value = task.id
      aiTaskStatus.value = 'pending'
      aiTaskReason.value = ''
      if (autoOriginBase) {
        aiAutoAdoptOrigin.value = {
          ...autoOriginBase,
          taskId: task.id,
          taskType: state.taskType,
        }
      }
      beginAwaitingNewExecution(state.executionId)
      taskListSeq += 1
      aiBusy.value = true
      void pollTask(task.id)
    } catch (err) {
      if (err instanceof ApiError && err.status === 0) {
        aiRetryUnknown.value = {
          requestId,
          taskId: state.taskId,
          executionId: state.executionId,
          ack: state.requiresAck,
        }
        ElMessage.warning('重试提交结果未知：请先核对回执，不要重复提交')
        return
      }
      if (err instanceof ApiError && err.code === 'AI_RETRY_ACK_REQUIRED') {
        state.requiresAck = true
        aiRetryAck.value = false
        ElMessage.warning('该重试可能重复处理／计费：请确认后再重试')
        return
      }
      if (err instanceof ApiError && err.code === 'AI_SOURCE_CHANGED') {
        state.reason = 'source_changed'
        aiRetryNotice.value = '输入资料已变化：请用当前资料重新生成'
        ElMessage.warning(aiRetryNotice.value)
        return
      }
      if (err instanceof ApiError && err.code === 'AI_TASK_STATE_CONFLICT') {
        aiRetryNotice.value = '任务状态已变化：请重新读取任务状态'
        ElMessage.warning(aiRetryNotice.value)
        return
      }
      ElMessage.error(
        err instanceof ApiError ? err.message : `AI 重试提交失败：${String(err)}`,
      )
    } finally {
      aiRetryBusy.value = false
    }
  } finally {
    aiRetryIntent.value = false
  }
}

async function resubmitAiRetry(): Promise<void> {
  const pending = aiRetryUnknown.value
  if (!pending || aiRetryBusy.value) return
  const retryType = aiRetryState.value?.taskType
  const autoOriginBase = current.value && retryType
    ? {
        observationId: props.observationId,
        epoch: epoch.value,
        revision: current.value.revision,
        hash: current.value.payload_hash,
      }
    : null
  aiRetryBusy.value = true
  try {
    const task = await apiPost<ObservationAiTask>(
      `/api/observations/${pathSegment(props.observationId)}/ai-tasks/${pathSegment(pending.taskId)}/retry`,
      {
        request_id: pending.requestId,
        expected_execution_id: pending.executionId,
        ack_duplicate_cost: pending.ack,
      },
    )
    if (!editorAlive || props.frozen) return
    aiRetryUnknown.value = null
    aiRetryState.value = null
    aiRetryAck.value = false
    aiRetryNotice.value = ''
    aiAutoAdoptResult.value = ''
    aiTaskId.value = task.id
    aiTaskStatus.value = 'pending'
    aiTaskReason.value = ''
    if (autoOriginBase && retryType) {
      aiAutoAdoptOrigin.value = {
        ...autoOriginBase,
        taskId: task.id,
        taskType: retryType,
      }
    }
    beginAwaitingNewExecution(pending.executionId)
    taskListSeq += 1
    aiBusy.value = true
    void pollTask(task.id)
  } catch (err) {
    if (err instanceof ApiError && err.status === 0) {
      ElMessage.warning('回执仍未知：请稍后再次提交同一请求，不会创建新的收费执行')
      return
    }
    ElMessage.error(
      err instanceof ApiError ? err.message : `AI 重试回执读取失败：${String(err)}`,
    )
  } finally {
    aiRetryBusy.value = false
  }
}

async function loadCandidates(
  preferredId?: string | null,
  reset = true,
  openAfter = true,
): Promise<void> {
  const seq = ++candidateListSeq
  try {
    const cursor = reset ? null : candidateCursor.value
    const suffix = cursor ? `&cursor=${encodeURIComponent(cursor)}` : ''
    const payload = await apiGet<{
      items: { id: string; task_type: string; created_at: string }[]
      next_cursor: string | null
    }>(
      `/api/observations/${pathSegment(props.observationId)}/ai-candidates?limit=50${suffix}`,
    )
    if (seq !== candidateListSeq || !editorAlive) return
    candidates.value = reset
      ? payload.items
      : [...candidates.value, ...payload.items]
    candidateCursor.value = payload.next_cursor
    if (!openAfter) return
    const target =
      preferredId ?? (reset ? payload.items[0]?.id ?? '' : '')
    if (target) await openCandidate(target)
  } catch (err) {
    if (seq !== candidateListSeq) return
    ElMessage.error(
      err instanceof ApiError ? err.message : `候选读取失败：${String(err)}`,
    )
  }
}

async function loadMoreCandidates(): Promise<void> {
  if (!candidateCursor.value) return
  await loadCandidates(undefined, false)
}

async function loadCandidateDetail(id: string): Promise<void> {
  if (!editorAlive || !candidateOpen.value || candidateId.value !== id) return
  const seq = ++candidateSeq
  const observationId = props.observationId
  candidateDetailLoading.value = true
  candidateDetailError.value = ''
  try {
    const detail = await apiGet<CandidateDetail>(
      `/api/observations/${pathSegment(observationId)}/ai-candidates/${pathSegment(id)}`,
    )
    if (
      !editorAlive ||
      seq !== candidateSeq ||
      !candidateOpen.value ||
      candidateId.value !== id ||
      props.observationId !== observationId
    ) return
    candidateDetail.value = detail
    candidateTargets.value = availableTargets(detail.task_type, detail.raw_candidate)
    resetCandidateEdit(detail)
    void nextTick(() => {
      candidateAudit.value?.scrollIntoView?.({ block: 'start' })
    })
  } catch (err) {
    if (
      !editorAlive ||
      seq !== candidateSeq ||
      !candidateOpen.value ||
      candidateId.value !== id ||
      props.observationId !== observationId
    ) return
    candidateDetail.value = null
    candidateDetailError.value = err instanceof ApiError
      ? err.message
      : `候选读取失败：${String(err)}`
    ElMessage.error(candidateDetailError.value)
  } finally {
    if (seq === candidateSeq && candidateId.value === id) {
      candidateDetailLoading.value = false
    }
  }
}

async function openCandidate(id: string): Promise<void> {
  if (!id) return
  if (adoptCommitted.value) {
    ElMessage.warning('采用已保存，但正文读取待完成：请先重试读取')
    return
  }
  candidateId.value = id
  candidateOpen.value = true
  candidateDetail.value = null
  candidateDetailError.value = ''
  invalidateAdoptionPreview()
  await loadCandidateDetail(id)
}

function retryCandidateDetail(): void {
  if (candidateDetailLoading.value) return
  if (adoptionFlowBusy.value || adoptBusy.value || adoptUnknown.value || adoptCommitted.value) return
  const id = candidateId.value
  if (!id || !candidateOpen.value) return
  void loadCandidateDetail(id)
}

function toggleTarget(target: ObservationTarget): void {
  if (candidateDetail.value?.task_type !== 'game_observation_generate') return
  // A changed target set must never be adopted under an older preview.
  invalidateAdoptionPreview()
  const index = candidateTargets.value.indexOf(target)
  if (index >= 0) candidateTargets.value.splice(index, 1)
  else candidateTargets.value.push(target)
}

function sameTargets(
  left: readonly ObservationTarget[],
  right: readonly ObservationTarget[],
): boolean {
  return (
    left.length === right.length &&
    left.every((target) => right.includes(target))
  )
}

function exactUniqueTargets(
  left: readonly string[],
  right: readonly ObservationTarget[],
): boolean {
  if (left.length !== right.length) return false
  if (new Set(left).size !== left.length) return false
  if (new Set(right).size !== right.length) return false
  return left.every((target, index) => target === right[index])
}

function adoptResultMatches(
  result: {
    candidate_id?: string
    revision?: number
    payload_hash?: string
    selected_targets?: string[]
  },
  candidateId: string,
  targets: readonly ObservationTarget[],
): boolean {
  if (result.candidate_id !== candidateId) return false
  if (
    !Array.isArray(result.selected_targets) ||
    !exactUniqueTargets(result.selected_targets, targets)
  ) {
    return false
  }
  if (
    !Number.isInteger(result.revision) ||
    (result.revision ?? 0) < 1 ||
    typeof result.payload_hash !== 'string' ||
    result.payload_hash.length !== 64
  ) {
    return false
  }
  return true
}

/**
 * #16: freeze every teacher choice before the protective save await. A slow
 * save must never let a later candidate/selection/edit become the target of
 * the click that was already committed.
 */
function captureAdoptionIntent(): AdoptionIntent | null {
  if (
    !current.value ||
    !candidateDetail.value ||
    adoptBusy.value ||
    adoptionFlowBusy.value
  ) {
    return null
  }
  if (adoptCommitted.value) {
    ElMessage.warning('采用已保存，但正文读取待完成：请先重试读取')
    return null
  }
  if (!candidateTargets.value.length) {
    ElMessage.warning('请选择至少一个采用目标')
    return null
  }
  const edited = buildEditedCandidate()
  if (!edited) {
    ElMessage.warning('编辑内容尚未就绪')
    return null
  }
  return {
    candidateId: candidateDetail.value.id,
    targets: [...candidateTargets.value],
    edited,
    editSignature: candidateEditSignature(candidateEdit.value),
    epoch: epoch.value,
  }
}

function adoptionIntentIsCurrent(intent: AdoptionIntent): boolean {
  return Boolean(
    editorAlive &&
      current.value &&
      candidateDetail.value?.id === intent.candidateId &&
      candidateId.value === intent.candidateId &&
      sameTargets(candidateTargets.value, intent.targets) &&
      candidateEditSignature(candidateEdit.value) === intent.editSignature &&
      epoch.value === intent.epoch,
  )
}

async function runAdoptionPreview(intent: AdoptionIntent): Promise<void> {
  invalidateAdoptionPreview()
  try {
    const outcome = await saveCurrent('manual')
    if (outcome !== 'saved' && outcome !== 'unchanged') {
      ElMessage.warning('正文未保存成功：请先处理保存结果再采用')
      return
    }
    if (!adoptionIntentIsCurrent(intent)) {
      ElMessage.warning('候选、目标、编辑或正文已变化：本次未采用，请重新点击')
      return
    }
    if (!current.value || needsSave.value) {
      ElMessage.warning('正文仍有未保存输入：请先保存后再采用')
      return
    }
    const expectedRevision = current.value.revision
    const expectedHash = current.value.payload_hash
    adoptBusy.value = true
    const preview = await apiPost<AdoptionPreview>(
      `/api/observations/${pathSegment(props.observationId)}/ai-candidates/${pathSegment(intent.candidateId)}/preview-adoption`,
      {
        request_id: crypto.randomUUID(),
        expected_revision: expectedRevision,
        expected_hash: expectedHash,
        selected_targets: intent.targets,
        edited_candidate: intent.edited,
      },
    )
    if (
      !adoptionIntentIsCurrent(intent) ||
      current.value?.revision !== expectedRevision ||
      current.value?.payload_hash !== expectedHash
    ) {
      return
    }
    adoptionPreview.value = preview
    previewEpoch.value = intent.epoch
    previewCandidateId.value = intent.candidateId
    candidateEditSignatureAtPreview.value = intent.editSignature
    reviewChecked.value = false
  } catch (err) {
    if (err instanceof ApiError && err.code === 'AI_SOURCE_CHANGED') {
      ElMessage.warning('来源已变化：请核对差异后确认，或重新生成')
      return
    }
    if (err instanceof ApiError && err.code === 'AI_CONTRACT_OBSOLETE') {
      ElMessage.warning('该候选的指导契约已过期：只能查看，不能采用')
      return
    }
    if (err instanceof ApiError && err.code === 'VERSION_CONFLICT') {
      ElMessage.warning('正文版本已变化：请先处理保存结果再采用')
      return
    }
    ElMessage.error(
      err instanceof ApiError ? err.message : `采用预览失败：${String(err)}`,
    )
  } finally {
    adoptBusy.value = false
  }
}

async function previewAdoption(): Promise<void> {
  const intent = captureAdoptionIntent()
  if (!intent) return
  adoptionFlowBusy.value = true
  try {
    await runAdoptionPreview(intent)
  } finally {
    adoptionFlowBusy.value = false
  }
}

function adoptionRequestIsCurrent(): boolean {
  const preview = adoptionPreview.value
  const detail = candidateDetail.value
  return Boolean(
    preview &&
      detail &&
      preview.candidate_id === detail.id &&
      previewCandidateId.value === detail.id &&
      previewEpoch.value === epoch.value &&
      !needsSave.value &&
      candidateEditSignatureAtPreview.value ===
        candidateEditSignature(candidateEdit.value) &&
      preview.selected_targets.length === candidateTargets.value.length &&
      preview.selected_targets.every((target) =>
        candidateTargets.value.includes(target as ObservationTarget),
      ),
  )
}

async function adoptOrReview(): Promise<void> {
  if (!candidateDetail.value || adoptBusy.value || adoptionFlowBusy.value) return
  if (adoptionPreview.value?.requires_review_decision) {
    ElMessage.warning('来源已变化：请核对差异并勾选确认后再采用')
    return
  }
  const intent = captureAdoptionIntent()
  if (!intent) return
  adoptionFlowBusy.value = true
  try {
    await runAdoptionPreview(intent)
    if (!editorAlive) return
    const preview = adoptionPreview.value
    if (!preview) return
    if (preview.requires_review_decision) {
      ElMessage.warning('来源已变化：请核对差异并勾选确认后再采用')
      return
    }
    if (!adoptionRequestIsCurrent()) {
      invalidateAdoptionPreview()
      ElMessage.warning('正文、编辑或目标已变化：请重新采用')
      return
    }
    await adoptCandidate()
  } finally {
    adoptionFlowBusy.value = false
  }
}

async function adoptCandidate(): Promise<void> {
  const preview = adoptionPreview.value
  const detail = candidateDetail.value
  if (!preview || !detail || !current.value || adoptBusy.value) return
  if (!adoptionRequestIsCurrent()) {
    invalidateAdoptionPreview()
    ElMessage.warning('采用预览已失效：请重新保存并预览')
    return
  }
  if (preview.requires_review_decision && !reviewChecked.value) {
    ElMessage.warning('来源已变化：请先核对差异并勾选确认')
    return
  }
  await settleComposition()
  if (!adoptionRequestIsCurrent()) {
    invalidateAdoptionPreview()
    ElMessage.warning('采用预览已失效：请重新保存并预览')
    return
  }
  const snapshotEpoch = epoch.value
  const requestId = crypto.randomUUID()
  const request = {
    request_id: requestId,
    expected_revision: current.value.revision,
    expected_hash: current.value.payload_hash,
    selected_targets: [...preview.selected_targets],
    preview_token: preview.adoption_token,
    review_decision: preview.requires_review_decision
      ? ('adopt_reviewed' as const)
      : null,
  }
  adoptBusy.value = true
  try {
    const result = await apiPost<{
      candidate_id?: string
      changed: boolean
      revision: number
      payload_hash: string
      current_version: number | null
      result_version: number
      selected_targets: string[]
    }>(
      `/api/observations/${pathSegment(props.observationId)}/ai-candidates/${pathSegment(detail.id)}/adopt`,
      request,
    )
    if (
      !adoptResultMatches(
        result,
        detail.id,
        preview.selected_targets as ObservationTarget[],
      )
    ) {
      adoptUnknown.value = {
        requestId,
        candidateId: detail.id,
        targets: [...preview.selected_targets] as ObservationTarget[],
        previewToken: preview.adoption_token,
        reviewDecision: request.review_decision,
        epoch: snapshotEpoch,
        revision: request.expected_revision,
        hash: request.expected_hash,
      }
      ElMessage.warning('采用回执与当前请求不一致：请先查询回执，不要重复提交')
      return
    }
    await applyAdoptResult(result, snapshotEpoch, detail.id)
  } catch (err) {
    if (isIndeterminate(err)) {
      adoptUnknown.value = {
        requestId,
        candidateId: detail.id,
        targets: [...preview.selected_targets] as ObservationTarget[],
        previewToken: preview.adoption_token,
        reviewDecision: request.review_decision,
        epoch: snapshotEpoch,
        revision: request.expected_revision,
        hash: request.expected_hash,
      }
      ElMessage.warning('采用结果未知：请先查询回执，不要重复提交')
      return
    }
    if (
      err instanceof ApiError &&
      (err.code === 'AI_SOURCE_CHANGED' ||
        err.code === 'OBS_AI_SOURCE_CHANGED')
    ) {
      ElMessage.warning('来源已变化：请重新预览并核对差异')
    } else {
      ElMessage.error(
        err instanceof ApiError ? err.message : `采用失败：${String(err)}`,
      )
    }
  } finally {
    adoptBusy.value = false
  }
}

async function applyAdoptResult(
  result: {
    changed: boolean
    revision: number
    payload_hash: string
    current_version: number | null
    result_version: number
    selected_targets: string[]
  },
  snapshotEpoch: number,
  candidateId: string,
): Promise<void> {
  // The adopt POST already committed. Keep the candidate, preview ticket,
  // draft and late input until the exact new body has been read back.
  adoptUnknown.value = null
  adoptCommitted.value = {
    result,
    snapshotEpoch,
    candidateId,
    targets: [...result.selected_targets],
  }
  await readAdoptCommitted()
}

async function readAdoptCommitted(): Promise<void> {
  const committed = adoptCommitted.value
  if (!committed) return
  try {
    const server = await apiGet<ObservationCurrent>(
      `/api/observations/${pathSegment(props.observationId)}`,
    )
    if (!editorAlive || !current.value) return
    if (
      server.revision !== committed.result.revision ||
      server.payload_hash !== committed.result.payload_hash
    ) {
      // The read succeeded but the exact committed body is no longer the
      // current one. Keep the server copy for the explicit conflict path.
      adoptCommitted.value = null
      candidateOpen.value = false
      candidateId.value = ''
      invalidateAdoptionPreview()
      resetCandidateEdit()
      conflict.value = { server }
      phase.value = 'conflict'
      ElMessage.warning('采用已保存，但服务端正文已更新：请比较后处理')
      return
    }
    if (epoch.value === committed.snapshotEpoch) {
      applyCurrent(server)
      adoptCommitted.value = null
      candidateOpen.value = false
      candidateId.value = ''
      invalidateAdoptionPreview()
      resetCandidateEdit()
      ElMessage.success(
        `已采用 ${committed.result.selected_targets.length} 个目标并保存为 v${committed.result.revision}`,
      )
    } else {
      // Late input is retained in the form; the read body is shown only in
      // the existing conflict comparison.
      adoptCommitted.value = null
      candidateOpen.value = false
      candidateId.value = ''
      invalidateAdoptionPreview()
      resetCandidateEdit()
      conflict.value = { server }
      phase.value = 'conflict'
      ElMessage.warning('采用已保存，但当前编辑区已有更新：请比较后处理')
    }
  } catch {
    ElMessage.warning(
      '采用已保存，但正文读取失败：请重试读取；不会重复写入或重复采用',
    )
  }
}

async function retryAdoptRead(): Promise<void> {
  if (!adoptCommitted.value || adoptReadBusy.value) return
  adoptReadBusy.value = true
  try {
    await readAdoptCommitted()
  } finally {
    adoptReadBusy.value = false
  }
}

async function reconcileAdopt(): Promise<void> {
  const unknown = adoptUnknown.value
  if (!unknown) return
  try {
    const receipt = await apiGet<{
      result: {
        candidate_id?: string
        changed: boolean
        revision: number
        payload_hash: string
        current_version: number | null
        result_version: number
        selected_targets: string[]
      }
    }>(
      `/api/observations/${pathSegment(props.observationId)}/operations/${pathSegment(unknown.requestId)}`,
    )
    if (!adoptResultMatches(receipt.result, unknown.candidateId, unknown.targets)) {
      ElMessage.warning('采用回执与当前请求不一致：已保留待核对状态')
      return
    }
    adoptUnknown.value = null
    await applyAdoptResult(receipt.result, unknown.epoch, unknown.candidateId)
  } catch (err) {
    if (err instanceof ApiError && err.status === 404) {
      ElMessage.warning('服务端尚无该采用回执：可重新提交同一请求（不会重复执行）')
      return
    }
    ElMessage.error(
      err instanceof ApiError ? err.message : `采用回执查询失败：${String(err)}`,
    )
  }
}

async function retryAdopt(): Promise<void> {
  const unknown = adoptUnknown.value
  if (!unknown || !current.value) return
  try {
    const result = await apiPost<{
      candidate_id?: string
      changed: boolean
      revision: number
      payload_hash: string
      current_version: number | null
      result_version: number
      selected_targets: string[]
    }>(
      `/api/observations/${pathSegment(props.observationId)}/ai-candidates/${pathSegment(unknown.candidateId)}/adopt`,
      {
        request_id: unknown.requestId,
        expected_revision: unknown.revision,
        expected_hash: unknown.hash,
        selected_targets: unknown.targets,
        preview_token: unknown.previewToken,
        review_decision: unknown.reviewDecision,
      },
    )
    if (!adoptResultMatches(result, unknown.candidateId, unknown.targets)) {
      ElMessage.warning('采用回执与当前请求不一致：已保留待核对状态')
      return
    }
    adoptUnknown.value = null
    await applyAdoptResult(result, unknown.epoch, unknown.candidateId)
  } catch (err) {
    if (isIndeterminate(err)) {
      ElMessage.warning('采用结果仍未知：请稍后再次查询回执')
      return
    }
    ElMessage.error(
      err instanceof ApiError ? err.message : `采用重试失败：${String(err)}`,
    )
  }
}

// -- history and restore -------------------------------------------------------

function closeHistory(done: () => void): void {
  if (restoreLocked.value) {
    ElMessage.warning('恢复正在处理或待核对：请先完成当前恢复回执')
    return
  }
  done()
}

/**
 * Read the existing record-scoped progress endpoint once per explicitly loaded
 * task list. Only the newest bounded rows are queried; this is not a history
 * poll and never starts an AI request.
 */
async function loadAiTaskRowProgress(
  rows: ObservationAiTask[],
  seq: number,
): Promise<void> {
  const selected = rows.slice(0, AI_TASK_PROGRESS_ROW_LIMIT)
  const next: Record<string, AiTaskRowProgress> = {}
  for (const task of selected) {
    if (seq !== aiTaskListSeq || !editorAlive) return
    if (task.status === 'pending') {
      next[task.id] = { progress: null, error: '' }
      continue
    }
    const sourceExecution = task.execution?.id ?? ''
    const sourceAttempt = task.execution?.attempt_no ?? null
    try {
      const data = await apiGet<Partial<AiTaskProgress> & { task_id?: string }>(
        `/api/observations/${pathSegment(props.observationId)}/ai-tasks/${pathSegment(task.id)}/progress`,
      )
      if (seq !== aiTaskListSeq || !editorAlive) return
      const current = aiTaskRows.value.find((item) => item.id === task.id)
      if (!current) continue
      const currentExecution = current.execution?.id ?? ''
      const currentAttempt = current.execution?.attempt_no ?? null
      const progressExecution = data.execution_id ?? ''
      const progressAttempt = data.attempt_no ?? null
      // The list row may have changed while this read was in flight; an old
      // execution/attempt response must never be shown as the current text.
      const stale =
        (sourceExecution && currentExecution && sourceExecution !== currentExecution) ||
        (sourceAttempt != null && currentAttempt != null && sourceAttempt !== currentAttempt) ||
        (data.task_id != null && data.task_id !== task.id) ||
        (currentExecution && progressExecution && progressExecution !== currentExecution) ||
        (currentAttempt != null && progressAttempt != null && progressAttempt !== currentAttempt)
      if (stale) {
        next[task.id] = { progress: null, error: 'progress_stale' }
        continue
      }
      const available =
        data.available === true ||
        (data.available === undefined && typeof data.reasoning === 'string')
      next[task.id] = {
        progress: {
          available,
          task_id: data.task_id ?? task.id,
          execution_id: data.execution_id ?? (currentExecution || null),
          attempt_id: data.attempt_id ?? null,
          attempt_no: data.attempt_no ?? currentAttempt,
          seq: data.seq ?? 0,
          phase: data.phase ?? 'unavailable',
          elapsed_ms: data.elapsed_ms ?? 0,
          last_data_age_ms: data.last_data_age_ms ?? null,
          reasoning: available ? (data.reasoning ?? '') : '',
          content_chars: data.content_chars ?? 0,
          truncated: available && data.truncated === true,
        },
        error: '',
      }
    } catch {
      if (seq !== aiTaskListSeq || !editorAlive) return
      next[task.id] = { progress: null, error: 'progress_error' }
    }
  }
  if (seq !== aiTaskListSeq || !editorAlive) return
  aiTaskRowProgress.value = next
}

function taskRowProgress(taskId: string): AiTaskRowProgress | null {
  return aiTaskRowProgress.value[taskId] ?? null
}

function taskRowProgressPhase(task: ObservationAiTask): string {
  const progress = taskRowProgress(task.id)?.progress
  if (!progress) return ''
  return progress.phase ? progressPhaseLabel(progress.phase) : taskStatusLabel(task.status)
}

function taskRowProgressReasoning(taskId: string): string {
  return taskRowProgress(taskId)?.progress?.reasoning ?? ''
}

function taskRowProgressEmptyText(task: ObservationAiTask): string {
  const row = taskRowProgress(task.id)
  if (!row) return '正在读取供应商思考过程…'
  if (row.error === 'progress_stale') {
    return '读取到旧任务执行的思考过程，已忽略。'
  }
  if (row.error) return '读取供应商思考过程失败，暂无可显示内容。'
  const progress = row.progress
  if (!progress) {
    return task.status === 'pending'
      ? '任务排队中，尚未开始本次尝试。'
      : '正在读取供应商思考过程…'
  }
  if (progress.available) return '供应商本次未返回思考过程。'
  if (['pending', 'claimed', 'dispatching', 'retry_wait'].includes(task.status)) {
    return '供应商尚未返回思考过程。'
  }
  return '暂无可用思考过程：供应商未返回，或应用重启后内存缓存已过期。'
}

function taskRowProgressIsBoundedOut(taskId: string): boolean {
  const index = aiTaskRows.value.findIndex((item) => item.id === taskId)
  return index >= AI_TASK_PROGRESS_ROW_LIMIT
}

async function loadAiTaskList(): Promise<void> {
  const seq = ++aiTaskListSeq
  aiTaskListLoading.value = true
  aiTaskListError.value = ''
  aiTaskRowProgress.value = {}
  try {
    const rows: ObservationAiTask[] = []
    let cursor: string | null = null
    let pages = 0
    do {
      const suffix: string = cursor
        ? `&cursor=${encodeURIComponent(cursor)}`
        : ''
      const page: {
        items: ObservationAiTask[]
        next_cursor: string | null
      } = await apiGet<{
        items: ObservationAiTask[]
        next_cursor: string | null
      }>(
        // Contract 2026-11-22: the shared observation task projection,
        // filtered to this record (items carry task_type/status/created_at).
        `/api/local/ai/observation-tasks?observation_id=${pathSegment(props.observationId)}&limit=100${suffix}`,
      )
      if (seq !== aiTaskListSeq || !editorAlive) return
      rows.push(...page.items)
      cursor = page.next_cursor
      pages += 1
    } while (cursor && pages < 100)
    if (seq !== aiTaskListSeq || !editorAlive) return
    aiTaskRows.value = rows
    await loadAiTaskRowProgress(rows, seq)
  } catch (err) {
    if (seq !== aiTaskListSeq || !editorAlive) return
    aiTaskListError.value =
      err instanceof ApiError ? err.message : `AI 任务读取失败：${String(err)}`
  } finally {
    if (seq === aiTaskListSeq) aiTaskListLoading.value = false
  }
}

async function openHistory(): Promise<void> {
  if (editDisabled.value) return
  if (restoreUnknown.value) {
    ElMessage.warning('历史恢复结果待核对：请先查询回执')
    return
  }
  const outcome = await saveCurrent('manual')
  if (outcome !== 'saved' && outcome !== 'unchanged') {
    ElMessage.warning('正文未保存成功：请先处理保存结果再打开任务')
    return
  }
  if (needsSave.value) {
    ElMessage.warning('正文仍有未保存输入：请先保存后再打开任务')
    return
  }
  try {
    historyItems.value = await apiGet<ObservationHistoryItem[]>(
      `/api/observations/${pathSegment(props.observationId)}/history`,
    )
    historyDetail.value = null
    restorePreview.value = null
    restoreUseCurrentTermName.value = false
    restoreNotice.value = ''
    void loadAiTaskList()
    historyOpen.value = true
  } catch (err) {
    ElMessage.error(
      err instanceof ApiError ? err.message : `历史读取失败：${String(err)}`,
    )
  }
}

async function selectHistory(version: number): Promise<void> {
  if (restoreLocked.value) {
    ElMessage.warning('恢复正在处理或待核对：请先完成当前恢复回执')
    return
  }
  const seq = ++historySeq
  try {
    const detail = await apiGet<ObservationHistoryDetail>(
      `/api/observations/${pathSegment(props.observationId)}/history/${version}`,
    )
    if (seq !== historySeq || !editorAlive) return
    historyDetail.value = detail
    restorePreview.value = null
    restoreRequest.value = null
    restoreUseCurrentTermName.value = false
    restoreNotice.value = ''
    historyPhotoChunk.value = 0
    historyPhotoUrls.value = {}
    historyPhotoFailures.value = {}
    historyPhotoCache.invalidate()
    void refreshHistoryPhotos()
  } catch (err) {
    if (seq !== historySeq) return
    ElMessage.error(
      err instanceof ApiError ? err.message : `历史版本读取失败：${String(err)}`,
    )
  }
}

async function previewRestore(): Promise<void> {
  if (restoreUnknown.value) {
    ElMessage.warning('历史恢复结果待核对：请先查询回执')
    return
  }
  if (!historyDetail.value || !current.value || restoreBusy.value) return
  if (
    !restoreUseCurrentTermName.value
    && restoreTermDecision.value === 'assign_selected'
    && !restoreTermId.value
  ) {
    ElMessage.warning('请选择要归属的学期')
    return
  }
  restoreNotice.value = ''
  // The protective save is the normal editor save; the restore write flag is
  // claimed only after it succeeds (otherwise the save itself would be
  // blocked as a concurrent in-flight write).
  const outcome = await saveCurrent('pre_restore')
  if (outcome !== 'saved' && outcome !== 'unchanged') {
    ElMessage.warning('当前稿未保存成功：不能预览恢复')
    return
  }
  if (!current.value) return
  if (needsSave.value) {
    ElMessage.warning('当前稿仍有未保存输入：不能预览恢复')
    return
  }
  const useCurrentTermName = restoreUseCurrentTermName.value
  const termDecision = useCurrentTermName
    ? 'keep_history'
    : restoreTermDecision.value
  const selectedTermId =
    termDecision === 'assign_selected' ? restoreTermId.value : null
  const sourceVersion = historyDetail.value.version
  restoreBusy.value = true
  try {
    historyRequestId = crypto.randomUUID()
    restoreEpoch.value = epoch.value
    restoreUnknown.value = false
    const preview = await apiPost<RestorePreview>(
      `/api/observations/${pathSegment(props.observationId)}/history/preview-restore`,
      {
        request_id: historyRequestId,
        source_version: sourceVersion,
        base_draft_revision: current.value.revision,
        base_draft_hash: current.value.payload_hash,
        term_decision: termDecision,
        selected_term_id: selectedTermId,
        ...(useCurrentTermName ? { use_current_term_name: true } : {}),
      },
    )
    if (
      useCurrentTermName
      && (!preview.source_term_name || !preview.target_term_name)
    ) {
      restoreNotice.value =
        '另存预览缺少原学期名或目标学期名：已停止，请重新预览'
      return
    }
    if (
      restoreUseCurrentTermName.value !== useCurrentTermName ||
      (useCurrentTermName
        ? 'keep_history'
        : restoreTermDecision.value) !== termDecision ||
      (termDecision === 'assign_selected' ? restoreTermId.value : '') !==
        (selectedTermId ?? '') ||
      historyDetail.value?.version !== sourceVersion
    ) {
      restoreNotice.value = '学期或历史选择已变化：请重新预览恢复'
      return
    }
    restorePreview.value = preview
    restoreRequest.value = {
      requestId: historyRequestId,
      sourceVersion,
      baseRevision: preview.base_draft_revision,
      baseHash: preview.base_draft_hash,
      termDecision,
      selectedTermId,
      useCurrentTermName,
      token: preview.restore_token,
    }
  } catch (err) {
    if (err instanceof ApiError) {
      restoreNotice.value = err.message
    } else {
      restoreNotice.value = `恢复预览失败：${String(err)}`
    }
  } finally {
    restoreBusy.value = false
  }
}

async function confirmRestore(): Promise<void> {
  if (restoreUnknown.value) return
  const preview = restorePreview.value
  const request = restoreRequest.value
  if (!preview || !request || !current.value || restoreBusy.value) return
  if (epoch.value !== restoreEpoch.value || needsSave.value) {
    restorePreview.value = null
    restoreRequest.value = null
    restoreNotice.value = '当前稿已变化：请重新预览恢复'
    return
  }
  restoreBusy.value = true
  const snapshotEpoch = restoreEpoch.value
  historySettling.value = true
  try {
    const result = await apiPost<{
      changed: boolean
      revision: number
      payload_hash: string
      current_version: number | null
      result_version: number
      source_version: number
    }>(
      `/api/observations/${pathSegment(props.observationId)}/history/restore`,
      {
        request_id: request.requestId,
        restore_token: request.token,
        expected_base_revision: request.baseRevision,
        expected_base_hash: request.baseHash,
        term_decision: request.termDecision,
        selected_term_id: request.selectedTermId,
        ...(request.useCurrentTermName ? { use_current_term_name: true } : {}),
      },
    )
    const server = await apiGet<ObservationCurrent>(
      `/api/observations/${pathSegment(props.observationId)}`,
    )
    if (!editorAlive || !current.value) return
    if (server.revision !== result.revision) {
      await enterConflict()
      return
    }
    if (epoch.value === snapshotEpoch) {
      applyCurrent(server)
      historyOpen.value = false
      ElMessage.success(`已从 v${result.source_version} 恢复为 v${result.revision}`)
    } else {
      conflict.value = { server }
      phase.value = 'conflict'
      historyOpen.value = false
      ElMessage.warning('恢复已保存，但当前编辑区已有更新：请比较后处理')
    }
  } catch (err) {
    if (err instanceof ApiError) {
      if (err.status === 0) {
        restoreUnknown.value = true
        restoreNotice.value = '恢复结果未知：请查询恢复回执，不要重复提交'
      } else {
        restoreNotice.value = err.message
      }
    } else {
      restoreNotice.value = `恢复失败：${String(err)}`
    }
  } finally {
    restoreBusy.value = false
    historySettling.value = false
  }
}

async function reconcileRestore(): Promise<void> {
  const request = restoreRequest.value
  if (!request) return
  try {
    const receipt = await apiGet<{
      result: {
        changed: boolean
        revision: number
        payload_hash: string
        current_version: number | null
        result_version: number
        source_version: number
      }
    }>(
      `/api/observations/${pathSegment(props.observationId)}/history/restore-operations/${pathSegment(request.requestId)}`,
    )
    const server = await apiGet<ObservationCurrent>(
      `/api/observations/${pathSegment(props.observationId)}`,
    )
    if (server.revision !== receipt.result.revision) {
      await enterConflict()
      return
    }
    if (epoch.value === restoreEpoch.value) {
      applyCurrent(server)
      restoreUnknown.value = false
      historyOpen.value = false
      ElMessage.success('已确认恢复结果')
    } else {
      conflict.value = { server }
      phase.value = 'conflict'
      restoreUnknown.value = false
      historyOpen.value = false
      ElMessage.warning('恢复已保存，但当前编辑区已有更新：请比较后处理')
    }
  } catch (err) {
    if (err instanceof ApiError && err.status === 404) {
      restoreNotice.value = '服务端尚无恢复回执：可重新提交同一恢复请求'
      return
    }
    restoreNotice.value =
      err instanceof ApiError ? err.message : `恢复回执查询失败：${String(err)}`
  }
}

async function retryRestore(): Promise<void> {
  const request = restoreRequest.value
  if (!request || !current.value) return
  restoreBusy.value = true
  historySettling.value = true
  try {
    const result = await apiPost<{
      changed: boolean
      revision: number
      payload_hash: string
      current_version: number | null
      result_version: number
      source_version: number
    }>(
      `/api/observations/${pathSegment(props.observationId)}/history/restore`,
      {
        request_id: request.requestId,
        restore_token: request.token,
        expected_base_revision: request.baseRevision,
        expected_base_hash: request.baseHash,
        term_decision: request.termDecision,
        selected_term_id: request.selectedTermId,
        ...(request.useCurrentTermName ? { use_current_term_name: true } : {}),
      },
    )
    restoreUnknown.value = false
    const server = await apiGet<ObservationCurrent>(
      `/api/observations/${pathSegment(props.observationId)}`,
    )
    if (server.revision !== result.revision) {
      await enterConflict()
      return
    }
    if (epoch.value === restoreEpoch.value) {
      applyCurrent(server)
      historyOpen.value = false
      ElMessage.success('已确认恢复结果')
    } else {
      conflict.value = { server }
      phase.value = 'conflict'
      historyOpen.value = false
    }
  } catch (err) {
    if (err instanceof ApiError && err.status === 0) {
      restoreNotice.value = '恢复结果仍未知：请稍后再次查询回执'
      return
    }
    restoreNotice.value =
      err instanceof ApiError ? err.message : `恢复重试失败：${String(err)}`
  } finally {
    restoreBusy.value = false
    historySettling.value = false
  }
}

async function refreshHistoryPhotos(): Promise<void> {
  const detail = historyDetail.value
  if (!detail) return
  const seq = ++historySeq
  const photos = detail.photos.slice(
    historyPhotoChunk.value * 8,
    historyPhotoChunk.value * 8 + 8,
  )
  const keep = photos.map((item) => item.asset_id)
  historyPhotoCache.releaseExcept(keep)
  const urls: Record<string, string> = {}
  const failures: Record<string, string> = {}
  for (const assetId of keep) {
    try {
      const url = await historyPhotoCache.ensure(assetId)
      if (seq !== historySeq || historyDetail.value !== detail) {
        if (url) historyPhotoCache.release(assetId)
        return
      }
      if (url) urls[assetId] = url
      else failures[assetId] = '图片未就绪'
    } catch (err) {
      failures[assetId] =
        err instanceof ApiError ? err.message : `历史图片读取失败：${String(err)}`
    }
  }
  if (seq !== historySeq || historyDetail.value !== detail) return
  historyPhotoUrls.value = urls
  historyPhotoFailures.value = failures
}

function changeHistoryPhotoChunk(delta: number): void {
  const detail = historyDetail.value
  if (!detail) return
  const target = historyPhotoChunk.value + delta
  const count = Math.ceil(detail.photos.length / 8)
  if (target < 0 || target >= count) return
  historyPhotoChunk.value = target
  historyPhotoCache.invalidate()
  historyPhotoUrls.value = {}
  historyPhotoFailures.value = {}
  void refreshHistoryPhotos()
}

function retryHistoryPhoto(assetId: string): void {
  delete historyPhotoFailures.value[assetId]
  historyPhotoCache.release(assetId)
  void refreshHistoryPhotos()
}


// -- navigation ----------------------------------------------------------------

function currentListItem(): ObservationListItem | null {
  const record = current.value
  if (!record) return null
  const payload = record.payload
  const term = props.context.terms.find((item) => item.id === payload.term_id)
  return {
    observation_id: record.observation_id,
    record_type: payload.record_type,
    observation_date: payload.observation_date,
    start_time: payload.start_time,
    end_time: payload.end_time,
    term_id: payload.term_id ?? null,
    term_name: term?.name ?? null,
    school_name: payload.school_name,
    class_name: payload.class_name,
    observer_name: payload.observer_name,
    subjects: (payload.subjects ?? []).map((item) => item.name),
    environment: payload.environment,
    adult_count: payload.adult_count,
    child_count: payload.child_count,
    age_years: payload.age_years,
    current_draft_revision: record.revision,
    current_version: record.current_version,
    created_at: record.created_at,
    updated_at: record.updated_at,
  }
}

async function exportCurrent(): Promise<void> {
  if (props.frozen || exportBusy.value || writeBlocked.value || locked.value) return
  exportBusy.value = true
  try {
    await settleComposition()
    const outcome = await saveCurrent('pre_export')
    await settleComposition()
    if (outcome !== 'saved' && outcome !== 'unchanged') {
      if (outcome === 'conflict') {
        ElMessage.warning('当前稿保存冲突：请在当前页处理后再导出')
      } else if (outcome === 'indeterminate') {
        ElMessage.warning('导出前保存结果未知：请在当前页查询回执后再导出')
      } else {
        ElMessage.error('导出前保存当前稿失败：请处理后再导出')
      }
      return
    }
    if (needsSave.value) {
      // Input that arrived during/after the save remains the teacher's; never
      // export a stale snapshot or silently discard it.
      ElMessage.warning('保存期间检测到新输入：请再次点击导出')
      return
    }
    const item = currentListItem()
    if (item) emit('request-export', item)
  } finally {
    exportBusy.value = false
  }
}

function backToList(): void {
  emit('leave', 'observations', () => 'left')
}

// -- lifecycle -----------------------------------------------------------------

const bridge: EditorBridge = {
  isDirty: () => needsSave.value,
  identity: () => identity.value,
  settle: () => settleComposition(),
  saveCurrent: () => {
    if (sectionDialogOpen.value) {
      ElMessage.warning('栏目编辑弹窗尚未填回：请先确定或取消后再保存')
      return Promise.resolve('failed')
    }
    return saveCurrent('leave')
  },
  blockingDraft: () => {
    if (indeterminate.value) {
      return {
        kind: 'material',
        message: '保存结果待核对：请先查询回执并处理后再离开',
      }
    }
    if (pendingMaterial.value) {
      return {
        kind: 'material',
        message: '照片操作结果待核对：请先查询回执并处理后再离开',
      }
    }
    if (adoptUnknown.value) {
      return {
        kind: 'candidate',
        message: '候选采用结果待核对：请先查询回执并处理后再离开',
      }
    }
    if (adoptCommitted.value) {
      return {
        kind: 'candidate',
        message: '采用已保存，但正文读取待完成：请先重试读取后再离开',
      }
    }
    if (adoptionFlowBusy.value) {
      return {
        kind: 'candidate',
        message: '候选采用正在准备：请等待结果后再离开',
      }
    }
    if (candidateEditDirty.value) {
      return {
        kind: 'candidate',
        message: '候选有未采用的编辑：请采用并保存，或取消本次候选编辑后再离开',
      }
    }
    if (restoreUnknown.value) {
      return {
        kind: 'history',
        message: '历史恢复结果待核对：请先查询回执并处理后再离开',
      }
    }
    if (aiUnknown.value) {
      return {
        kind: 'material',
        message: 'AI 提交结果待核对：请先查询回执并处理后再离开',
      }
    }
    if (aiSubmitBusy.value) {
      return {
        kind: 'material',
        message: 'AI 任务正在提交：请等待提交结果后再离开',
      }
    }
    if (uploadBusy.value || photoBusy.value) {
      return {
        kind: 'material',
        message: '照片操作正在提交：请等待结果后再离开',
      }
    }
    if (adoptBusy.value) {
      return {
        kind: 'candidate',
        message: '候选采用正在提交：请等待结果后再离开',
      }
    }
    if (restoreBusy.value || historySettling.value) {
      return {
        kind: 'history',
        message: '历史恢复正在提交：请等待结果后再离开',
      }
    }
    if (sectionDialogOpen.value && modalComposing.value) {
      return {
        kind: 'material',
        message: '栏目编辑弹窗正在输入（输入法组合中）：请完成输入后再离开',
      }
    }
    if (sectionModalDirty.value) {
      return {
        kind: 'material',
        message: '栏目编辑弹窗尚有未填回的内容：请先填回草稿或取消后再离开',
      }
    }
    return null
  },
}

onMounted(() => {
  ;(window as unknown as { __d1ObservationEditor?: object }).__d1ObservationEditor = {
    phase: () => phase.value,
    dirty: () => dirty.value,
    composing: () => composing.value,
    settle: () => settleComposition(),
    revision: () => current.value?.revision ?? null,
    hash: () => current.value?.payload_hash ?? null,
    observationId: () => current.value?.observation_id ?? null,
    recordType: () => recordType.value,
    payload: () => (current.value ? { ...current.value.payload } : null),
    form: () => JSON.parse(JSON.stringify(form.value)),
    baseline: () => (baseline.value ? { ...baseline.value } : null),
    subjectText: () => subjectText.value,
    termLabel: () => termLabel.value,
    basicMissing: () => [...basicMissing.value],
    contradictions: () => [...contradictions.value],
    aiMinimumMissing: () => [...aiMinimumMissing.value],
    aiMinimumReady: () => aiMinimumReady.value,
    setField: (key: keyof ObservationForm, value: string) => {
      ;(form.value as unknown as Record<string, unknown>)[key] = value
      onUserInput()
    },
    setEvaluation: (key: EvaluationKey, value: string) => {
      form.value.analysis_evaluation[key] = value
      onUserInput()
    },
    addSubject: () => addSubject(),
    setSubject: (index: number, value: string) => {
      form.value.subjects[index] = value
      onUserInput()
    },
    removeSubject: (index: number) => removeSubject(index),
    save: () => manualSave(),
    saveNow: (reason: SaveReason) => saveCurrent(reason),
    exportCurrent: () => exportCurrent(),
    exportBusy: () => exportBusy.value,
    autoSavePending: () => autoTimer.value !== null,
    cancelAutoSave: () => {
      if (autoTimer.value !== null) clearTimeout(autoTimer.value)
      autoTimer.value = null
    },
    conflictActive: () => phase.value === 'conflict',
    indeterminateActive: () => indeterminate.value !== null,
    reconcile: () => reconcileIndeterminate(),
    retryIndeterminate: () => retryIndeterminate(),
    discardLocal: () => discardLocal(),
    overwriteLocal: () => overwriteWithLocal(),
    termDialogVisible: () => termDialog.value.visible,
    termChoices: () =>
      termDialog.value.options.map((option) => option.id),
    chooseTerm: (choice: string) => {
      termDialog.value.choice = choice
      chooseTerm()
    },
    cancelTerm: () => cancelTerm(),
    termNotice: () => termNotice.value,
    editDisabled: () => editDisabled.value,
    typingDisabled: () => typingDisabled.value,
    identity: () => identity.value,
    editEpoch: () => epoch.value,
    backToList: () => backToList(),
    photos: () => photos.value,
    photoChunk: () => photoChunk.value,
    photoChunkCount: () => photoChunks.value.length,
    nextPhotoChunk: () => changePhotoChunk(1),
    prevPhotoChunk: () => changePhotoChunk(-1),
    photoUrl: (assetId: string) => photoUrls.value[assetId] ?? null,
    photoFailure: (assetId: string) => photoFailures.value[assetId] ?? null,
    retryPhoto: (assetId: string) => retryPhoto(assetId),
    setCaption: (assetId: string, caption: string) => {
      const photo = photos.value.find((item) => item.asset_id === assetId)
      if (!photo) return
      photo.caption = caption
      onUserInput()
      return saveCaption(photo)
    },
    movePhoto: (index: number, delta: number) => movePhoto(index, delta),
    removePhoto: (assetId: string) => {
      const photo = photos.value.find((item) => item.asset_id === assetId)
      if (photo) return removePhoto(photo)
    },
    uploadBusy: () => uploadBusy.value,
    photoDragActive: () => photoDragActive.value,
    onPhotoDrop: (event: DragEvent) => onPhotoDrop(event),
    aiBusy: () => aiBusy.value,
    aiIntent: () => aiIntent.value,
    aiSubmitBusy: () => aiSubmitBusy.value,
    externalBusy: () => externalBusy.value,
    aiTaskId: () => aiTaskId.value,
    aiTaskStatus: () => aiTaskStatus.value,
    aiTaskStatusLabel: () => aiTaskStatusLabel.value,
    aiTaskPhase: () => aiTaskPhase.value,
    aiTaskReason: () => aiTaskReason.value,
    aiTaskReasonLabel: () => aiTaskReasonLabel.value,
    aiTaskElapsedMs: () => aiTaskElapsedMs.value,
    aiTaskSeq: () => aiTaskSeq.value,
    aiTaskExecutionId: () => aiTaskExecutionId.value,
    aiTaskAttemptNo: () => aiTaskAttemptNo.value,
    aiTaskReasoning: () => aiTaskReasoning.value,
    aiTaskProgressAvailable: () => aiTaskProgressAvailable.value,
    aiTaskProgressTruncated: () => aiTaskProgressTruncated.value,
    aiAutoAdoptResult: () => aiAutoAdoptResult.value,
    aiInlineItems: () => aiInlineItems.value,
    aiRetryState: () =>
      aiRetryState.value
        ? {
            task_id: aiRetryState.value.taskId,
            execution_id: aiRetryState.value.executionId,
            task_type: aiRetryState.value.taskType,
            status: aiRetryState.value.status,
            reason: aiRetryState.value.reason,
            requires_ack: aiRetryState.value.requiresAck,
          }
        : null,
    aiRetryTitle: () => aiRetryTitle.value,
    aiRetryReasonLabel: () => aiRetryReasonLabel.value,
    aiRetryAck: () => aiRetryAck.value,
    setAiRetryAck: (value: boolean) => {
      aiRetryAck.value = value
    },
    retryAiTask: () => retryAiTask(),
    resubmitAiRetry: () => resubmitAiRetry(),
    aiRetryUnknownActive: () => aiRetryUnknown.value !== null,
    aiRetryNotice: () => aiRetryNotice.value,
    createGenerateTask: () => createAiTask('game_observation_generate'),
    createRewriteTask: (target: ObservationTarget) =>
      createAiTask('game_observation_rewrite', target),
    candidates: () => candidates.value,
    loadCandidates: (preferred?: string, reset = true, openAfter = true) =>
      loadCandidates(preferred, reset, openAfter),
    candidateOpen: () => candidateOpen.value,
    candidateId: () => candidateId.value,
    autoAdoptNotice: () => autoAdoptNotice.value,
    openCandidate: (id: string) => openCandidate(id),
    candidateDetailLoading: () => candidateDetailLoading.value,
    candidateDetailError: () => candidateDetailError.value,
    candidateDetail: () =>
      candidateDetail.value
        ? {
            id: candidateDetail.value.id,
            task_type: candidateDetail.value.task_type,
            available_targets: candidateDetail.value.available_targets,
            adoption_state: candidateDetail.value.adoption_state,
            review_warning: candidateDetail.value.review_warning,
            review_fragments: candidateDetail.value.review_fragments,
            source_change: candidateDetail.value.source_change ?? null,
            source: candidateDetail.value.source ?? null,
            raw_candidate: candidateDetail.value.raw_candidate,
          }
        : null,
    candidateTargets: () => [...candidateTargets.value],
    candidateEdit: () => JSON.parse(JSON.stringify(candidateEdit.value)),
    candidateEditDirty: () => candidateEditDirty.value,
    setCandidateText: (target: string, value: string) =>
      setCandidateTextValue(target, value),
    setCandidateEvaluation: (key: EvaluationKey, value: string) =>
      setCandidateEvaluationValue(key, value),
    adoptOrReview: () => adoptOrReview(),
    cancelCandidateEdit: () => cancelCandidateEdit(),
    regenerateInstruction: () => regenerateInstruction.value,
    setRegenerateInstruction: (value: string) => {
      regenerateInstruction.value = value
    },
    regenerateCandidate: () => regenerateCandidate(),
    regeneratedCandidateId: () => regeneratedCandidateId.value,
    openRegeneratedCandidate: () => openRegeneratedCandidate(),
    toggleTarget: (target: ObservationTarget) => toggleTarget(target),
    setTargets: (targets: ObservationTarget[]) => {
      candidateTargets.value = [...targets]
    },
    previewAdoption: () => previewAdoption(),
    adoptionPreview: () =>
      adoptionPreview.value
        ? {
            source_state: adoptionPreview.value.source_state,
            requires_review_decision:
              adoptionPreview.value.requires_review_decision,
            selected_targets: adoptionPreview.value.selected_targets,
            changed: adoptionPreview.value.changed,
            before: adoptionPreview.value.before,
            after: adoptionPreview.value.after,
            diff: adoptionPreview.value.diff,
            warning: adoptionPreview.value.warning,
            fragments: adoptionPreview.value.fragments,
          }
        : null,
    setReviewChecked: (value: boolean) => {
      reviewChecked.value = value
    },
    reviewChecked: () => reviewChecked.value,
    adopt: () => adoptCandidate(),
    adoptBusy: () => adoptBusy.value,
    historyOpen: () => historyOpen.value,
    openHistory: () => openHistory(),
    historyItems: () => historyItems.value,
    aiTaskRows: () => aiTaskRows.value,
    aiTaskRowProgress: () => aiTaskRowProgress.value,
    aiTaskListLoading: () => aiTaskListLoading.value,
    aiTaskListError: () => aiTaskListError.value,
    refreshAiTaskList: () => loadAiTaskList(),
    selectHistory: (version: number) => selectHistory(version),
    historyDetail: () =>
      historyDetail.value
        ? {
            version: historyDetail.value.version,
            payload: historyDetail.value.payload,
            photos: historyDetail.value.photos,
          }
        : null,
    restoreTermDecision: () => restoreTermDecision.value,
    restoreUseCurrentTermName: () => restoreUseCurrentTermName.value,
    setRestoreUseCurrentTermName: (value: boolean) => {
      restoreUseCurrentTermName.value = value
    },
    setRestoreTermDecision: (value: string) => {
      restoreTermDecision.value = value as typeof restoreTermDecision.value
    },
    setRestoreTermId: (value: string) => {
      restoreTermId.value = value
    },
    previewRestore: () => previewRestore(),
    restorePreview: () =>
      restorePreview.value
        ? {
            source_version: restorePreview.value.source_version,
            source_term_name: restorePreview.value.source_term_name,
            target_term_name: restorePreview.value.target_term_name,
            effective_term_id: restorePreview.value.effective_term_id,
            effective_payload: restorePreview.value.effective_payload,
            photos: restorePreview.value.photos,
            warnings: restorePreview.value.warnings,
            expires_at: restorePreview.value.expires_at,
          }
        : null,
    confirmRestore: () => confirmRestore(),
    reconcileRestore: () => reconcileRestore(),
    restoreBusy: () => restoreBusy.value,
    restoreNotice: () => restoreNotice.value,
    restoreUnknownActive: () => restoreUnknown.value,
    retryRestore: () => retryRestore(),
    historyPhotos: () =>
      historyDetail.value
        ? historyDetail.value.photos.map((item) => ({
            asset_id: item.asset_id,
            sort_order: item.sort_order,
            caption: item.caption,
          }))
        : [],
    historyPhotoChunk: () => historyPhotoChunk.value,
    historyPhotoUrl: (assetId: string) =>
      historyPhotoUrls.value[assetId] ?? null,
    historyPhotoFailure: (assetId: string) =>
      historyPhotoFailures.value[assetId] ?? null,
    changeHistoryPhotoChunk: (delta: number) =>
      changeHistoryPhotoChunk(delta),
    needsSave: () => needsSave.value,
    retainPending: () => retainPending.value,
    captionDirty: () => captionDirty.value,
    pendingMaterialActive: () => pendingMaterial.value !== null,
    reconcileMaterial: () => reconcileMaterial(),
    retryMaterial: () => retryMaterial(),
    aiUnknownActive: () => aiUnknown.value !== null,
    reconcileAiCreate: () => reconcileAiCreate(),
    adoptUnknownActive: () => adoptUnknown.value !== null,
    adoptCommittedActive: () => adoptCommitted.value !== null,
    reconcileAdopt: () => reconcileAdopt(),
    retryAdopt: () => retryAdopt(),
    retryAdoptRead: () => retryAdoptRead(),
    previewActive: () => adoptionPreview.value !== null,
    previewEpoch: () => previewEpoch.value,
    openTermDialogManual: () => openTermDialogManual(),
    historyBusy: () => writeBlocked.value,
    errorText: () => errorText.value,
    sections: () => observationSectionNav.value.map((section) => ({
      key: section.key,
      label: section.label,
      badge: section.badge,
    })),
    activeSection: () => activeObservationSection.value,
    selectSection: (key: string) => selectObservationSection(key as ObservationSectionKey),
    openSectionEditor: (key: string) => openSectionEditor(key as ObservationSectionKey),
    openObservationSection: (key: string) => openObservationSection(key as ObservationSectionKey),
    photoDialogOpen: () => photoDialogOpen.value,
    openPhotoManager: () => openPhotoManager(),
    closePhotoManager: () => closePhotoManager(),
    cancelSectionEditor: () => cancelSectionEditor(),
    applySectionEditor: () => applySectionEditor(),
    sectionOpen: () => sectionDialogOpen.value,
    sectionKey: () => sectionModal.value?.key ?? null,
    sectionDirty: () => sectionModalDirty.value,
    sectionConflict: () => sectionConflict.value,
    sectionConflictSignature: () => sectionConflictSignature.value,
    sectionComposing: () => modalComposing.value,
    sectionApplying: () => sectionApplying.value,
    sectionApplyBlocked: () => props.frozen || editDisabled.value || sectionApplying.value,
    sectionNotice: () => sectionNotice.value,
    sectionForm: () => (sectionModal.value ? cloneObservationForm(sectionModal.value.form) : null),
    sectionObservationId: () => sectionModal.value?.observationId ?? null,
    sectionRevision: () => sectionModal.value?.revision ?? null,
    sectionEpoch: () => sectionModal.value?.epoch ?? null,
    setSectionField: (field: keyof ObservationForm, value: string) => {
      const modal = sectionModal.value
      if (!modal) return
      ;(modal.form as unknown as Record<string, unknown>)[field] = value
    },
    setSectionEvaluation: (key: EvaluationKey, value: string) => {
      if (!sectionModal.value) return
      sectionModal.value.form.analysis_evaluation[key] = value
    },
    setSectionSubject: (index: number, value: string) => {
      if (!sectionModal.value) return
      sectionModal.value.form.subjects[index] = value
    },
    addSectionSubject: () => addSectionSubject(),
    removeSectionSubject: (index: number) => removeSectionSubject(index),
    blockingDraft: () => bridge.blockingDraft?.() ?? null,
  }
  emit('register-editor', bridge)
  void load()
})

onBeforeUnmount(() => {
  editorAlive = false
  if (autoTimer.value !== null) clearTimeout(autoTimer.value)
  sectionModal.value = null
  sectionDialogOpen.value = false
  photoDialogOpen.value = false
  sectionConflict.value = false
  sectionConflictSignature.value = null
  releaseModalComposition()
  sectionModalSeq += 1
  candidateDetailLoading.value = false
  candidateDetailError.value = ''
  photoCache.dispose()
  historyPhotoCache.dispose()
  delete (window as unknown as { __d1ObservationEditor?: object }).__d1ObservationEditor
  emit('register-editor', null)
})
</script>

<template>
  <div
    class="obs-editor"
    data-d1="obs-editor"
    @input="onDraftInput"
    @change="onDraftInput"
    @compositionstart="composing = true"
    @compositionend="composing = false"
  >
    <AiInlineProgress
      :items="aiInlineItems"
      @action="onAiInlineAction"
      @close="aiInlineDismissed = true"
    />
    <div class="toolbar">
      <div class="record-headline">
        <p class="kicker">游戏观察</p>
        <h2>{{ observationSubjectList(form.subjects).join('、') || '观察记录' }}</h2>
        <p class="muted">
          {{ recordLabel }} · {{ form.observation_date || '（无日期）' }} · {{ termLabel }} ·
          草稿 v{{ current?.revision ?? '—' }}
        </p>
      </div>
      <div class="actions">
        <el-button size="small" :disabled="props.frozen" data-d1="obs-back-list" @click="backToList">
          返回列表
        </el-button>
      </div>
    </div>

    <el-alert
      v-if="phase === 'loading'"
      type="info"
      :closable="false"
      title="正在读取观察记录…"
    />
    <el-alert
      v-else-if="phase === 'failed'"
      type="error"
      :closable="false"
      :title="errorText || '读取观察记录失败'"
    >
      <el-button size="small" @click="load">重试</el-button>
    </el-alert>

    <template v-else>
      <el-alert
        v-if="termNotice"
        type="warning"
        :closable="false"
        :title="termNotice"
        class="block"
      />

      <el-alert
        v-if="phase === 'conflict'"
        type="warning"
        :closable="false"
        title="服务端草稿已更新：当前编辑内容已保留"
        class="block"
      >
        <p class="muted">
          请选择载入服务端版本（放弃本地修改）或以本地内容覆盖保存。
        </p>
        <el-button size="small" data-d1="obs-discard" @click="discardLocal">
          载入服务端
        </el-button>
        <el-button size="small" type="primary" data-d1="obs-overwrite" @click="overwriteWithLocal">
          以本地内容覆盖
        </el-button>
      </el-alert>

      <el-alert
        v-if="indeterminate"
        type="warning"
        :closable="false"
        title="保存结果待核对：请勿直接关闭"
        class="block"
      >
        <p class="muted">
          上一次保存可能已提交。请先查询服务端回执；同一请求不会重复执行。
        </p>
        <el-button size="small" data-d1="obs-reconcile" @click="reconcileIndeterminate">
          查询保存回执
        </el-button>
        <el-button size="small" type="primary" data-d1="obs-retry" @click="retryIndeterminate">
          再次提交
        </el-button>
      </el-alert>

      <el-alert
        v-if="pendingMaterial"
        type="warning"
        :closable="false"
        title="照片操作结果待核对：请先查询回执"
        class="block"
      >
        <p class="muted">
          当前请求已保留；查询到已提交结果会更新照片，不会重复执行。
        </p>
        <el-button size="small" data-d1="obs-material-reconcile" @click="reconcileMaterial">
          查询照片回执
        </el-button>
        <el-button size="small" type="primary" data-d1="obs-material-retry" @click="retryMaterial">
          重新提交同一请求
        </el-button>
      </el-alert>

      <el-alert
        v-if="adoptUnknown"
        type="warning"
        :closable="false"
        title="候选采用结果待核对：请先查询回执"
        class="block"
      >
        <el-button size="small" data-d1="obs-adopt-reconcile" @click="reconcileAdopt">
          查询采用回执
        </el-button>
        <el-button size="small" type="primary" data-d1="obs-adopt-retry" @click="retryAdopt">
          重新提交同一采用
        </el-button>
      </el-alert>

      <el-alert
        v-if="adoptCommitted"
        type="warning"
        :closable="false"
        title="采用已保存，但正文读取失败：只重试读取，不会重复写入"
        class="block"
        data-d1="obs-adopt-committed"
      >
        <p class="muted">
          候选、草稿和当前编辑仍保留；读到采用回执对应的新正文后才关闭候选并清除。
        </p>
        <el-button
          size="small"
          type="primary"
          :loading="adoptReadBusy"
          data-d1="obs-adopt-read-retry"
          @click="retryAdoptRead"
        >
          重试读取正文
        </el-button>
      </el-alert>

      <el-alert
        v-if="restoreUnknown"
        type="warning"
        :closable="false"
        title="历史恢复结果待核对：请先查询回执"
        class="block"
      >
        <el-button size="small" data-d1="obs-restore-reconcile" @click="reconcileRestore">
          查询恢复回执
        </el-button>
        <el-button size="small" type="primary" data-d1="obs-restore-retry" @click="retryRestore">
          重新提交同一恢复
        </el-button>
      </el-alert>

      <el-alert
        v-if="aiUnknown"
        type="warning"
        :closable="false"
        title="AI 提交结果待核对：请先查询回执"
        class="block"
      >
        <p class="muted">不会自动重新发送 AI 请求；确认后再继续。</p>
        <el-button size="small" data-d1="obs-ai-reconcile" @click="reconcileAiCreate">
          查询 AI 回执
        </el-button>
      </el-alert>

      <Teleport
        :to="navigationTarget || 'body'"
        :disabled="!navigationTarget"
      >
        <nav
          class="section-jumps"
          :class="{ 'obs-sections-in-rail': !!navigationTarget }"
          data-d1="obs-section-jumps"
          aria-label="阅读与编辑观察栏目"
        >
          <span class="section-jumps-label">阅读与编辑</span>
          <el-button
            v-for="section in observationQuickSections"
            :key="section.key"
            size="small"
            class="section-jump"
            :disabled="props.frozen || editDisabled"
            :data-d1="`obs-section-open-${section.key}`"
            :title="`直接打开${section.label}`"
            @click="openObservationSection(section.key, $event)"
          >
            {{ section.label }}
            <span class="section-jump-badge">{{ section.badge }}</span>
          </el-button>
          <span class="muted">点击阅读正文可直接编辑并自动保存；点栏目按钮打开全文编辑，照片在独立管理弹窗中处理。</span>
        </nav>
      </Teleport>

      <div class="obs-detail">
        <section class="read-sheet" data-d1="obs-read-table" role="table" aria-label="观察记录阅读表">
          <header class="sheet-title">
            <h2 data-d1="obs-read-title">{{ observationSubjectList(form.subjects).join('、') || '观察记录' }}</h2>
            <p class="muted">{{ recordLabel }} · {{ form.observation_date || '未填日期' }} · {{ termLabel }}</p>
          </header>

          <div class="sheet-row" data-d1="obs-section-basic" role="row">
            <div class="sheet-label" role="rowheader">观察资料</div>
            <div class="sheet-body" role="cell" data-d1="obs-basic">
              <div class="read-lines">
                <div class="read-line"><span class="read-label">日期</span><span>{{ observationDisplay(form.observation_date) }}</span></div>
                <div class="read-line"><span class="read-label">时间</span><span>{{ form.start_time || '—' }} – {{ form.end_time || '—' }}</span></div>
                <div class="read-line"><span class="read-label">记录类型</span><span>{{ RECORD_TYPE_LABELS[recordType] }}</span></div>
                <div class="read-line"><span class="read-label">园所</span><span>{{ observationDisplay(form.school_name) }}</span></div>
                <div class="read-line"><span class="read-label">班级</span><span>{{ observationDisplay(form.class_name) }}</span></div>
                <div class="read-line"><span class="read-label">观察者</span><span>{{ observationDisplay(form.observer_name) }}</span></div>
                <div class="read-line"><span class="read-label">成人数目</span><span>{{ observationDisplay(form.adult_count) }}</span></div>
                <div class="read-line"><span class="read-label">儿童数目（参与总人数）</span><span>{{ observationDisplay(form.child_count) }}</span></div>
                <div class="read-line"><span class="read-label">统一观察年龄</span><span>{{ observationDisplay(form.age_years) }}</span></div>
                <div class="read-line term-row">
                  <span class="read-label">学期归属</span>
                  <span>
                    {{ termLabel }}
                    <el-button size="small" :disabled="editDisabled" data-d1="obs-term-adjust" @click="openTermDialogManual">
                      调整学期归属
                    </el-button>
                  </span>
                </div>
              </div>
              <el-alert
                v-if="basicMissing.length"
                type="info"
                :closable="false"
                title="资料未完整（不阻止保存或手写）"
                class="block"
                data-d1="obs-basic-missing"
              >
                {{ basicMissing.map(field => BASIC_FIELD_LABELS[field]).join('、') }}
              </el-alert>
              <el-alert
                v-for="warning in contradictions"
                :key="warning"
                type="warning"
                :closable="false"
                :title="warning"
                class="block"
                data-d1="obs-contradiction"
              />
            </div>
            <div class="sheet-edit">
              <el-button type="primary" text :disabled="props.frozen || editDisabled" data-d1="obs-section-edit-basic" @click="openSectionEditor('basic', $event)">编辑</el-button>
            </div>
          </div>

          <div class="sheet-row" data-d1="obs-section-subjects" role="row">
            <div class="sheet-label" role="rowheader">对象与环境</div>
            <div class="sheet-body" role="cell" data-d1="obs-subjects">
              <div class="read-lines">
                <div class="read-line"><span class="read-label">重点观察幼儿</span><span>{{ observationSubjectList(form.subjects).join('、') || '（未填写）' }}</span></div>
                <div class="read-line">
                  <span class="read-label">观察环境</span>
                  <el-input
                    v-if="inlineBodyField === 'environment'"
                    :model-value="form.environment"
                    :disabled="editDisabled"
                    data-d1="obs-environment-inline"
                    @input="(value: string) => { form.environment = value; onUserInput() }"
                    @blur="finishInlineBody"
                    @keydown.esc.prevent="inlineBodyField = null"
                  />
                  <span v-else class="read-text read-text-scroll read-click-edit" tabindex="0" role="button" title="点击直接编辑观察环境" @click="editInlineBody('environment')" @keydown.enter.prevent="editInlineBody('environment')" @keydown.space.prevent="editInlineBody('environment')">{{ observationDisplay(form.environment) }}</span>
                </div>
              </div>
            </div>
            <div class="sheet-edit">
              <el-button type="primary" text :disabled="props.frozen || editDisabled" data-d1="obs-section-edit-subjects" @click="openSectionEditor('subjects', $event)">阅读 / 编辑</el-button>
            </div>
          </div>

          <div class="sheet-row" data-d1="obs-section-body" role="row">
            <div class="sheet-label" role="rowheader">观察正文</div>
            <div class="sheet-body" role="cell" data-d1="obs-body">
              <div class="read-lines">
                <div class="read-line">
                  <span class="read-label">观察目标</span>
                  <el-input
                    v-if="inlineBodyField === 'goal'"
                    :model-value="form.observation_goal"
                    type="textarea"
                    :rows="2"
                    :disabled="editDisabled"
                    data-d1="obs-goal-inline"
                    @input="(value: string) => { form.observation_goal = value; onUserInput() }"
                    @blur="finishInlineBody"
                    @keydown.esc.prevent="inlineBodyField = null"
                  />
                  <p v-else class="read-text read-text-scroll read-click-edit" tabindex="0" role="button" title="点击直接编辑观察目标" data-d1="obs-goal-read" @click="editInlineBody('goal')" @keydown.enter.prevent="editInlineBody('goal')" @keydown.space.prevent="editInlineBody('goal')">{{ observationDisplay(form.observation_goal) }}</p>
                </div>
                <div class="read-line">
                  <span class="read-label">观察记录</span>
                  <el-input
                    v-if="inlineBodyField === 'process'"
                    :model-value="form.observation_process"
                    type="textarea"
                    :rows="5"
                    :disabled="editDisabled"
                    data-d1="obs-process-inline"
                    @input="(value: string) => { form.observation_process = value; onUserInput() }"
                    @blur="finishInlineBody"
                    @keydown.esc.prevent="inlineBodyField = null"
                  />
                  <p v-else class="read-text read-text-scroll read-click-edit" tabindex="0" role="button" title="点击直接编辑观察记录" data-d1="obs-process-read" @click="editInlineBody('process')" @keydown.enter.prevent="editInlineBody('process')" @keydown.space.prevent="editInlineBody('process')">{{ observationDisplay(form.observation_process) }}</p>
                </div>
              </div>
              <p class="muted">点正文直接编辑；也可点“阅读 / 编辑”打开全文，长内容不裁切。</p>
            </div>
            <div class="sheet-edit">
              <el-button type="primary" text :disabled="props.frozen || editDisabled" data-d1="obs-section-edit-body" @click="openSectionEditor('body', $event)">阅读 / 编辑</el-button>
            </div>
          </div>

          <div class="sheet-row" data-d1="obs-section-support" role="row">
            <div class="sheet-label" role="rowheader">支持策略</div>
            <div class="sheet-body" role="cell" data-d1="obs-support-read">
              <el-input
                v-if="inlineBodyField === 'support'"
                :model-value="form.support_strategy"
                type="textarea"
                :rows="4"
                :disabled="editDisabled"
                data-d1="obs-support-inline"
                @input="(value: string) => { form.support_strategy = value; onUserInput() }"
                @blur="finishInlineBody"
                @keydown.esc.prevent="inlineBodyField = null"
              />
              <p v-else class="read-text read-text-scroll read-click-edit" tabindex="0" role="button" title="点击直接编辑支持策略" @click="editInlineBody('support')" @keydown.enter.prevent="editInlineBody('support')" @keydown.space.prevent="editInlineBody('support')">{{ observationDisplay(form.support_strategy) }}</p>
            </div>
            <div class="sheet-edit">
              <el-button type="primary" text :disabled="props.frozen || editDisabled" data-d1="obs-section-edit-support" @click="openSectionEditor('support', $event)">阅读 / 编辑</el-button>
            </div>
          </div>

          <div class="sheet-row" data-d1="obs-section-evaluation" role="row">
            <div class="sheet-label" role="rowheader">评价分析 · 五领域</div>
            <div class="sheet-body" role="cell" data-d1="obs-evaluation">
              <div class="read-lines">
                <div v-for="row in observationEvaluationRows(form)" :key="row.key" class="read-line" :data-d1="`obs-eval-read-${row.key}`">
                  <span class="read-label">{{ row.label }}</span>
                  <el-input
                    v-if="inlineBodyField === `eval.${row.key}`"
                    :model-value="form.analysis_evaluation[row.key]"
                    type="textarea"
                    :rows="3"
                    :disabled="editDisabled"
                    :data-d1="`obs-eval-inline-${row.key}`"
                    @input="(value: string) => setInlineEvaluation(row.key, value)"
                    @blur="finishInlineBody"
                    @keydown.esc.prevent="inlineBodyField = null"
                  />
                  <p v-else class="read-text read-text-scroll read-click-edit" tabindex="0" role="button" :title="`点击直接编辑${row.label}`" @click="editInlineBody(`eval.${row.key}`)" @keydown.enter.prevent="editInlineBody(`eval.${row.key}`)" @keydown.space.prevent="editInlineBody(`eval.${row.key}`)">{{ observationDisplay(row.value) }}</p>
                </div>
              </div>
            </div>
            <div class="sheet-edit">
              <el-button type="primary" text :disabled="props.frozen || editDisabled" data-d1="obs-section-edit-evaluation" @click="openSectionEditor('evaluation', $event)">阅读 / 编辑</el-button>
            </div>
          </div>

          <div class="sheet-row photo-row" data-d1="obs-section-photos" role="row">
            <div class="sheet-label" role="rowheader">有序照片</div>
            <div class="sheet-body" role="cell" data-d1="obs-photos-summary">
              <p class="muted" data-d1="obs-photo-summary-order">
                照片顺序：{{ photos.length ? photos.map((_, index) => `照片 ${index + 1}`).join(' → ') : '尚无照片' }}。
              </p>
              <p class="muted">
                共 {{ photos.length }} 张；导入、说明、前移/后移和移除在独立照片管理中完成，仍写入当前记录。
              </p>
            </div>
            <div class="sheet-edit">
              <el-button type="primary" text :disabled="props.frozen || editDisabled" data-d1="obs-section-edit-photos" @click="openPhotoManager($event)">管理照片</el-button>
            </div>
          </div>
        </section>

        <aside class="ops-rail" data-d1="obs-rail" aria-label="生成与操作">
          <section class="rail-card rail-page-actions" data-d1="obs-page-actions">
            <header class="rail-head">
              <h3>本页操作</h3>
              <span class="muted">保存、导出和任务针对当前观察记录。</span>
            </header>
            <div class="rail-actions">
              <el-button
                class="rail-action"
                :disabled="props.frozen || externalBusy"
                data-d1="obs-export"
                @click="exportCurrent"
              >
                导出 Word
              </el-button>
              <el-button
                type="primary"
                class="rail-action"
                :loading="phase === 'saving'"
                :disabled="editDisabled"
                data-d1="obs-save"
                @click="manualSave"
              >
                保存
              </el-button>
              <el-button
                class="rail-action"
                :disabled="props.frozen"
                data-d1="obs-open-tasks"
                @click="openHistory"
              >
                任务
              </el-button>
              <el-button
                type="danger"
                plain
                class="rail-action"
                :disabled="editDisabled"
                data-d1="obs-clear-content"
                @click="requestClearCurrentObservation"
              >
                清空当前观察正文
              </el-button>
            </div>
          </section>
          <section class="rail-card" data-d1="obs-ai">
            <header class="rail-head">
              <h3>生成与操作</h3>
              <p class="muted">生成成功直接填入当前草稿；任务和来源提示保留，请核对后保存。</p>
            </header>
            <el-alert
              v-if="autoAdoptNotice"
              type="warning"
              :closable="false"
              class="block rail-alert"
              data-d1="obs-auto-adopt-notice"
              :title="autoAdoptNotice"
            />
            <el-alert
              v-if="aiMinimumMissing.length"
              type="info"
              :closable="false"
              title="AI 生成前还需补充（不影响保存和手写）"
              class="block rail-alert"
              data-d1="obs-ai-minimum"
            >
              {{ aiMinimumMissing.join('、') }}
            </el-alert>
            <div class="rail-actions">
              <el-button
                type="primary"
                class="rail-action"
                :loading="aiBusy"
                :disabled="editDisabled || !aiMinimumReady"
                data-d1="obs-generate"
                @click="createAiTask('game_observation_generate')"
              >
                生成四栏
              </el-button>
              <el-button
                v-for="target in OBSERVATION_TARGETS"
                :key="target"
                type="primary"
                plain
                class="rail-action"
                :disabled="editDisabled || !aiMinimumReady"
                :data-d1="`obs-rewrite-${target}`"
                @click="createAiTask('game_observation_rewrite', target)"
              >
                重写{{ TARGET_LABELS[target] }}
              </el-button>
            </div>
            <p class="muted" data-d1="obs-child-quote-note">
              可依据照片、观察情境和已存文字拟写少量幼儿原话；生成结果直接填入当前草稿，AI 拟写内容会保留来源提示，请逐字核对，不冒充录音或已采集事实。
            </p>
            <p v-if="aiTaskStatus" class="muted" data-d1="obs-task-status">
              任务状态：{{ aiTaskStatusLabel }}<template v-if="aiTaskPhase"> · {{ aiTaskPhase }}</template>
              <template v-if="aiTaskElapsedMs"> · 已等待 {{ Math.round(aiTaskElapsedMs / 1000) }} 秒</template>
            </p>
            <p v-if="aiTaskStatus && ['failed','outcome_unknown','paused'].includes(aiTaskStatus)" class="muted" data-d1="obs-task-reason">
              {{ aiTaskStatus === 'paused' ? '暂停原因' : '失败原因' }}：{{ aiTaskReasonLabel }}
            </p>

            <el-alert
              v-if="aiRetryNotice"
              type="warning"
              :closable="false"
              class="block rail-alert"
              data-d1="obs-ai-retry-notice"
              :title="aiRetryNotice"
            />
            <el-alert
              v-if="aiRetryUnknown"
              type="warning"
              :closable="false"
              class="block rail-alert"
              data-d1="obs-ai-retry-unknown"
              title="AI 重试提交结果待核对"
            >
              <p class="muted">该重试可能已提交；再次提交同一请求只会查回执／幂等重交，不会创建新的收费执行。</p>
              <el-button size="small" type="primary" data-d1="obs-ai-retry-resubmit" :loading="aiRetryBusy" @click="resubmitAiRetry">再次提交同一重试请求</el-button>
            </el-alert>
            <el-alert
              v-if="aiRetryState"
              :type="aiRetryAlertType"
              :closable="false"
              class="block rail-alert"
              data-d1="obs-ai-retry-state"
              :title="aiRetryTitle"
            >
              <p class="muted">原因：{{ aiRetryReasonLabel }}</p>
              <p v-if="aiRetryState.requiresAck" class="muted">供应商可能已经处理了上一次请求，重试可能重复处理或计费；应用不会自动重发，也不会保证重试成功。</p>
              <p v-else-if="aiRetryState.status === 'paused'" class="muted">任务已暂停，通常尚未发送或等待配置处理；请查看原因后再决定是否重试。</p>
              <p v-else class="muted">重试会发起新的 AI 请求，可能产生费用；原正文、照片和历史会保留。</p>
              <p v-if="aiRetryBlockedBySource" class="muted">输入资料已经变化，不能沿用旧输入重试；请用当前资料重新生成。</p>
              <el-checkbox v-if="aiRetryState.requiresAck" v-model="aiRetryAck" data-d1="obs-ai-retry-ack">我理解结果可能已处理，并接受可能重复计费</el-checkbox>
              <el-button
                v-if="!aiRetryBlockedBySource"
                type="primary"
                size="small"
                :loading="aiRetryBusy"
                :disabled="editDisabled || aiRetryUnknown !== null || (aiRetryState.requiresAck && !aiRetryAck)"
                data-d1="obs-ai-retry"
                @click="retryAiTask"
              >
                {{ aiRetryActionLabel }}
              </el-button>
            </el-alert>
            <div v-if="candidates.length" class="rail-candidates">
              <p class="rail-subtitle">最近候选</p>
              <el-select
                :model-value="candidateId"
                placeholder="选择候选"
                size="small"
                data-d1="obs-candidate-select"
                @change="(value: string) => openCandidate(value)"
              >
                <el-option
                  v-for="candidate in candidates"
                  :key="candidate.id"
                  :label="candidateLabel(candidate)"
                  :value="candidate.id"
                />
              </el-select>
              <el-button v-if="candidateCursor" size="small" data-d1="obs-candidate-more" @click="loadMoreCandidates">加载更多候选</el-button>
              <p class="muted">选择候选后核对并采用；未采用的候选可以保留，不影响离开。</p>
            </div>
            <div
              v-if="candidateOpen && !candidateDetail"
              class="rail-candidates rail-candidate-failure"
              data-d1="obs-candidate-failure"
            >
              <p class="muted" data-d1="obs-candidate-failure-message">
                {{ candidateDetailLoading ? '正在读取候选正文…' : (candidateDetailError || '候选读取失败') }}
              </p>
              <div class="candidate-failure-actions">
                <el-button
                  size="small"
                  type="primary"
                  :loading="candidateDetailLoading"
                  :disabled="candidateDetailLoading || adoptionFlowBusy || adoptBusy || adoptUnknown !== null || adoptCommitted !== null"
                  data-d1="obs-candidate-retry"
                  @click="retryCandidateDetail"
                >
                  重试读取
                </el-button>
                <el-button
                  size="small"
                  :disabled="adoptionFlowBusy || adoptBusy || adoptUnknown !== null || adoptCommitted !== null"
                  data-d1="obs-candidate-close"
                  @click="cancelCandidateEdit"
                >
                  关闭候选
                </el-button>
              </div>
              <p class="muted">只重试读取候选正文，不会重复采用或生成 AI 任务。</p>
            </div>
          </section>
        </aside>
        <div v-if="candidateOpen && candidateDetail" ref="candidateAudit" class="candidate candidate-audit" data-d1="obs-candidate">
          <p class="muted">
            候选 {{ candidateDetail.id }} · {{ adoptionStateLabel(candidateDetail.adoption_state) }}
          </p>
          <el-alert
            v-if="candidateDetail.review_warning?.message"
            type="warning"
            :closable="false"
            :title="candidateDetail.review_warning.message"
          />

          <el-alert
            v-if="candidateDetail.source?.internal_context?.missing_fields?.length"
            type="info"
            :closable="false"
            title="生成时未填写的内容（供核对）"
            data-d1="obs-candidate-missing"
          >
            {{ candidateDetail.source.internal_context.missing_fields.map(missingFieldLabel).join('、') }}
          </el-alert>
          <el-alert
            v-for="warning in candidateDetail.source?.internal_context?.warnings ?? []"
            :key="warning.code || warning.message"
            type="warning"
            :closable="false"
            :title="warning.message || warning.code || '候选输入提示'"
          />
          <div
            v-if="candidateOriginalSource !== null"
            class="candidate-block"
            data-d1="obs-candidate-original-source"
          >
            <p class="muted" data-d1="obs-candidate-original-label">
              {{ candidateOriginalLabel }}
            </p>
            <pre>{{ candidateOriginalSource || '（生成前该栏为空）' }}</pre>
            <p class="muted">
              这里可能包含教师已保存的原话；候选中的引号请结合原话核对，不能统称为 AI 新造。
            </p>
          </div>
          <p class="muted" data-d1="obs-candidate-editable">
            AI 候选（可编辑；核对后采用，未采用不写入正文）。
          </p>
          <div class="targets">
            <el-checkbox
              v-for="target in candidateDetail.available_targets"
              :key="target"
              :model-value="candidateTargets.includes(target as ObservationTarget)"
              :disabled="candidateDetail.task_type !== 'game_observation_generate'"
              @change="() => toggleTarget(target as ObservationTarget)"
            >
              {{ TARGET_LABELS[target as ObservationTarget] ?? target }}
            </el-checkbox>
          </div>
          <div class="candidate-text">
            <div v-for="target in candidateDetail.available_targets" :key="target" class="candidate-block">
              <strong>{{ TARGET_LABELS[target as ObservationTarget] ?? target }}</strong>
              <template v-if="target === 'analysis_evaluation'">
                <label
                  v-for="key in EVALUATION_KEYS"
                  :key="key"
                  class="candidate-eval"
                >
                  <span>{{ EVALUATION_LABELS[key] }}</span>
                  <el-input
                    type="textarea"
                    :rows="2"
                    :model-value="candidateEvaluationValue(key)"
                    :disabled="editDisabled"
                    :data-d1="`obs-candidate-eval-${key}`"
                    @update:model-value="(value: string) => setCandidateEvaluationValue(key, value)"
                  />
                </label>
              </template>
              <el-input
                v-else
                type="textarea"
                :rows="target === 'observation_process' ? 5 : 3"
                :model-value="candidateTextValue(target)"
                :disabled="editDisabled"
                :data-d1="`obs-candidate-text-${target}`"
                @update:model-value="(value: string) => setCandidateTextValue(target, value)"
              />
            </div>
          </div>
          <p class="muted">
            只写入已勾选栏目；未勾选字段、评分五领域和当前正文其他内容保持不变。
          </p>
          <div class="candidate-actions">
            <el-button
              size="small"
              type="primary"
              :loading="adoptBusy"
              :disabled="editDisabled || adoptionPreview?.requires_review_decision"
              data-d1="obs-adopt-direct"
              @click="adoptOrReview"
            >
              采用并保存
            </el-button>
            <el-button
              size="small"
              :disabled="adoptBusy || adoptUnknown !== null"
              data-d1="obs-cancel-candidate"
              @click="cancelCandidateEdit"
            >
              取消本次候选编辑
            </el-button>
          </div>
          <div v-if="candidateDetail.review_fragments.length" class="fragments" data-d1="obs-candidate-fragments">
            <p class="muted">需核对的对话片段（不会进入正文或 Word）：</p>
            <p class="muted">
              只列出候选中的引号片段，不判断哪些来自教师已存原话、哪些由 AI 拟写。
            </p>
            <ul>
              <li v-for="(fragment, index) in candidateDetail.review_fragments" :key="index">
                {{ targetLabel(fragment.target) }}：{{ fragment.text }}
              </li>
            </ul>
          </div>
          <div
            v-if="adoptionPreview?.requires_review_decision"
            class="preview"
            data-d1="obs-adoption-preview"
          >
            <div class="candidate-block">
              <strong>来源已变化的资料</strong>
              <p>{{ sourceChangeLabels(adoptionPreview.diff).join('、') || '来源资料' }}</p>
            </div>
            <el-alert
              type="warning"
              :closable="false"
              title="来源已变化：请核对当前差异后确认采用"
            />
            <label class="review-confirm">
              <input
                type="checkbox"
                :checked="reviewChecked"
                data-d1="obs-review-checked"
                @change="reviewChecked = ($event.target as HTMLInputElement).checked"
              />
              已核对差异，确认按当前编辑采用
            </label>
            <el-button
              size="small"
              type="primary"
              :loading="adoptBusy"
              :disabled="editDisabled"
              data-d1="obs-adopt"
              @click="adoptCandidate"
            >
              确认采用并保存
            </el-button>
          </div>
          <div class="candidate-regenerate">
            <el-input
              v-model="regenerateInstruction"
              type="textarea"
              :rows="2"
              maxlength="500"
              show-word-limit
              placeholder="定向修改要求（可选：说明哪个栏目、希望怎么改）"
              :disabled="editDisabled || aiBusy"
              data-d1="obs-regenerate-instruction"
            />
            <p class="muted">
              重新生成使用原候选与当前已保存正文；未采用的本地编辑不会作为原候选。
              失败、取消或迟到响应不会替换原候选和已保存正文。
            </p>
            <el-button
              size="small"
              :loading="aiBusy"
              :disabled="editDisabled || aiBusy || candidateDetail.adoption_state !== 'eligible'"
              data-d1="obs-regenerate"
              @click="regenerateCandidate"
            >
              重新生成
            </el-button>
          </div>
          <el-alert
            v-if="regeneratedCandidateId"
            type="success"
            :closable="false"
            class="block"
            data-d1="obs-regenerate-notice"
            title="新候选已生成"
          >
            <p class="muted">
              候选 {{ regeneratedCandidateId }} 尚未采用；原候选与当前编辑保持不变。
            </p>
            <el-button
              size="small"
              type="primary"
              data-d1="obs-regenerate-open"
              @click="openRegeneratedCandidate"
            >
              打开新候选
            </el-button>
          </el-alert>
        </div>
      </div>
    </template>

    <el-dialog
      :model-value="sectionDialogOpen"
      :title="sectionModalTitle"
      width="760px"
      :close-on-click-modal="false"
      data-d1="obs-section-dialog"
      @update:model-value="(value: boolean) => { if (!value) cancelSectionEditor() }"
    >
      <div
        data-d1="obs-section-compose"
        @compositionstart.stop="onSectionCompositionStart"
        @compositionend.stop="onSectionCompositionEnd"
      >
      <template v-if="sectionModal">
        <p class="muted" data-d1="obs-section-identity">
          正在编辑：{{ observationSectionInfo(sectionModal.key).label }} ·
          草稿 v{{ sectionModal.revision ?? '—' }} ·
          {{ sectionModal.observationId === props.observationId ? '当前记录' : '记录已变化，停止填回' }}
        </p>
        <p v-if="sectionModalDirty" class="muted" data-d1="obs-section-pending">
          弹窗内容尚未填回草稿；离开前请先填回或取消。
        </p>
        <el-alert
          v-if="sectionConflict"
          type="warning"
          :closable="false"
          title="本栏内容在弹窗打开后有了新的 AI 结果或保存"
          data-d1="obs-section-conflict"
        >
          再次点击“仍然填回”会用弹窗内容覆盖当前本栏；取消则保持当前草稿不变。
        </el-alert>
        <el-alert
          v-if="sectionNotice"
          type="warning"
          :closable="false"
          :title="sectionNotice"
          data-d1="obs-section-notice"
        />

        <div v-if="sectionModal.key === 'basic'" class="grid" data-d1="obs-section-basic">
          <label>
            观察日期
            <el-date-picker
              v-model="sectionModal.form.observation_date"
              type="date"
              value-format="YYYY-MM-DD"
              :clearable="true"
              :disabled="editDisabled"
              data-d1="obs-date"
            />
          </label>
          <label>
            起始时间
            <el-time-picker
              v-model="sectionModal.form.start_time"
              format="HH:mm"
              value-format="HH:mm"
              :clearable="true"
              :disabled="editDisabled"
              data-d1="obs-start"
            />
          </label>
          <label>
            结束时间
            <el-time-picker
              v-model="sectionModal.form.end_time"
              format="HH:mm"
              value-format="HH:mm"
              :clearable="true"
              :disabled="editDisabled"
              data-d1="obs-end"
            />
          </label>
          <label>
            园所
            <el-input v-model="sectionModal.form.school_name" :disabled="typingDisabled" data-d1="obs-school" />
          </label>
          <label>
            班级
            <el-input v-model="sectionModal.form.class_name" :disabled="typingDisabled" data-d1="obs-class" />
          </label>
          <label>
            观察者
            <el-input v-model="sectionModal.form.observer_name" :disabled="typingDisabled" data-d1="obs-observer" />
          </label>
          <label>
            成人数目
            <el-input v-model="sectionModal.form.adult_count" :disabled="typingDisabled" data-d1="obs-adults" />
          </label>
          <label>
            儿童数目（参与总人数）
            <el-input v-model="sectionModal.form.child_count" :disabled="typingDisabled" data-d1="obs-children" />
          </label>
          <label>
            统一观察年龄
            <el-input v-model="sectionModal.form.age_years" :disabled="typingDisabled" data-d1="obs-age" />
          </label>
          <el-alert
            v-if="sectionBasicMissing.length"
            type="info"
            :closable="false"
            title="资料未完整（不阻止保存或手写）"
            data-d1="obs-section-basic-missing"
          >
            {{ sectionBasicMissing.map(field => BASIC_FIELD_LABELS[field]).join('、') }}
          </el-alert>
          <el-alert
            v-for="warning in sectionContradictions"
            :key="warning"
            type="warning"
            :closable="false"
            :title="warning"
            data-d1="obs-section-contradiction"
          />
        </div>

        <div v-else-if="sectionModal.key === 'subjects'" data-d1="obs-section-subjects">
          <span class="label">重点观察幼儿（按顺序）</span>
          <div class="subject-row">
            <el-input
              v-for="(name, index) in sectionModal.form.subjects"
              :key="index"
              v-model="sectionModal.form.subjects[index]"
              class="subject-name"
              :disabled="typingDisabled"
              :data-d1="`obs-subject-${index}`"
            />
            <el-button size="small" :disabled="editDisabled" data-d1="obs-add-subject" @click="addSectionSubject">
              添加幼儿
            </el-button>
          </div>
          <div v-if="sectionModal.form.subjects.length" class="subject-remove">
            <el-button
              v-for="(name, index) in sectionModal.form.subjects"
              :key="`remove-${index}`"
              size="small"
              text
              :disabled="editDisabled"
              @click="removeSectionSubject(index)"
            >
              移除第 {{ index + 1 }} 位
            </el-button>
          </div>
          <label class="full">
            观察环境
            <el-input v-model="sectionModal.form.environment" :disabled="typingDisabled" data-d1="obs-environment" />
          </label>
        </div>

        <div v-else-if="sectionModal.key === 'body'" data-d1="obs-section-body">
          <label class="full">
            观察目标
            <el-input
              v-model="sectionModal.form.observation_goal"
              type="textarea"
              :rows="2"
              :disabled="typingDisabled"
              data-d1="obs-goal"
            />
          </label>
          <label class="full">
            观察记录
            <el-input
              v-model="sectionModal.form.observation_process"
              type="textarea"
              :rows="5"
              :disabled="typingDisabled"
              data-d1="obs-process"
            />
          </label>
        </div>

        <div v-else-if="sectionModal.key === 'evaluation'" class="evaluation" data-d1="obs-section-evaluation">
          <label v-for="key in EVALUATION_KEYS" :key="key" class="full">
            {{ EVALUATION_LABELS[key] }}
            <el-input
              v-model="sectionModal.form.analysis_evaluation[key]"
              type="textarea"
              :rows="2"
              :disabled="typingDisabled"
              :data-d1="`obs-eval-${key}`"
            />
          </label>
        </div>

        <div v-else-if="sectionModal.key === 'support'" data-d1="obs-section-support">
          <label class="full">
            支持策略
            <el-input
              v-model="sectionModal.form.support_strategy"
              type="textarea"
              :rows="3"
              :disabled="typingDisabled"
              data-d1="obs-support"
            />
          </label>
        </div>

        <p class="muted">填回只更新当前草稿；保存、候选采用和历史恢复仍按原来的操作。</p>
      </template>
      </div>
      <template #footer>
        <el-button data-d1="obs-section-cancel" @click="cancelSectionEditor">取消</el-button>
        <el-button
          type="primary"
          data-d1="obs-section-apply"
          :loading="sectionApplying"
          :disabled="props.frozen || editDisabled || sectionApplying"
          @click="applySectionEditor"
        >
          {{ sectionConflict ? '仍然填回' : '填回草稿' }}
        </el-button>
      </template>
    </el-dialog>

    <el-dialog
      v-if="photoDialogOpen"
      v-model="photoDialogOpen"
      title="管理观察照片"
      width="760px"
      :close-on-click-modal="!uploadBusy && !photoBusy"
      :close-on-press-escape="!uploadBusy && !photoBusy"
      :show-close="!uploadBusy && !photoBusy"
      data-d1="obs-photos-dialog"
    >
      <p class="muted">照片属于当前记录；导入、说明、前移/后移和移除会立即保存，未确认的回执仍由页面顶部提示核对。</p>
      <div
        ref="photoSection"
        class="photo-panel"
        data-d1="obs-photos"
        tabindex="-1"
        @dragenter="onPhotoDragEnter"
        @dragover="onPhotoDragOver"
        @dragleave="onPhotoDragLeave"
        @drop="onPhotoDrop"
      >
        <div v-if="photoDragActive" class="photo-drop-hint" data-d1="obs-photo-drop-hint">
          松开以添加图片（仅支持 JPG/PNG/WebP/GIF/BMP）
        </div>
        <div class="photo-actions">
          <input
            ref="fileInput"
            type="file"
            accept="image/jpeg,image/png,image/webp,image/gif,image/bmp"
            multiple
            hidden
            data-d1="obs-file"
            @change="onFilesPicked"
          />
          <el-button size="small" :loading="uploadBusy" :disabled="editDisabled" data-d1="obs-add-photo" @click="fileInput?.click()">
            添加照片
          </el-button>
          <span class="muted">共 {{ photos.length }} 张；当前显示第 {{ photoChunk + 1 }}/{{ Math.max(photoChunks.length, 1) }} 组</span>
          <span class="muted">也可将图片文件拖到本栏</span>
          <el-button size="small" :disabled="photoChunk <= 0" @click="changePhotoChunk(-1)">上一组</el-button>
          <el-button size="small" :disabled="photoChunk + 1 >= photoChunks.length" @click="changePhotoChunk(1)">下一组</el-button>
        </div>
        <p class="muted" data-d1="obs-photo-order">
          照片顺序：{{ photos.length ? photos.map((_, index) => `照片 ${index + 1}`).join(' → ') : '尚无照片' }}。
          说明和前后顺序会立即保存到当前草稿。
        </p>
        <el-empty v-if="!photos.length" description="还没有照片；无图也可以手写保存" />
        <div v-else class="photo-grid">
          <div v-for="(photo, index) in visiblePhotos" :key="photo.asset_id" class="photo-item">
            <span class="photo-index">照片 {{ photoChunk * 8 + index + 1 }}</span>
            <img
              v-if="photoUrls[photo.asset_id]"
              :src="photoUrls[photo.asset_id]"
              :alt="photo.caption || '观察照片'"
              class="photo-img"
              @error="onPhotoError(photo.asset_id)"
            />
            <div v-else-if="photoFailures[photo.asset_id]" class="photo-placeholder">
              {{ photoFailures[photo.asset_id] }}
              <el-button size="small" text @click="retryPhoto(photo.asset_id)">重试</el-button>
            </div>
            <div v-else class="photo-placeholder">加载中…</div>
            <el-input
              v-model="photo.caption"
              size="small"
              placeholder="简短说明（可选，默认不印入 Word）"
              :disabled="editDisabled"
              @input="onUserInput"
              @change="saveCaption(photo)"
            />
            <div class="photo-tools">
              <el-button size="small" text :disabled="editDisabled || photoChunk * 8 + index === 0" @click="movePhoto(index, -1)">前移</el-button>
              <el-button size="small" text :disabled="editDisabled || photoChunk * 8 + index === photos.length - 1" @click="movePhoto(index, 1)">后移</el-button>
              <el-button size="small" text type="danger" :disabled="editDisabled" @click="removePhoto(photo)">移除</el-button>
            </div>
          </div>
        </div>
        <p v-if="photoLoadError" class="muted">{{ photoLoadError }}</p>
      </div>
      <template #footer>
        <el-button data-d1="obs-photos-done" :disabled="uploadBusy || photoBusy" @click="closePhotoManager">
          完成
        </el-button>
      </template>
    </el-dialog>

    <el-dialog
      v-model="termDialog.visible"
      title="选择学期归属"
      width="460px"
      :close-on-click-modal="false"
      :close-on-press-escape="false"
      :show-close="false"
      data-d1="obs-term-dialog"
    >
      <p>请明确选择本份记录的学期归属；不会自动迁移原记录。</p>
      <el-radio-group v-model="termDialog.choice" class="term-choices">
        <el-radio
          v-if="current?.payload?.term_id"
          value="keep_current"
          data-d1="obs-term-keep"
        >
          保留当前归属（{{ termLabel }}）
        </el-radio>
        <el-radio
          v-for="option in termDialog.options"
          :key="option.id"
          :value="`assign:${option.id}`"
          :data-d1="`obs-term-${option.id}`"
        >
          归属到 {{ option.name }}（{{ option.start_date }} ~ {{ option.end_date }}）
        </el-radio>
        <el-radio value="unassigned" data-d1="obs-term-unassigned">设为未归属学期</el-radio>
      </el-radio-group>
      <template #footer>
        <el-button data-d1="obs-term-cancel" @click="cancelTerm">取消</el-button>
        <el-button type="primary" data-d1="obs-term-confirm" @click="chooseTerm">
          确认并继续保存
        </el-button>
      </template>
    </el-dialog>

    <el-dialog
      v-model="historyOpen"
      title="任务"
      width="820px"
      :before-close="closeHistory"
      :close-on-click-modal="!restoreLocked"
      :close-on-press-escape="!restoreLocked"
      data-d1="obs-history"
    >
      <section class="dialog-tasks" data-d1="obs-tasks">
        <header class="dialog-tasks-head">
          <h3>AI 任务</h3>
          <el-button
            size="small"
            :disabled="editDisabled || aiTaskListLoading"
            data-d1="obs-tasks-refresh"
            @click="loadAiTaskList"
          >
            刷新
          </el-button>
        </header>
        <p class="muted">当前记录的 AI 任务（只读），可查看阶段与供应商思考过程。正常成功按当前草稿状态自动填入；生成、重试和异常核对在正文旁“生成与操作”。</p>
        <el-alert
          v-if="aiTaskListError"
          type="error"
          :closable="false"
          :title="aiTaskListError"
          data-d1="obs-tasks-error"
        />
        <p v-if="aiTaskListLoading" class="muted" data-d1="obs-tasks-loading">正在读取 AI 任务…</p>
        <div v-else-if="aiTaskRows.length" class="dialog-task-rows" data-d1="obs-task-rows">
          <div
            v-for="task in aiTaskRows"
            :key="task.id"
            class="dialog-task-row"
            :data-d1="`obs-task-${task.id}`"
          >
            <div class="dialog-task-main">
              <strong>{{ taskTypeLabel(task.task_type) }}</strong>
              <span :data-status="task.status">{{ taskStatusLabel(task.status) }}</span>
              <span class="muted">{{ (task.created_at ?? '').replace('T', ' ').slice(0, 19) }}</span>
            </div>
            <div
              v-if="taskRowProgress(task.id)"
              class="dialog-task-progress"
              :data-d1="`obs-task-progress-${task.id}`"
            >
              <p class="muted" :data-d1="`obs-task-progress-phase-${task.id}`">
                阶段：{{ taskRowProgressPhase(task) || taskStatusLabel(task.status) }}
                <template v-if="taskRowProgress(task.id)?.progress?.attempt_no != null">
                  · 第 {{ taskRowProgress(task.id)?.progress?.attempt_no }} 次尝试
                </template>
              </p>
              <pre
                v-if="taskRowProgressReasoning(task.id)"
                class="dialog-task-reasoning"
                :data-d1="`obs-task-reasoning-${task.id}`"
              >{{ taskRowProgressReasoning(task.id) }}</pre>
              <p
                v-else
                class="muted"
                :data-d1="`obs-task-reasoning-empty-${task.id}`"
              >
                {{ taskRowProgressEmptyText(task) }}
              </p>
              <p
                v-if="taskRowProgress(task.id)?.progress?.truncated"
                class="muted dialog-task-reasoning-note"
                :data-d1="`obs-task-reasoning-truncated-${task.id}`"
              >
                内容过长，已截断：仅显示供应商最近返回的部分。
              </p>
              <p
                v-if="taskRowProgress(task.id)?.error === 'progress_error'"
                class="muted dialog-task-reasoning-note"
                :data-d1="`obs-task-reasoning-error-${task.id}`"
              >
                读取思考过程失败：{{ taskRowProgressReasoning(task.id) ? '显示上次已读取的内容。' : '暂无可显示内容。' }}
              </p>
            </div>
            <p
              v-else-if="taskRowProgressIsBoundedOut(task.id)"
              class="muted dialog-task-progress"
              :data-d1="`obs-task-progress-limited-${task.id}`"
            >
              历史任务较多：仅在打开任务时读取最近 {{ AI_TASK_PROGRESS_ROW_LIMIT }} 条任务的思考过程。
            </p>
            <p
              v-else
              class="muted dialog-task-progress"
              :data-d1="`obs-task-progress-loading-${task.id}`"
            >
              正在读取供应商思考过程…
            </p>
          </div>
        </div>
        <p v-else-if="!aiTaskListError" class="muted" data-d1="obs-tasks-empty">暂无 AI 任务记录。</p>
      </section>
      <header class="dialog-versions-head" data-d1="obs-versions-head">
        <h3>版本历史</h3>
        <p class="muted">选择版本查看当时实际保存的内容；如需恢复会先预览并生成新版本。</p>
      </header>
      <div class="history">
        <div class="history-list">
          <el-empty v-if="!historyItems.length" description="暂无历史版本" />
          <div
            v-for="item in historyItems"
            :key="item.version"
            class="history-item"
            :class="{ current: item.is_current, locked: restoreLocked }"
            :data-d1="`obs-history-${item.version}`"
            @click="selectHistory(item.version)"
          >
            <strong>v{{ item.version }}</strong>
            <span class="muted">{{ item.source_kind }}</span>
            <span class="muted">{{ item.created_at.replace('T', ' ').slice(0, 19) }}</span>
          </div>
        </div>
        <div class="history-detail">
          <el-empty v-if="!historyDetail" description="选择左侧版本查看" />
          <template v-else>
            <p class="muted">
              v{{ historyDetail.version }} · {{ historyDetail.source_kind }} ·
              {{ historyDetail.created_at.replace('T', ' ').slice(0, 19) }}
            </p>
            <div class="history-meta" data-d1="obs-history-meta">
              <p>
                类型：{{ RECORD_TYPE_LABELS[historyDetail.payload.record_type] }} ·
                日期：{{ historyDetail.payload.observation_date || '无日期' }} ·
                时间：{{ historyDetail.payload.start_time || '—' }}–{{ historyDetail.payload.end_time || '—' }} ·
                学期：{{ historyDetail.payload.term_id ? (props.context.terms.find(t => t.id === historyDetail!.payload.term_id)?.name || '学期已移除') : '未归属' }}
              </p>
              <p>
                园所：{{ historyDetail.payload.school_name || '—' }} ·
                班级：{{ historyDetail.payload.class_name || '—' }} ·
                观察者：{{ historyDetail.payload.observer_name || '—' }}
              </p>
              <p>
                成人数目：{{ historyDetail.payload.adult_count ?? '—' }} ·
                儿童数目：{{ historyDetail.payload.child_count ?? '—' }} ·
                统一年龄：{{ historyDetail.payload.age_years ?? '—' }}岁 ·
                环境：{{ historyDetail.payload.environment || '—' }}
              </p>
              <p>
                重点幼儿：{{ historyDetail.payload.subjects.length ? historyDetail.payload.subjects.map(item => item.name).join('、') : '（未填写）' }}
              </p>
            </div>
            <div class="history-body" data-d1="obs-history-body">
              <strong>观察目标</strong>
              <pre class="history-text">{{ historyDetail.payload.observation_goal || '（空）' }}</pre>
              <strong>观察记录</strong>
              <pre class="history-text">{{ historyDetail.payload.observation_process || '（空）' }}</pre>
              <strong>评价分析</strong>
              <pre class="history-text">{{ EVALUATION_KEYS.map(key => `${EVALUATION_LABELS[key]}：${historyDetail!.payload.analysis_evaluation[key] || '（空）'}`).join('\n') }}</pre>
              <strong>支持策略</strong>
              <pre class="history-text">{{ historyDetail.payload.support_strategy || '（空）' }}</pre>
            </div>
            <div class="history-photos" data-d1="obs-history-photos">
              <p class="muted">
                本版照片：{{ historyDetail.photos.length }} 张（按本版顺序与说明）
              </p>
              <div
                v-for="photo in historyDetail.photos.slice(historyPhotoChunk * 8, historyPhotoChunk * 8 + 8)"
                :key="photo.asset_id"
                class="history-photo"
              >
                <img
                  v-if="historyPhotoUrls[photo.asset_id]"
                  :src="historyPhotoUrls[photo.asset_id]"
                  :alt="photo.caption || '历史照片'"
                />
                <span v-else-if="historyPhotoFailures[photo.asset_id]" class="muted">
                  {{ historyPhotoFailures[photo.asset_id] }}
                  <el-button size="small" text @click="retryHistoryPhoto(photo.asset_id)">重试</el-button>
                </span>
                <span v-else class="muted">加载中…</span>
                <span class="muted">
                  {{ photo.sort_order + 1 }}. {{ photo.caption || '（无说明）' }}
                </span>
              </div>
              <div class="restore-controls">
                <el-button
                  size="small"
                  :disabled="historyPhotoChunk <= 0"
                  @click="changeHistoryPhotoChunk(-1)"
                >
                  上一组照片
                </el-button>
                <el-button
                  size="small"
                  :disabled="historyPhotoChunk + 1 >= Math.ceil(historyDetail.photos.length / 8)"
                  @click="changeHistoryPhotoChunk(1)"
                >
                  下一组照片
                </el-button>
              </div>
            </div>
            <div class="restore-controls">
              <el-checkbox
                v-model="restoreUseCurrentTermName"
                :disabled="restoreLocked || editDisabled || !restoreCanReissueTermName"
                data-d1="obs-restore-reissue-term-name"
              >
                另存为当前学期名版本（保留历史版本）
              </el-checkbox>
              <el-select
                v-model="restoreTermDecision"
                size="small"
                data-d1="obs-restore-term"
                :disabled="restoreLocked || restoreUseCurrentTermName"
              >
                <el-option label="沿用历史学期归属" value="keep_history" />
                <el-option label="保留当前学期归属" value="keep_current" />
                <el-option label="设为未归属" value="unassigned" />
                <el-option label="归属到已有学期" value="assign_selected" />
              </el-select>
              <el-select
                v-if="restoreTermDecision === 'assign_selected'"
                v-model="restoreTermId"
                size="small"
                placeholder="选择学期"
                :disabled="restoreLocked"
                data-d1="obs-restore-term-id"
              >
                <el-option
                  v-for="term in props.context.terms"
                  :key="term.id"
                  :label="term.name"
                  :value="term.id"
                />
              </el-select>
              <el-button
                size="small"
                :loading="restoreBusy"
                :disabled="restoreLocked || editDisabled"
                data-d1="obs-restore-preview"
                @click="previewRestore"
              >
                预览恢复
              </el-button>
            </div>
            <el-alert
              v-if="restoreNotice"
              type="warning"
              :closable="false"
              :title="restoreNotice"
            />
            <div v-if="restorePreview" class="restore-preview" data-d1="obs-restore-preview-box">
              <p>
                来源 v{{ restorePreview.source_version }} · 历史学期
                {{ restorePreview.source_term_name ?? restoreHistoryTermName }} →
                目标学期
                {{ restorePreview.target_term_name ?? (restoreUseCurrentTermName ? restoreTargetTermName : (restorePreview.effective_term_id || '未归属')) }}
                · {{ restorePreview.photos.length }} 张照片
              </p>
              <p v-if="restoreUseCurrentTermName" data-d1="obs-restore-reissue-summary">
                将从历史 v{{ restorePreview.source_version }} 另存为当前学期名版本「{{ restorePreview.target_term_name ?? restoreTargetTermName }}」；
                历史版本和当前已存草稿保持，不会删除或覆盖原历史。
              </p>
              <p v-if="restorePreview.warnings.length" class="muted">
                {{ restorePreview.warnings.join('；') }}
              </p>
              <el-button
                size="small"
                type="primary"
                :loading="restoreBusy"
                :disabled="restoreLocked || editDisabled"
                data-d1="obs-restore-confirm"
                @click="confirmRestore"
              >
                确认恢复为新版本
              </el-button>
              <el-button size="small" @click="reconcileRestore">查询恢复回执</el-button>
            </div>
          </template>
        </div>
      </div>
    </el-dialog>
  </div>
</template>

<style scoped>
.obs-editor { padding: 1.25rem; color: var(--kgm-text); }
.section-jumps {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 16px;
  padding: 0.7rem 0.9rem;
  border: 1px solid var(--kgm-border);
  border-radius: 12px;
  background: var(--kgm-surface);
}
.section-jumps-label {
  color: var(--kgm-muted);
  font-size: 0.85rem;
  font-weight: 600;
}
.section-jumps :deep(.el-button + .el-button) { margin-left: 0; }
.section-jump { min-height: 36px; }
.section-jump-badge {
  margin-left: 4px;
  color: var(--kgm-muted);
  font-size: 0.78rem;
}
.section-jumps.obs-sections-in-rail {
  flex-direction: column;
  align-items: stretch;
  margin-top: 0;
  padding: 0.6rem;
}
.section-jumps.obs-sections-in-rail :deep(.el-button) {
  width: 100%;
  margin-left: 0;
  justify-content: flex-start;
  text-align: left;
}
.section-jumps.obs-sections-in-rail .section-jump-badge {
  margin-left: auto;
}
.section-jumps.obs-sections-in-rail .muted {
  font-size: 0.75rem;
}
.obs-detail {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 280px;
  gap: 20px;
  align-items: start;
  margin-top: 16px;
}
.read-click-edit { cursor: text; border-radius: 4px; }
.read-click-edit:hover,
.read-click-edit:focus-visible { outline: 1px solid var(--kgm-accent); outline-offset: 2px; }
.read-sheet {
  min-width: 0;
  container-type: inline-size;
  border: 1px solid var(--kgm-border);
  border-radius: 12px;
  background: var(--kgm-surface);
  overflow: hidden;
}
.sheet-title {
  padding: 1rem 1.2rem;
  text-align: center;
  border-bottom: 1px solid var(--kgm-border);
}
.sheet-title h2 { margin: 0.1rem 0; overflow-wrap: anywhere; }
.sheet-row {
  display: grid;
  grid-template-columns: 150px minmax(0, 1fr) 4.5rem;
  gap: 14px;
  align-items: start;
  padding: 0.85rem 1rem;
  border-top: 1px solid var(--kgm-border);
}
.sheet-row:first-of-type { border-top: 0; }
.sheet-label {
  color: var(--kgm-muted);
  font-weight: 600;
  font-size: 0.9rem;
  padding-top: 0.1rem;
  overflow-wrap: anywhere;
}
.sheet-body { min-width: 0; }
.sheet-edit { display: flex; justify-content: flex-end; }
.sheet-edit .el-button { min-height: 36px; }
.read-lines { display: flex; flex-direction: column; gap: 0.35rem; }
.read-line {
  display: grid;
  grid-template-columns: 8.5rem minmax(0, 1fr);
  gap: 12px;
  align-items: start;
}
.read-label { color: var(--kgm-muted); font-size: 0.85rem; }
.read-text {
  margin: 0;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  word-break: break-word;
  line-height: 1.55;
}
.read-text-scroll {
  max-height: 16rem;
  overflow-y: auto;
  overscroll-behavior: contain;
  scrollbar-gutter: stable;
  padding-right: 4px;
}
.term-row { align-items: center; }
.photo-row { align-items: start; }
.photo-panel {
  min-width: 0;
  border: 1px dashed transparent;
  border-radius: 8px;
  padding: 2px;
}
.photo-panel:focus-visible { outline: 2px solid var(--kgm-focus); outline-offset: 2px; }
.photo-index { color: var(--kgm-muted); font-size: 0.78rem; }
.ops-rail {
  position: sticky;
  top: 1rem;
  min-width: 0;
  max-height: calc(100vh - 2rem);
  overflow: auto;
}
.rail-card {
  border: 1px solid var(--kgm-border);
  border-radius: 12px;
  background: var(--kgm-surface);
  padding: 1rem;
}
.rail-head h3 { margin: 0.1rem 0; }
.rail-head p { margin: 0.2rem 0 0.8rem; }
.rail-actions { display: flex; flex-direction: column; gap: 10px; }
.rail-actions :deep(.el-button + .el-button) { margin-left: 0; }
.rail-actions :deep(.el-button) { width: 100%; }
.rail-action { width: 100%; min-height: 42px; justify-content: center; }
.rail-alert { margin-top: 12px; }
.rail-candidates { margin-top: 12px; display: flex; flex-direction: column; gap: 8px; }
.rail-subtitle { margin: 0; font-weight: 600; }
.rail-candidates :deep(.el-select) { width: 100%; }
.rail-candidate-failure { padding-top: 8px; border-top: 1px solid var(--kgm-border); }
.candidate-failure-actions { display: flex; gap: 8px; flex-wrap: wrap; }
.review-confirm {
  display: flex;
  align-items: flex-start;
  gap: 0.45rem;
  margin: 0.5rem 0 0.75rem;
  cursor: pointer;
}
.review-confirm input { margin-top: 0.2rem; }
.candidate-audit {
  grid-column: 1;
  min-width: 0;
  margin-top: 20px;
  padding: 1rem 1.1rem;
  border: 1px solid var(--kgm-border);
  border-radius: 12px;
  background: var(--kgm-surface);
}
@container (max-width: 680px) {
  .sheet-row {
    grid-template-columns: minmax(0, 1fr) auto;
    grid-template-areas:
      "label edit"
      "body body";
    gap: 6px 10px;
    padding: 0.75rem 0.9rem;
  }
  .sheet-label { grid-area: label; }
  .sheet-edit {
    grid-area: edit;
    justify-content: flex-end;
    align-self: start;
  }
  .sheet-body { grid-area: body; }
  .read-line {
    grid-template-columns: minmax(0, 1fr);
    gap: 2px;
  }
  .read-label { font-weight: 600; }
}
@media (max-width: 1050px) {
  .obs-detail { grid-template-columns: minmax(0, 1fr); }
  .ops-rail { position: static; max-height: none; }
}
@media (max-width: 720px) {
  .obs-editor { padding: 1rem; }
}
.toolbar {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 12px;
  flex-wrap: wrap;
}
.kicker { margin: 0 0 0.15rem; color: var(--kgm-muted); font-size: 0.8rem; }
.record-headline h2 { margin: 0.1rem 0; overflow-wrap: anywhere; }
.record-headline p { margin: 0.2rem 0 0; }
.actions {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}
.block {
  margin-top: 16px;
}
.grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(220px, 1fr));
  gap: 12px;
}
label {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 0.85rem;
  color: var(--kgm-text);
}
label.full {
  margin-top: 12px;
}
.subjects {
  margin-top: 12px;
}
.label {
  font-size: 0.85rem;
  color: var(--kgm-text);
}
.subject-row {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  margin-top: 6px;
}
.subject-name {
  width: 160px;
}
.subject-remove {
  margin-top: 4px;
}
.evaluation {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(280px, 1fr));
  gap: 8px;
}
.photo-actions {
  display: flex;
  gap: 12px;
  align-items: center;
  flex-wrap: wrap;
}
.photo-drop-active {
  outline: 2px dashed var(--kgm-accent);
  outline-offset: 2px;
}
.photo-drop-hint {
  margin-bottom: 8px;
  padding: 8px 10px;
  border-radius: 4px;
  color: var(--kgm-text);
  background: var(--kgm-bg);
  border: 1px dashed var(--kgm-accent);
}
.photo-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(220px, 1fr));
  gap: 12px;
  margin-top: 12px;
}
.photo-item {
  border: 1px solid var(--kgm-border);
  border-radius: 4px;
  padding: 8px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.photo-img {
  width: 100%;
  height: 140px;
  object-fit: contain;
  background: var(--kgm-bg);
}
.photo-placeholder {
  height: 140px;
  display: flex;
  align-items: center;
  justify-content: center;
  color: var(--kgm-muted);
  background: var(--kgm-bg);
  font-size: 0.8rem;
}
.photo-tools {
  display: flex;
  justify-content: space-between;
}
.ai-actions {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}
.targets {
  display: flex;
  gap: 12px;
  flex-wrap: wrap;
  margin: 8px 0;
}
.candidate-block pre {
  white-space: pre-wrap;
  word-break: break-word;
  background: var(--kgm-bg);
  padding: 8px;
  border-radius: 4px;
  font-family: inherit;
  font-size: 0.85rem;
}
.candidate-eval {
  display: block;
  margin: 6px 0;
}
.candidate-eval > span {
  display: block;
  margin-bottom: 2px;
  font-size: 0.8rem;
  color: var(--kgm-muted);
}
.candidate-actions {
  display: flex;
  gap: 8px;
  margin-top: 8px;
  flex-wrap: wrap;
}
.candidate-regenerate {
  margin-top: 14px;
  padding-top: 10px;
  border-top: 1px dashed var(--kgm-border);
}
.preview {
  margin-top: 12px;
}
.dialog-tasks {
  margin-bottom: 12px;
  padding-bottom: 10px;
  border-bottom: 1px dashed var(--kgm-border);
}
.dialog-tasks-head,
.dialog-versions-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
}
.dialog-versions-head {
  margin-bottom: 6px;
}
.dialog-tasks-head h3,
.dialog-versions-head h3 {
  margin: 0.2rem 0;
  font-size: 1rem;
}
.dialog-tasks .muted,
.dialog-versions-head .muted {
  margin: 0.15rem 0;
}
.dialog-task-rows {
  max-height: 168px;
  overflow: auto;
}
.dialog-task-row {
  display: block;
  margin: 0.35rem 0;
  font-size: 0.85rem;
}
.dialog-task-main {
  display: flex;
  align-items: baseline;
  gap: 10px;
  flex-wrap: wrap;
}
.dialog-task-progress {
  margin: 2px 0 0 10px;
}
.dialog-task-progress p {
  margin: 0.1rem 0;
}
.dialog-task-reasoning {
  max-height: 96px;
  margin: 4px 0 0;
  padding: 6px 8px;
  overflow: auto;
  border: 1px solid var(--kgm-border);
  border-radius: 4px;
  background: var(--kgm-surface);
  font-family: inherit;
  font-size: 0.8rem;
  line-height: 1.45;
  white-space: pre-wrap;
  word-break: break-word;
}
.dialog-task-reasoning-note {
  margin-top: 2px !important;
}
.dialog-task-row [data-status='succeeded'] {
  color: var(--kgm-success);
}
.dialog-task-row [data-status='failed'],
.dialog-task-row [data-status='outcome_unknown'],
.dialog-task-row [data-status='paused'] {
  color: var(--kgm-warning);
}
.history {
  display: grid;
  grid-template-columns: 220px 1fr;
  gap: 16px;
}
.history-list {
  max-height: 480px;
  overflow: auto;
  border-right: 1px solid var(--kgm-border);
}
.history-item {
  padding: 8px;
  border-radius: 4px;
  cursor: pointer;
  display: flex;
  flex-direction: column;
  gap: 2px;
  font-size: 0.85rem;
}
.history-item:hover {
  background: var(--kgm-bg);
}
.history-item.current {
  background: color-mix(in srgb, var(--kgm-accent) 12%, var(--kgm-surface));
}
.history-item.locked {
  cursor: default;
  opacity: 0.65;
}
.history-text {
  white-space: pre-wrap;
  word-break: break-word;
  font-family: inherit;
  font-size: 0.85rem;
  max-height: 220px;
  overflow: auto;
  background: var(--kgm-bg);
  padding: 8px;
}
.history-meta p {
  margin: 4px 0;
  font-size: 0.85rem;
}
.history-photos {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: flex-end;
  margin-top: 8px;
}
.history-photo {
  display: flex;
  flex-direction: column;
  gap: 4px;
  width: 120px;
  font-size: 0.75rem;
}
.history-photo img {
  width: 120px;
  height: 90px;
  object-fit: contain;
  background: var(--kgm-bg);
}
.restore-controls {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  margin: 8px 0;
}
.term-choices {
  display: flex;
  flex-direction: column;
  gap: 8px;
  align-items: flex-start;
}
</style>
