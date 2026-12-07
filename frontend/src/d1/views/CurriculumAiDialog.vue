<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  applyCurriculumAiPatch,
  buildCurriculumAiEditBody,
  buildCurriculumAiReviewBody,
  buildCurriculumAiSplitBody,
  captureCurriculumAiSnapshot,
  createCurriculumAiTask,
  curriculumAiCandidateAdoptable,
  curriculumAiDocumentChanged,
  curriculumAiPatchPreview,
  curriculumAiResolutionsComplete,
  curriculumAiSnapshotEquals,
  curriculumAiTaskIsLive,
  curriculumAiTaskMessage,
  curriculumErrorMessage,
  curriculumFieldLabel,
  getCurriculumAiTask,
  getCurriculumAiTaskProgress,
  listCurriculumAiTasks,
  isCurriculumAiIndeterminateError,
  newCurriculumRecordId,
  validateCurriculumSelection,
  type CurriculumAiAdoptMode,
  type CurriculumAiAdoptPayload,
  type CurriculumAiCandidate,
  type CurriculumAiCreateBody,
  type CurriculumAiKind,
  type CurriculumAiQuestion,
  type CurriculumAiResolution,
  type CurriculumAiSection,
  type CurriculumAiSelection,
  type CurriculumAiSnapshot,
  type CurriculumAiTask,
  type CurriculumContent,
  type CurriculumDocument,
} from '../curriculum'
import type { AiTaskProgress } from '../types'
import AiInlineProgress, { type AiInlineItem } from '../ai-inline-progress.vue'

const props = defineProps<{
  open: boolean
  recordId: string
  mode: 'review' | 'edit'
  version: number
  content: CurriculumContent
  document: CurriculumDocument | null
  profileEpoch: number
  defaultAgeGroup?: string
  selection?: CurriculumAiSelection | null
  disabled?: boolean
}>()

const emit = defineEmits<{
  (e: 'update:open', value: boolean): void
  (e: 'busy', value: boolean): void
  (e: 'adopt', payload: CurriculumAiAdoptPayload): void
}>()

const ageGroup = ref('')
const opinion = ref('')
const instruction = ref('')
const stage = ref<'config' | 'questions' | 'candidate'>('config')
const submitting = ref(false)
const polling = ref(false)
const errorText = ref('')
const infoText = ref('')
const splitTask = ref<CurriculumAiTask | null>(null)
const splitTaskId = ref('')
const splitCandidate = ref<CurriculumAiCandidate | null>(null)
const questions = ref<CurriculumAiQuestion[]>([])
const resolutions = ref<Record<string, CurriculumAiSection | ''>>({})
const confirmedQuestions = ref<Record<string, boolean>>({})
const task = ref<CurriculumAiTask | null>(null)
const candidate = ref<CurriculumAiCandidate | null>(null)
const candidateSnapshot = ref<CurriculumAiSnapshot | null>(null)
const pendingSubmit = ref<{
  requestId: string
  body: CurriculumAiCreateBody
  kind: CurriculumAiKind
  label: string
} | null>(null)
const lastTaskId = ref('')
const lastKind = ref<CurriculumAiKind>('split')
/** Only a task accepted by this mounted dialog may auto-apply its candidate. */
const autoAdoptTaskId = ref('')
/** Display-only progress for the exact accepted execution/attempt. */
const progress = ref<AiTaskProgress | null>(null)
const progressReceivedAt = ref(0)
const progressNow = ref(Date.now())
const minimized = ref(false)
const resumeWithoutReset = ref(false)
const inlineDismissed = ref(false)
const retryingInline = ref(false)
const lastSubmission = ref<{
  body: CurriculumAiCreateBody
  kind: CurriculumAiKind
  label: string
} | null>(null)
let progressSeq = 0
let progressFetching = false
let progressTimer: ReturnType<typeof setInterval> | null = null
let operationSeq = 0
let pollTimer: ReturnType<typeof setTimeout> | null = null
let unmounted = false

const PROGRESS_LABELS: Record<string, string> = {
  waiting: '等待服务响应',
  thinking: '正在思考',
  generating: '正在生成结果',
  validating: '正在校验结果',
  completed: '已收到结果',
  failed: '已失败',
  unknown: '结果不明',
  paused: '已暂停',
  cancelled: '已取消',
  retry_wait: '等待安全重试',
  unavailable: '暂无进度',
}

const progressVisible = computed(
  () =>
    !!task.value &&
    !!progress.value &&
    (curriculumAiTaskIsLive(task.value.status) ||
      progress.value.phase === 'completed' ||
      progress.value.phase === 'validating' ||
      progress.value.phase === 'failed' ||
      progress.value.phase === 'unknown' ||
      progress.value.phase === 'cancelled' ||
      progress.value.phase === 'paused' ||
      progress.value.phase === 'unavailable'),
)

const progressPhase = computed(() =>
  progress.value
    ? PROGRESS_LABELS[progress.value.phase] ?? '处理中'
    : '',
)

const progressElapsed = computed(() => {
  const value = progress.value
  if (!value) return 0
  const terminal =
    value.phase === 'completed' ||
    value.phase === 'failed' ||
    value.phase === 'unknown' ||
    value.phase === 'cancelled' ||
    value.phase === 'paused' ||
    value.phase === 'unavailable'
  const local = terminal
    ? 0
    : Math.max(0, progressNow.value - progressReceivedAt.value)
  return Math.max(0, Math.floor((value.elapsed_ms + local) / 1000))
})

/** Only the provider-returned displayable text; never inferred or fabricated. */
const progressReasoning = computed(() => {
  const value = progress.value
  if (!value) return ''
  const text = typeof value.reasoning === 'string' ? value.reasoning : ''
  const terminal =
    value.phase === 'unavailable' ||
    value.phase === 'completed' ||
    value.phase === 'failed' ||
    value.phase === 'unknown' ||
    value.phase === 'cancelled' ||
    value.phase === 'paused'
  // A retained last snapshot for this same execution may outlive the live
  // provider cache; anything else must come from a currently available read.
  if (!value.available && !terminal) return ''
  return text.trim() === '' ? '' : text
})

const progressReasoningUnavailable = computed(() => {
  const value = progress.value
  if (!value || progressReasoning.value !== '') return false
  // A synthetic pre-read "waiting" card is not a provider answer; only a real
  // snapshot (available) or an explicit/terminal phase states that no text exists.
  return (
    value.available ||
    value.phase === 'unavailable' ||
    value.phase === 'completed' ||
    value.phase === 'failed' ||
    value.phase === 'unknown' ||
    value.phase === 'cancelled' ||
    value.phase === 'paused'
  )
})

const progressReasoningTruncated = computed(
  () => progressReasoning.value !== '' && progress.value?.truncated === true,
)

const inlineItems = computed<AiInlineItem[]>(() => {
  if (!lastTaskId.value || inlineDismissed.value) return []
  const status = task.value?.status ?? (pendingSubmit.value ? 'pending' : '')
  if (!status) return []
  const actions: AiInlineItem['actions'] = []
  const preAttempt =
    status === 'pending' ||
    status === 'claimed' ||
    status === 'retry_wait'
  if (
    status === 'failed'
    || status === 'paused'
    || status === 'outcome_unknown'
  ) {
    actions.push({
      key: status === 'outcome_unknown' ? 'query' : 'retry',
      label: status === 'outcome_unknown' ? '核对任务' : '手动重试',
      kind: status === 'outcome_unknown' ? 'default' : 'danger',
    })
  }
  return [
    {
      key: 'curriculum-ai',
      title: `课程审议 · ${kindLabel(lastKind.value)}`,
      phase: progress.value?.phase ?? status,
      status,
      detail: task.value?.execution?.attempt_no
        ? `第 ${task.value.execution.attempt_no} 次尝试`
        : '',
      summary:
        status === 'retry_wait'
          ? '本次未生成候选，正在用同一输入自动重试；请勿重复提交。'
          : status === 'failed'
            ? `失败原因：${task.value ? curriculumAiTaskMessage(task.value) : '生成未完成'}；当前草稿与输入已保留。`
            : status === 'outcome_unknown'
              ? '无法确认供应商是否已处理；不会自动重发，请先核对任务。'
              : status === 'succeeded'
                ? '候选已生成；正常成功路径会自动带入当前草稿。若未带入，可在本页「AI 审议建议」重新打开核对，不会自动覆盖。'
                : '',
      reasoning: preAttempt ? undefined : progressReasoning.value || undefined,
      reasoningTruncated: preAttempt
        ? undefined
        : progressReasoningTruncated.value || undefined,
      reasoningUnavailable: preAttempt
        ? undefined
        : progressReasoningUnavailable.value || undefined,
      elapsedSeconds: progress.value ? progressElapsed.value : undefined,
      attemptNo: task.value?.execution?.attempt_no ?? null,
      actions,
      dismissible: !['pending', 'claimed', 'dispatching', 'retry_wait'].includes(status),
    },
  ]
})

async function retryInlineTask(): Promise<void> {
  const last = lastSubmission.value
  if (!last) {
    // A task restored from another mount has no local body; show its retained
    // stage/input instead of clearing it.
    resumeWithoutReset.value = true
    emit('update:open', true)
    return
  }
  // A definite failure is not an unknown submission: one explicit manual
  // retry may resend the retained input with a fresh request id. Questions,
  // resolutions and both-stage progress stay intact.
  retryingInline.value = true
  try {
    await submitTask(
      { ...last.body, request_id: newCurriculumRecordId() },
      last.kind,
      last.label,
    )
  } finally {
    retryingInline.value = false
  }
}

async function onInlineAction(_key: string, action: string): Promise<void> {
  if (action === 'retry') {
    await retryInlineTask()
    return
  }
  if (action === 'query') {
    resumeWithoutReset.value = true
    emit('update:open', true)
    await queryTask()
  }
}

function snapshotNow(): CurriculumAiSnapshot {
  return captureCurriculumAiSnapshot({
    recordId: props.recordId,
    version: props.version,
    content: props.content,
    document: props.document,
    profileEpoch: props.profileEpoch,
  })
}

function snapshotStillCurrent(snapshot: CurriculumAiSnapshot | null): boolean {
  if (!snapshot || unmounted) return false
  return curriculumAiSnapshotEquals(snapshot, snapshotNow())
}

const busy = computed(
  () =>
    submitting.value ||
    polling.value ||
    pendingSubmit.value !== null ||
    task.value?.status === 'outcome_unknown',
)
watch(busy, (value) => emit('busy', value), { immediate: true })

const canStart = computed(
  () =>
    !props.disabled &&
    !busy.value &&
    props.open &&
    (props.mode === 'edit'
      ? !!props.selection &&
        instruction.value.trim() !== '' &&
        validateCurriculumSelection(props.content, props.selection) === ''
      : props.content.lesson_original.trim() !== ''),
)

const allResolved = computed(() =>
  curriculumAiResolutionsComplete(questions.value, resolutionList()),
)

const allConfirmed = computed(() =>
  questions.value.every(
    (question) => confirmedQuestions.value[question.id] === true,
  ),
)

const stale = computed(
  () =>
    !!candidateSnapshot.value &&
    !snapshotStillCurrent(candidateSnapshot.value),
)

const candidatePreview = computed(() =>
  candidate.value
    ? curriculumAiPatchPreview(props.content, candidate.value.patch)
    : { entries: [], ignoredHeaderFields: [] },
)

const candidateResultContent = computed(() =>
  candidate.value
    ? applyCurriculumAiPatch(props.content, candidate.value.patch).content
    : null,
)

const reasonSuggestion = computed(
  () => candidate.value?.reason_suggestion ?? '',
)

const candidateAdoptable = computed(
  () =>
    !!candidate.value &&
    curriculumAiCandidateAdoptable(candidate.value) &&
    !stale.value &&
    !props.disabled &&
    !busy.value,
)

const canAdoptPatch = computed(
  () =>
    candidateAdoptable.value &&
    candidatePreview.value.ignoredHeaderFields.length === 0,
)

const canAdoptReason = computed(
  () =>
    props.mode === 'edit' &&
    candidateAdoptable.value &&
    reasonSuggestion.value.trim() !== '',
)

const canAdoptBoth = computed(
  () =>
    props.mode === 'edit' &&
    canAdoptPatch.value &&
    canAdoptReason.value,
)

const selectionLabel = computed(() =>
  props.selection ? curriculumFieldLabel(props.selection.field) : '',
)

const statusLine = computed(() => {
  if (pendingSubmit.value) {
    return '原受理结果未知：原请求已保留，不会自动重发；请重试原受理或查询原任务。'
  }
  if (task.value) return curriculumAiTaskMessage(task.value)
  if (submitting.value) return '正在提交本机受理…'
  if (polling.value) return '任务已受理，正在读取状态…'
  return ''
})

function stopPolling(): void {
  if (pollTimer !== null) {
    clearTimeout(pollTimer)
    pollTimer = null
  }
}

function stopProgressTimer(): void {
  if (progressTimer !== null) {
    clearInterval(progressTimer)
    progressTimer = null
  }
}

function clearProgress(): void {
  progressSeq += 1
  progress.value = null
  progressReceivedAt.value = 0
  progressFetching = false
}

function startProgressTimer(): void {
  stopProgressTimer()
  progressTimer = setInterval(() => {
    progressNow.value = Date.now()
  }, 1000)
}

async function fetchProgress(): Promise<void> {
  const current = task.value
  const execution = current?.execution
  if (!current || !execution?.id || progressFetching) return
  const seq = ++progressSeq
  const taskId = current.id
  const executionId = execution.id
  const attemptNo = execution.attempt_no
  const recordId = props.recordId
  progressFetching = true
  try {
    const data = await getCurriculumAiTaskProgress(props.recordId, taskId)
    // A late reply from an older task/execution/attempt is ignored; it never
    // replaces the current execution's displayed text.
    const latest = task.value
    if (
      seq !== progressSeq ||
      unmounted ||
      !latest ||
      latest.id !== taskId ||
      latest.execution?.id !== executionId ||
      (attemptNo !== null &&
        latest.execution?.attempt_no !== null &&
        latest.execution?.attempt_no !== attemptNo) ||
      (data.execution_id !== null && data.execution_id !== executionId) ||
      (attemptNo !== null &&
        data.attempt_no !== null &&
        data.attempt_no !== attemptNo) ||
      props.recordId !== recordId
    ) {
      return
    }
    const previous = progress.value
    const latestPreAttempt =
      latest.status === 'pending' ||
      latest.status === 'claimed' ||
      latest.status === 'retry_wait'
    if (latestPreAttempt) {
      // A pending/retry-wait task has no current attempt stream; the snapshot
      // still readable for the failed attempt must never look current.
      progress.value = { ...data, reasoning: '', truncated: false }
      progressReceivedAt.value = Date.now()
      progressNow.value = Date.now()
      return
    }
    const responseReasoning =
      typeof data.reasoning === 'string' ? data.reasoning : ''
    const previousReasoning =
      previous && typeof previous.reasoning === 'string'
        ? previous.reasoning
        : ''
    const sameAttempt =
      previous !== null &&
      previous.task_id === data.task_id &&
      (previous.execution_id ?? null) === (data.execution_id ?? null) &&
      (previous.attempt_no ?? null) === (data.attempt_no ?? null)
    if (
      previous !== null &&
      sameAttempt &&
      previous.available &&
      previousReasoning.trim() !== '' &&
      (responseReasoning.trim() === '' || !data.available)
    ) {
      // Terminal tasks keep the last valid text from this same attempt even
      // when the bounded provider cache has already dropped the snapshot.
      progress.value = {
        ...data,
        reasoning: previousReasoning,
        truncated: previous.truncated || data.truncated === true,
      }
    } else {
      progress.value = data
    }
    progressReceivedAt.value = Date.now()
    progressNow.value = Date.now()
  } catch {
    // A progress read failure never changes task status or fabricates text.
  } finally {
    progressFetching = false
  }
}

function reset(): void {
  operationSeq += 1
  stopPolling()
  stopProgressTimer()
  clearProgress()
  submitting.value = false
  polling.value = false
  stage.value = 'config'
  errorText.value = ''
  infoText.value = ''
  ageGroup.value = props.defaultAgeGroup ?? ''
  opinion.value = ''
  instruction.value = ''
  splitTask.value = null
  splitTaskId.value = ''
  splitCandidate.value = null
  questions.value = []
  resolutions.value = {}
  confirmedQuestions.value = {}
  task.value = null
  candidate.value = null
  candidateSnapshot.value = null
  pendingSubmit.value = null
  lastTaskId.value = ''
  autoAdoptTaskId.value = ''
  lastKind.value = props.mode === 'edit' ? 'edit' : 'split'
  minimized.value = false
  resumeWithoutReset.value = false
  inlineDismissed.value = false
  retryingInline.value = false
  lastSubmission.value = null
}

watch(
  () => props.open,
  (open) => {
    if (open) {
      if (resumeWithoutReset.value) {
        // Reopened by the teacher from the inline result card: keep the exact
        // task/candidate state and polling.
        resumeWithoutReset.value = false
        minimized.value = false
        return
      }
      if (minimized.value) {
        minimized.value = false
        return
      }
      reset()
      return
    }
    // A successful submit closes the input dialog and keeps the task running
    // in the page-level inline card; it is not a cancel.
    if (minimized.value) return
    operationSeq += 1
    stopPolling()
    stopProgressTimer()
    clearProgress()
    submitting.value = false
    polling.value = false
  },
  { immediate: true },
)

watch(
  () => [props.recordId, props.profileEpoch, props.mode] as const,
  () => {
    operationSeq += 1
    stopPolling()
    stopProgressTimer()
    reset()
    if (!props.open) void restoreLiveTask()
  },
)

let restoreSeq = 0
function kindFromTaskType(value: string): CurriculumAiKind {
  if (value === 'curriculum_review') return 'review'
  if (value === 'curriculum_edit') return 'edit'
  return 'split'
}

/** Reopening the record exposes its still-running task in the inline card. */
async function restoreLiveTask(): Promise<void> {
  if (!props.recordId || props.open || lastTaskId.value) return
  const seq = ++restoreSeq
  try {
    const page = await listCurriculumAiTasks(props.recordId, { limit: 20 })
    if (seq !== restoreSeq || props.open || lastTaskId.value) return
    const live = page.items.find((item) => curriculumAiTaskIsLive(item.status))
    if (!live) return
    const detail = await getCurriculumAiTask(props.recordId, live.task_id)
    if (seq !== restoreSeq || props.open || lastTaskId.value) return
    if (!curriculumAiTaskIsLive(detail.status)) return
    lastTaskId.value = detail.id
    lastKind.value = kindFromTaskType(live.task_type)
    inlineDismissed.value = false
    handleTask(detail, lastKind.value, operationSeq)
  } catch {
    // A failed read never fabricates a task; the teacher can open the task
    // history or generate as usual.
  }
}

onMounted(() => void restoreLiveTask())

function resolutionFor(id: string): CurriculumAiSection | '' {
  return resolutions.value[id] ?? ''
}

function resolutionList(): CurriculumAiResolution[] {
  return questions.value
    .map((question) => ({
      id: question.id,
      section: resolutionFor(question.id),
    }))
    .filter(
      (item): item is CurriculumAiResolution =>
        item.section === 'goals' ||
        item.section === 'preparation' ||
        item.section === 'process' ||
        item.section === 'other',
    )
}

function confirmedFor(id: string): boolean {
  return confirmedQuestions.value[id] === true
}

function setQuestionConfirmed(id: string, value: boolean): void {
  confirmedQuestions.value = {
    ...confirmedQuestions.value,
    [id]: value,
  }
}

function setResolution(id: string, value: string): void {
  const next =
    value === 'goals' ||
    value === 'preparation' ||
    value === 'process' ||
    value === 'other'
      ? value
      : ''
  if (next === resolutionFor(id)) return
  resolutions.value = { ...resolutions.value, [id]: next }
  confirmedQuestions.value = {
    ...confirmedQuestions.value,
    [id]: false,
  }
}

async function submitTask(
  body: CurriculumAiCreateBody,
  kind: CurriculumAiKind,
  label: string,
): Promise<void> {
  if (props.disabled) return
  const seq = ++operationSeq
  stopPolling()
  submitting.value = true
  polling.value = false
  errorText.value = ''
  infoText.value = ''
  pendingSubmit.value = null
  task.value = null
  candidate.value = null
  // A review sent after the split/question stage keeps that stage visible on
  // failure, so manual retry never clears questions/resolutions or asks the
  // teacher to configure the whole flow again.
  stage.value =
    kind === 'review' && questions.value.length > 0 ? 'questions' : 'config'
  lastKind.value = kind
  lastSubmission.value = {
    body: { ...body },
    kind,
    label,
  }
  stopProgressTimer()
  clearProgress()
  try {
    const result = await createCurriculumAiTask(props.recordId, body)
    if (
      seq !== operationSeq
      || (!props.open && !minimized.value && !retryingInline.value)
    ) return
    lastTaskId.value = result.id
    autoAdoptTaskId.value = result.id
    inlineDismissed.value = false
    handleTask(result, kind, seq)
    // The request is accepted: close the configuration dialog and report the
    // real task stage in the page-level inline card. Reopening is explicit.
    minimized.value = true
    emit('update:open', false)
  } catch (error) {
    if (
      seq !== operationSeq
      || (!props.open && !minimized.value && !retryingInline.value)
    ) return
    if (isCurriculumAiIndeterminateError(error)) {
      pendingSubmit.value = {
        requestId: body.request_id,
        body,
        kind,
        label,
      }
      errorText.value = `${label}受理结果未知：原请求已保留，不会自动重发；可重试原受理或查询原任务`
    } else {
      errorText.value = `${label}失败：${curriculumErrorMessage(error)}`
    }
  } finally {
    if (seq === operationSeq) submitting.value = false
  }
}

function handleTask(
  result: CurriculumAiTask,
  kind: CurriculumAiKind,
  seq: number,
): void {
  const previous = task.value
  const preAttempt =
    result.status === 'pending' ||
    result.status === 'claimed' ||
    result.status === 'dispatching' ||
    result.status === 'retry_wait'
  // A different task/execution/attempt is a different provider activity, and
  // entering a pre-attempt state invalidates the prior attempt's text. A task
  // that is already dispatching is actively streaming: repeated polls of the
  // same attempt must not clear its current reasoning.
  const activityChanged =
    previous !== null &&
    (previous.id !== result.id ||
      (previous.execution?.id ?? null) !== (result.execution?.id ?? null) ||
      (previous.execution?.attempt_no ?? null) !==
        (result.execution?.attempt_no ?? null))
  const enteredPreAttempt =
    previous !== null && preAttempt && previous.status !== result.status
  if (activityChanged || enteredPreAttempt) {
    clearProgress()
  }
  task.value = result
  lastTaskId.value = result.id
  lastKind.value = kind
  if (curriculumAiTaskIsLive(result.status)) {
    polling.value = true
    infoText.value = `任务 ${result.id.slice(0, 8)}… 已受理，正在生成`
    if (!progress.value) {
      progress.value = {
        available: false,
        task_id: result.id,
        execution_id: result.execution?.id ?? null,
        attempt_id: null,
        attempt_no: result.execution?.attempt_no ?? null,
        seq: 0,
        phase: 'waiting',
        elapsed_ms: 0,
        last_data_age_ms: null,
        reasoning: '',
        content_chars: 0,
        truncated: false,
      }
      progressReceivedAt.value = Date.now()
    }
    startProgressTimer()
    void fetchProgress()
    schedulePoll(result.id, kind, seq)
    return
  }
  polling.value = false
  stopProgressTimer()
  void fetchProgress()
  if (result.status === 'succeeded') {
    applySucceeded(result, kind)
    return
  }
  if (result.status === 'outcome_unknown') {
    errorText.value =
      '任务结果不明：原任务保留，只能查询原任务状态；不会自动重发供应商请求'
    return
  }
  if (result.status === 'paused') {
    infoText.value = '任务已暂停：原任务保留，可稍后查询'
    return
  }
  errorText.value = `${kindLabel(kind)}未完成：${curriculumAiTaskMessage(result)}`
}

function kindLabel(kind: string): string {
  if (kind === 'split') return '原稿整理'
  if (kind === 'review') return '生成审议建议'
  return '生成局部修改'
}

function applySucceeded(
  result: CurriculumAiTask,
  kind: CurriculumAiKind,
): void {
  const next = result.candidate
  if (!next) {
    errorText.value = '任务已完成，但没有返回候选'
    return
  }
  if (kind === 'split') {
    splitTask.value = result
    splitTaskId.value = result.id
    splitCandidate.value = next
    questions.value = next.questions
    const nextResolutions: Record<string, CurriculumAiSection | ''> = {}
    for (const question of next.questions) {
      nextResolutions[question.id] = question.section ?? ''
    }
    resolutions.value = nextResolutions
    confirmedQuestions.value = {}
    if (next.questions.length === 0) {
      infoText.value = '原稿整理没有归属疑问，正在继续生成审议建议'
      void submitReview([])
      return
    }
    stage.value = 'questions'
    infoText.value = '原稿整理完成：请逐项确认归属后继续生成审议建议'
    return
  }
  candidate.value = next
  stage.value = 'candidate'
  if (!candidateSnapshot.value) candidateSnapshot.value = snapshotNow()
  infoText.value =
    next.status === 'clarify'
      ? '需要补充信息：候选保留，但当前不能采用'
      : next.status === 'no_change'
        ? '现文已符合意见，本次没有替换文字'
        : '候选已生成：正在自动带入当前草稿；无需预览确认。'
  scheduleCandidateAutoAdopt(result)
}

/**
 * 2026-12-01: a teacher-started generation applies its own candidate once the
 * task succeeds instead of stopping at the preview confirmation. The snapshot
 * captured at submit is still checked, so a mid-generation edit keeps the
 * candidate for explicit review rather than overwriting newer input.
 */
function scheduleCandidateAutoAdopt(result: CurriculumAiTask): void {
  if (autoAdoptTaskId.value !== result.id) return
  const scheduled = candidate.value
  setTimeout(() => {
    if (unmounted || autoAdoptTaskId.value !== result.id) return
    if (!candidate.value || candidate.value !== scheduled) return
    autoAdoptTaskId.value = ''
    if (!candidateSnapshot.value || !snapshotStillCurrent(candidateSnapshot.value)) {
      infoText.value = '生成已完成，但当前输入已变化：候选保留，未自动覆盖，请重新生成或重新对照'
      return
    }
    if (canAdoptBoth.value) {
      adoptCandidate('both')
      return
    }
    if (canAdoptPatch.value) {
      adoptCandidate('patch')
      return
    }
    infoText.value = '候选已生成，但当前不能自动采用；请核对候选后明确处理'
  }, 0)
}

async function submitSplit(): Promise<void> {
  if (!canStart.value) {
    errorText.value = props.content.lesson_original.trim()
      ? '当前不能开始原稿整理'
      : '请先在「添加原稿教案」粘贴正文'
    return
  }
  const snapshot = snapshotNow()
  candidateSnapshot.value = snapshot
  splitTask.value = null
  splitTaskId.value = ''
  splitCandidate.value = null
  questions.value = []
  resolutions.value = {}
  confirmedQuestions.value = {}
  const body = buildCurriculumAiSplitBody({
    requestId: newCurriculumRecordId(),
    version: snapshot.version,
    content: snapshot.content,
    document: snapshot.document,
    ageGroup: ageGroup.value,
  })
  await submitTask(body, 'split', '原稿整理')
}

async function submitEdit(): Promise<void> {
  if (!props.selection) {
    errorText.value = '请先在正文中选择要修改的文字'
    return
  }
  const selectionError = validateCurriculumSelection(
    props.content,
    props.selection,
  )
  if (selectionError) {
    errorText.value = selectionError
    return
  }
  if (instruction.value.trim() === '') {
    errorText.value = '请填写本次修改意见'
    return
  }
  if (!canStart.value) {
    errorText.value = '当前不能开始局部修改'
    return
  }
  const snapshot = snapshotNow()
  candidateSnapshot.value = snapshot
  const body = buildCurriculumAiEditBody({
    requestId: newCurriculumRecordId(),
    version: snapshot.version,
    content: snapshot.content,
    document: snapshot.document,
    ageGroup: ageGroup.value,
    instruction: instruction.value,
    selection: props.selection,
  })
  await submitTask(body, 'edit', '生成局部修改')
}

async function submitReview(
  confirmed: CurriculumAiResolution[],
): Promise<void> {
  if (!splitTaskId.value) {
    errorText.value = '缺少原稿整理任务：请重新整理原稿'
    return
  }
  if (!snapshotStillCurrent(candidateSnapshot.value)) {
    errorText.value =
      '当前输入已变化：原稿整理和核对保留，但不能继续生成；请重新开始'
    return
  }
  const snapshot = candidateSnapshot.value
  if (!snapshot) {
    errorText.value = '缺少本次提交基准：请重新开始'
    return
  }
  const body = buildCurriculumAiReviewBody({
    requestId: newCurriculumRecordId(),
    version: snapshot.version,
    content: snapshot.content,
    document: snapshot.document,
    ageGroup: ageGroup.value,
    instruction: opinion.value,
    splitTaskId: splitTaskId.value,
    resolutions: confirmed,
  })
  await submitTask(body, 'review', '生成审议建议')
}

async function continueReview(): Promise<void> {
  if (busy.value) return
  if (!allResolved.value) {
    errorText.value = '请逐项确认每个疑问的归属，再继续'
    return
  }
  if (!allConfirmed.value) {
    errorText.value = '请逐项勾选“我已核对此项归属”，再继续'
    return
  }
  await submitReview(resolutionList())
}

async function retryPendingSubmit(): Promise<void> {
  const pending = pendingSubmit.value
  if (!pending || props.disabled) return
  pendingSubmit.value = null
  await submitTask(pending.body, pending.kind, pending.label)
}

function pollerVisible(): boolean {
  return props.open || minimized.value || retryingInline.value
}

function schedulePoll(
  taskId: string,
  kind: CurriculumAiKind,
  seq: number,
): void {
  stopPolling()
  if (seq !== operationSeq || !pollerVisible()) return
  pollTimer = setTimeout(() => {
    pollTimer = null
    void pollTask(taskId, kind, seq)
  }, 800)
}

async function pollTask(
  taskId: string,
  kind: CurriculumAiKind,
  seq: number,
): Promise<void> {
  if (seq !== operationSeq || !pollerVisible()) return
  polling.value = true
  try {
    const next = await getCurriculumAiTask(props.recordId, taskId)
    if (seq !== operationSeq || !pollerVisible()) return
    handleTask(next, kind, seq)
    if (curriculumAiTaskIsLive(next.status)) void fetchProgress()
  } catch {
    if (seq !== operationSeq) return
    polling.value = false
    errorText.value =
      '任务状态读取失败：原任务保留，请查询任务状态；不会自动重发'
  }
}

async function queryTask(): Promise<void> {
  if (!lastTaskId.value) {
    errorText.value = '没有可查询的任务 ID：请重试原受理'
    return
  }
  await pollTask(lastTaskId.value, lastKind.value, operationSeq)
}

function startOver(): void {
  operationSeq += 1
  stopPolling()
  stopProgressTimer()
  clearProgress()
  submitting.value = false
  polling.value = false
  stage.value = 'config'
  errorText.value = ''
  infoText.value = ''
  splitTask.value = null
  splitTaskId.value = ''
  splitCandidate.value = null
  questions.value = []
  resolutions.value = {}
  confirmedQuestions.value = {}
  task.value = null
  candidate.value = null
  candidateSnapshot.value = null
  pendingSubmit.value = null
  lastTaskId.value = ''
  autoAdoptTaskId.value = ''
  lastSubmission.value = null
  retryingInline.value = false
  minimized.value = false
}

function close(): void {
  if (busy.value) {
    ElMessage.warning(
      'AI 任务正在生成或原受理/任务结果待核对：请先处理后再关闭',
    )
    return
  }
  operationSeq += 1
  stopPolling()
  emit('update:open', false)
}

function onVisibility(value: boolean): void {
  if (!value && busy.value) {
    ElMessage.warning(
      'AI 任务正在生成或原受理/任务结果待核对：请先处理后再关闭',
    )
    return
  }
  if (!value) {
    operationSeq += 1
    stopPolling()
  }
  emit('update:open', value)
}

async function discardPending(): Promise<void> {
  const unresolved =
    pendingSubmit.value !== null || task.value?.status === 'outcome_unknown'
  if (!unresolved) return
  try {
    await ElMessageBox.confirm(
      '原受理或原任务结果仍待核对。放弃会丢失原请求/任务关联，确定关闭吗？',
      '放弃待核对任务',
      {
        confirmButtonText: '放弃并关闭',
        cancelButtonText: '返回核对',
        type: 'warning',
      },
    )
  } catch {
    return
  }
  pendingSubmit.value = null
  task.value = null
  operationSeq += 1
  stopPolling()
  emit('busy', false)
  emit('update:open', false)
}

function adoptCandidate(mode: CurriculumAiAdoptMode): void {
  // An explicit click always wins over the pending normal-success auto fill.
  autoAdoptTaskId.value = ''
  if (!candidate.value || !candidateSnapshot.value) return
  if ((mode === 'reason' || mode === 'both') && props.mode !== 'edit') {
    return
  }
  if (!snapshotStillCurrent(candidateSnapshot.value)) {
    errorText.value =
      '当前输入已变化：候选保留，但不能直接采用；请重新生成或重新对照'
    return
  }
  if (stale.value) {
    errorText.value =
      '当前输入已变化：候选保留，但不能直接采用；请重新生成或重新对照'
    return
  }
  if (
    (mode === 'patch' || mode === 'both') &&
    !canAdoptPatch.value
  ) {
    return
  }
  if (
    (mode === 'reason' || mode === 'both') &&
    !canAdoptReason.value
  ) {
    return
  }
  emit('adopt', {
    mode,
    patch: { ...candidate.value.patch },
    document: candidate.value.document,
    reasonSuggestion: reasonSuggestion.value,
    snapshot: candidateSnapshot.value,
  })
  emit('update:open', false)
}

onBeforeUnmount(() => {
  unmounted = true
  operationSeq += 1
  progressSeq += 1
  stopPolling()
  stopProgressTimer()
  emit('busy', false)
})
</script>

<template>
  <AiInlineProgress
    :items="inlineItems"
    @action="onInlineAction"
    @close="inlineDismissed = true"
  />
  <el-dialog
    :model-value="props.open"
    title="AI 审议建议"
    width="820px"
    :close-on-click-modal="false"
    :close-on-press-escape="false"
    data-d1="curriculum-ai-dialog"
    @update:model-value="onVisibility"
  >
    <div
      v-if="stage === 'config' && props.mode === 'review'"
      class="section"
      data-d1="curriculum-ai-review-config"
    >
      <p class="muted">
        先整理原稿，再生成审议建议。候选只作预览，明确采用后才进入保存。
      </p>
      <label class="field">
        <span>本次年龄段（可选）</span>
        <el-select v-model="ageGroup" style="width: 100%" data-d1="curriculum-ai-age">
          <el-option label="跟随本班" value="" />
          <el-option label="小班" value="small" />
          <el-option label="中班" value="middle" />
          <el-option label="大班" value="large" />
        </el-select>
      </label>
      <label class="field">
        <span>本次审议意见（可选）</span>
        <el-input
          v-model="opinion"
          type="textarea"
          :rows="3"
          maxlength="1000"
          show-word-limit
          data-d1="curriculum-ai-opinion"
        />
      </label>
      <el-alert
        v-if="!props.content.lesson_original.trim()"
        type="info"
        :closable="false"
        title="请先在「添加原稿教案」粘贴正文"
      />
      <div class="actions">
        <el-button
          type="primary"
          data-d1="curriculum-ai-start-review"
          :loading="submitting"
          :disabled="!canStart"
          @click="submitSplit"
        >
          生成审议建议
        </el-button>
      </div>
    </div>

    <div
      v-if="stage === 'config' && props.mode === 'edit'"
      class="section"
      data-d1="curriculum-ai-edit-config"
    >
      <p class="muted">
        修改范围：<strong>{{ selectionLabel }}</strong>
      </p>
      <pre class="block selection" data-d1="curriculum-ai-selection">{{ props.selection?.text || '（空栏）' }}</pre>
      <label class="field">
        <span>本次意见</span>
        <el-input
          v-model="instruction"
          type="textarea"
          :rows="3"
          maxlength="1000"
          show-word-limit
          data-d1="curriculum-ai-instruction"
        />
      </label>
      <div class="actions">
        <el-button
          type="primary"
          data-d1="curriculum-ai-start-edit"
          :loading="submitting"
          :disabled="!canStart"
          @click="submitEdit"
        >
          生成局部修改
        </el-button>
      </div>
    </div>

    <div
      v-if="stage === 'questions'"
      class="section"
      data-d1="curriculum-ai-questions"
    >
      <h4>原稿整理完成，请核对归属</h4>
      <p class="muted">原稿整理有疑问；逐项确认后才继续生成审议建议。</p>
      <el-alert
        v-if="stale"
        type="warning"
        :closable="false"
        title="当前输入已变化：原稿整理和核对保留，但不能继续；请重新开始或重新对照。"
        data-d1="curriculum-ai-questions-stale"
      />
      <div
        v-for="question in questions"
        :key="question.id"
        class="question"
        data-d1="curriculum-ai-question"
      >
        <p><strong>{{ question.question }}</strong></p>
        <pre v-if="question.quote" class="block">{{ question.quote }}</pre>
        <label class="field">
          <span>归属栏目</span>
          <el-select
            :model-value="resolutionFor(question.id)"
            data-d1="curriculum-ai-resolution"
            @update:model-value="setResolution(question.id, String($event))"
          >
            <el-option label="请选择" value="" />
            <el-option label="活动目标" value="goals" />
            <el-option label="活动准备" value="preparation" />
            <el-option label="活动过程" value="process" />
            <el-option label="其他" value="other" />
          </el-select>
        </label>
        <el-checkbox
          :model-value="confirmedFor(question.id)"
          data-d1="curriculum-ai-confirm-question"
          @update:model-value="
            setQuestionConfirmed(question.id, Boolean($event))
          "
        >
          我已核对此项归属
        </el-checkbox>
      </div>
      <details v-if="splitCandidate" class="readonly">
        <summary>查看原稿整理结果</summary>
        <div
          v-for="entry in curriculumAiPatchPreview(props.content, splitCandidate.patch).entries"
          :key="entry.field"
        >
          <p class="label">{{ entry.label }}</p>
          <pre class="block">{{ entry.after || '（空）' }}</pre>
        </div>
      </details>
      <div class="actions">
        <el-button
          type="primary"
          data-d1="curriculum-ai-continue-review"
          :loading="submitting"
          :disabled="!allResolved || !allConfirmed || busy"
          @click="continueReview"
        >
          确认归属并继续生成审议建议
        </el-button>
      </div>
    </div>

    <div
      v-if="stage === 'candidate' && candidate"
      class="section"
      data-d1="curriculum-ai-candidate"
    >
      <el-alert
        v-if="stale"
        type="warning"
        :closable="false"
        title="当前输入已变化：候选保留，但不能直接采用；请重新生成或重新对照。"
        data-d1="curriculum-ai-stale"
      />
      <el-alert
        v-if="candidate.status === 'clarify'"
        type="warning"
        :closable="false"
        title="需要补充信息：当前候选不能采用"
      />
      <el-alert
        v-if="candidate.status === 'no_change'"
        type="info"
        :closable="false"
        title="现文已符合意见：没有替换文字"
      />
      <el-alert
        v-if="candidatePreview.ignoredHeaderFields.length"
        type="error"
        :closable="false"
        title="候选试图修改表头，不能采用；请重新生成"
      />
      <p
        v-if="props.mode === 'edit' && props.selection"
        class="muted"
        data-d1="curriculum-ai-edit-scope"
      >
        修改范围：{{ selectionLabel }} · 选段「{{ props.selection.text || '（空栏）' }}」
      </p>
      <h4>表格字段变化</h4>
      <div v-if="candidatePreview.entries.length === 0" class="muted">
        候选未提出表格字段变化。
      </div>
      <div
        v-for="entry in candidatePreview.entries"
        :key="entry.field"
        class="change"
        data-d1="curriculum-ai-change"
      >
        <p class="label">{{ entry.label }}</p>
        <div class="compare">
          <div>
            <span class="muted">采用前</span>
            <pre class="block">{{ entry.before || '（空）' }}</pre>
          </div>
          <div>
            <span class="muted">采用后</span>
            <pre class="block">{{ entry.after || '（空）' }}</pre>
          </div>
        </div>
      </div>
      <p
        v-if="curriculumAiDocumentChanged(props.document, candidate.document)"
        class="muted"
        data-d1="curriculum-ai-document"
      >
        联动结构将随候选一起采用；保存前不会写入记录。
      </p>
      <div
        v-if="props.mode === 'review'"
        class="section"
        data-d1="curriculum-ai-drafts"
      >
        <h4>原稿与二次稿预览</h4>
        <p class="label">附教案：原稿</p>
        <pre class="block">{{ candidateResultContent?.lesson_original || '（空）' }}</pre>
        <p class="label">二次修改</p>
        <pre class="block">{{ candidateResultContent?.lesson_revised || '（空）' }}</pre>
      </div>

      <div
        v-if="candidate.questions.length"
        class="section"
        data-d1="curriculum-ai-review-questions"
      >
        <h4>核对问题</h4>
        <div
          v-for="question in candidate.questions"
          :key="question.id"
          class="question"
        >
          <p>{{ question.question }}</p>
          <pre v-if="question.quote" class="block">{{ question.quote }}</pre>
        </div>
      </div>
      <div
        v-if="props.mode === 'edit' && reasonSuggestion"
        class="section"
        data-d1="curriculum-ai-reason"
      >
        <h4>独立理由建议</h4>
        <pre class="block">{{ reasonSuggestion }}</pre>
        <p class="muted">
          理由建议不会随候选修改自动写入，需单独明确采用。
        </p>
      </div>
      <div class="actions">
        <el-button
          data-d1="curriculum-ai-adopt-patch"
          :disabled="!canAdoptPatch"
          @click="adoptCandidate('patch')"
        >
          采用候选修改
        </el-button>
        <el-button
          v-if="props.mode === 'edit'"
          data-d1="curriculum-ai-adopt-reason"
          :disabled="!canAdoptReason"
          @click="adoptCandidate('reason')"
        >
          仅采用理由建议
        </el-button>
        <el-button
          v-if="props.mode === 'edit'"
          type="primary"
          data-d1="curriculum-ai-adopt-both"
          :disabled="!canAdoptBoth"
          @click="adoptCandidate('both')"
        >
          采用修改和理由
        </el-button>
      </div>
      <p class="muted" data-d1="curriculum-ai-apply-note">
        未列出的表格字段保持当前值；采用后只写入当前表单，尚未保存；请核对后点击「保存」。
      </p>
    </div>

    <div
      v-if="pendingSubmit"
      class="section"
      data-d1="curriculum-ai-pending"
    >
      <el-alert
        type="warning"
        :closable="false"
        :title="`${pendingSubmit.label}受理结果未知：原请求 ${pendingSubmit.requestId.slice(0, 8)}… 已保留，不会自动重发`"
      />
      <div class="actions">
        <el-button
          data-d1="curriculum-ai-retry-submit"
          :disabled="submitting"
          @click="retryPendingSubmit"
        >
          重试原受理（同一请求 ID）
        </el-button>
        <el-button
          v-if="lastTaskId"
          data-d1="curriculum-ai-query"
          @click="queryTask"
        >
          查询原任务
        </el-button>
        <el-button
          text
          type="danger"
          data-d1="curriculum-ai-discard"
          @click="discardPending"
        >
          放弃并关闭
        </el-button>
      </div>
    </div>
    <div
      v-else-if="task && task.status === 'outcome_unknown'"
      class="section"
      data-d1="curriculum-ai-outcome-unknown"
    >
      <el-alert
        type="warning"
        :closable="false"
        title="任务结果不明：原任务保留，只能查询原任务状态；不会自动重发。"
      />
      <div class="actions">
        <el-button data-d1="curriculum-ai-query" @click="queryTask">
          查询原任务状态
        </el-button>
        <el-button
          text
          type="danger"
          data-d1="curriculum-ai-discard"
          @click="discardPending"
        >
          放弃并关闭
        </el-button>
      </div>
    </div>

    <p
      v-if="statusLine && !pendingSubmit && !(task && task.status === 'outcome_unknown')"
      class="muted"
      data-d1="curriculum-ai-status"
    >
      {{ statusLine }}
    </p>
    <div
      v-if="progressVisible"
      class="progress-block"
      data-d1="curriculum-ai-progress"
    >
      <div class="progress-head">
        <strong data-d1="curriculum-ai-progress-phase">{{ progressPhase }}</strong>
        <span class="muted">已等待 {{ progressElapsed }} 秒</span>
      </div>
      <p class="muted progress-note">
        以下为供应商实际返回且可显示的思考过程，仅供排查；不会写入正文、提示词或历史记录，重试后只显示当前尝试。
      </p>
      <div
        v-if="progressReasoning"
        class="progress-reasoning"
        data-d1="curriculum-ai-progress-reasoning"
      >
        <pre class="block progress-reasoning-text">{{ progressReasoning }}</pre>
        <p
          v-if="progressReasoningTruncated"
          class="muted"
          data-d1="curriculum-ai-progress-reasoning-truncated"
        >
          思考过程过长，仅保留并显示末尾部分。
        </p>
      </div>
      <p
        v-else-if="progressReasoningUnavailable"
        class="muted"
        data-d1="curriculum-ai-progress-reasoning-empty"
      >
        供应商尚未返回可显示的思考过程，或该过程已失效；任务阶段与结果仍以实际状态为准。
      </p>
    </div>
    <div
      v-if="lastTaskId && !polling && !submitting && !pendingSubmit && task && task.status !== 'succeeded' && task.status !== 'failed' && task.status !== 'cancelled'"
      class="actions"
    >
      <el-button
        size="small"
        data-d1="curriculum-ai-query"
        @click="queryTask"
      >
        查询任务状态
      </el-button>
    </div>
    <el-alert
      v-if="infoText"
      type="info"
      :closable="false"
      :title="infoText"
      class="section"
      data-d1="curriculum-ai-info"
    />
    <el-alert
      v-if="errorText"
      type="error"
      :closable="false"
      :title="errorText"
      class="section"
      data-d1="curriculum-ai-error"
    />

    <template #footer>
      <el-button data-d1="curriculum-ai-close" :disabled="busy" @click="close">
        取消
      </el-button>
      <el-button
        v-if="stage !== 'config'"
        data-d1="curriculum-ai-restart"
        :disabled="busy"
        @click="startOver"
      >
        重新开始
      </el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.section {
  margin-top: 12px;
}
.progress-block {
  margin: 10px 0;
  padding: 8px 10px;
  border: 1px solid var(--kgm-border);
  border-radius: 4px;
  background: var(--kgm-bg);
}
.progress-head {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.progress-note {
  margin: 4px 0;
}
.progress-reasoning {
  margin-top: 6px;
}
.progress-reasoning-text {
  max-height: 240px;
  white-space: pre-wrap;
  word-break: break-word;
  overflow: auto;
  font-size: 0.8rem;
  line-height: 1.5;
}
.field {
  display: flex;
  flex-direction: column;
  gap: 4px;
  margin-top: 10px;
}
.block {
  margin: 0;
  padding: 8px 10px;
  background: var(--kgm-bg);
  border: 1px solid var(--kgm-border);
  border-radius: 4px;
  white-space: pre-wrap;
  word-break: break-word;
  font-size: 0.8rem;
  max-height: 180px;
  overflow: auto;
}
.selection {
  margin-top: 8px;
}
.question {
  border-top: 1px solid var(--kgm-border);
  padding-top: 10px;
  margin-top: 10px;
}
.readonly {
  margin-top: 12px;
}
.change {
  margin-top: 10px;
}
.compare {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 10px;
}
.label {
  margin: 0 0 4px;
  color: var(--kgm-text);
  font-size: 0.85rem;
}
.actions {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  margin-top: 12px;
}
.muted {
  color: var(--kgm-muted);
  font-size: 0.85rem;
}
@media (max-width: 720px) {
  .compare {
    grid-template-columns: 1fr;
  }
}
</style>