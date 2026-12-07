<script setup lang="ts">
/**
 * D2 W5 AI task panel (engineering spec §5.4, product spec Q2/Q3/Q10).
 *
 * Repair-round hardening (review §6 R04/R12):
 * - an unresolved create/action keeps its COMPLETE original context (request
 *   id + full body) and blocks leaving/close; it can only be resolved by a
 *   read-only receipt query, or an explicitly labelled same-key/same-body
 *   re-submit (never a silent new key);
 * - a pending create disables the trigger for that task type and a pending
 *   action disables that task's actions (method-level re-entry guard);
 * - history is paged with an explicit "继续加载" (no silent page cap);
 * - the real object-typed calendar warning is rendered as text.
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { apiGet, apiPost, ApiError, pathSegment } from '../client'
import { isIndeterminate, queryAiReceipt, receiptMessage } from '../operations'
import type { SaveOutcome } from '../leave'
import type { AiTask, AiTaskList, AiTaskProgress, Grade, OtherSection, PromptList, SplitAdaptContinuation, TaskType } from '../types'
import AiInlineProgress, { type AiInlineItem } from '../ai-inline-progress.vue'
import { progressPhaseLabel as phaseLabel } from '../ai-progress'
import {
  TASK_TYPES,
  TASK_TYPE_HINTS,
  TASK_TYPE_LABELS,
  describeCalendarWarning,
  isLiveTask,
  otherSectionLabel,
  taskReasonLabel,
  taskStatusLabel,
} from '../ai'

const props = defineProps<{
  planId: string
  planGrade: Grade
  contentVersion: number
  hasRaw: boolean
  hasProcess: boolean
  hasSplitBaseline?: boolean
  frozen?: boolean
  saveCurrent: () => Promise<SaveOutcome>
  /**
   * The live editor form is still different from the last saved baseline.
   * Checked after the protective save: a shared in-flight save may have
   * captured an earlier snapshot while the teacher kept typing. AI input must
   * never silently be built from that older snapshot.
   */
  hasUnsavedChanges?: () => boolean
  pollVisibleMs?: number
  pollHiddenMs?: number
  /**
   * #19: optional in-page anchors for the three per-type action rows. When a
   * target is supplied the row is teleported beside its related field; when it
   * is absent the row stays inline, preserving standalone panel usage. Task
   * state, receipts, polling and gating stay in this single component.
   */
  splitTarget?: HTMLElement | null
  processTarget?: HTMLElement | null
  otherTarget?: HTMLElement | null
  reflectionProgressTarget?: HTMLElement | null
  /** The single task/history panel is shown as a modal when true. */
  dialogOpen?: boolean
  /** The daily editor renders four independent section entries itself. */
  hideOtherRow?: boolean
}>()

const emit = defineEmits<{
  (e: 'open-candidate', candidateId: string, taskType: TaskType, targetSection?: OtherSection | null): void
  (e: 'open-guidance', taskType: TaskType): void
  (e: 'draft-active', active: boolean): void
  (e: 'update:dialogOpen', value: boolean): void
  /**
   * A task accepted by this page (create or query recovery), or one observed
   * live here, has succeeded with a candidate. Used for direct-filling the
   * current daily draft; a task that was already successful on first load
   * (background page reopen) is never announced.
   */
  (e: 'other-generated', task: AiTask): void
  (e: 'split-generated', task: AiTask): void
  (e: 'adapt-updated', task: AiTask): void
  (e: 'reflection-updated', task: AiTask): void
  /** A teacher-started generation task. */
  (e: 'action-start', taskType: TaskType): void
}>()

const GRADE_LABELS: Record<Grade, string> = { small: '小班', middle: '中班', large: '大班' }
const PAGE_LIMIT = 100

const rowTargets = computed<Record<TaskType, HTMLElement | null>>(() => ({
  daily_lesson_split: props.splitTarget ?? null,
  daily_process_adapt: props.processTarget ?? null,
  daily_other_activities: props.hideOtherRow ? null : props.otherTarget ?? null,
  daily_reflection_generate: null,
}))

const targetGrade = ref<Grade>(props.planGrade)
const tasks = ref<AiTask[]>([])
const observedReflectionTaskId = ref<string | null>(null)
const errorText = ref('')
const createError = ref<Record<string, string>>({})
const actionError = ref<Record<string, string>>({})
const creating = ref<Record<string, boolean>>({})
const actionBusy = ref<Record<string, string>>({})
const ackPending = ref<string | null>(null)
const guidanceStatus = ref<Record<string, 'default' | 'custom' | 'unknown'>>({})
/** A lost create: keep the COMPLETE original request (id + body). */
const pendingCreates = ref<Record<string, { requestId: string; body: Record<string, unknown> }>>({})
/** A lost action: keep the COMPLETE original request per task. */
const pendingActions = ref<Record<string, { kind: string; requestId: string; body: Record<string, unknown> }>>({})

/**
 * Streaming progress (display only). Keyed by task; the stored entry is kept
 * after a terminal refresh so text the teacher already saw is not erased.
 */
type ProgressView = AiTaskProgress & { receivedAt: number }
const progressByTask = ref<Record<string, ProgressView>>({})
const progressCollapsed = ref<Record<string, boolean>>({})
const progressNow = ref(Date.now())
const progressFetching: Record<string, boolean> = {}
/** A failed diagnostic read keeps the last accepted text, never invents one. */
const progressError = ref<Record<string, boolean>>({})

let pollTimer: ReturnType<typeof setTimeout> | null = null
let progressTimer: ReturnType<typeof setInterval> | null = null
let active = true
let refreshSeq = 0
let operationSeq = 0

const PROGRESS_PHASE_LABELS: Record<string, string> = {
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

const progressWaitSince = ref<Record<string, number>>({})
const progressTerminalAt = ref<Record<string, number>>({})
/** Tasks that became terminal in this mount stay visible in the inline card. */
const inlineRecent = ref<Record<string, boolean>>({})
const inlineDismissed = ref<Record<string, boolean>>({})
const progressClosingFetched = new Set<string>()
const pendingSince = ref<Record<string, number>>({})
const lastTaskStatus = ref<Record<string, string>>({})
/** Tasks this panel accepted by create or receipt recovery in this mount. */
const seenLiveTasks = new Set<string>()
const announcedOtherCandidates = new Set<string>()
const announcedSplitCandidates = new Set<string>()
const otherSection = ref<OtherSection | null>(null)
const otherInstruction = ref('')

const TERMINAL_PROGRESS_PHASES = [
  'completed',
  'failed',
  'unknown',
  'cancelled',
  'paused',
]

function isTerminalProgressPhase(phase: string): boolean {
  return TERMINAL_PROGRESS_PHASES.includes(phase)
}

function progressKey(task: AiTask): string {
  return `${task.id}:${task.execution?.id ?? ''}:${task.execution?.attempt_no ?? 0}`
}

function isLiveStatus(status: string | undefined): boolean {
  return (
    status === 'pending'
    || status === 'claimed'
    || status === 'dispatching'
    || status === 'retry_wait'
  )
}

function waitingView(
  task: AiTask,
  executionId: string | null,
  attemptNo: number | null,
  receivedAt: number,
): ProgressView {
  return {
    available: false,
    task_id: task.id,
    execution_id: executionId,
    attempt_id: null,
    attempt_no: attemptNo,
    seq: 0,
    phase: 'waiting',
    elapsed_ms: 0,
    last_data_age_ms: null,
    reasoning: '',
    content_chars: 0,
    truncated: false,
    receivedAt,
  }
}

function terminalProgressPhase(status: string): string | null {
  if (status === 'succeeded') return 'completed'
  if (status === 'failed') return 'failed'
  if (status === 'outcome_unknown') return 'unknown'
  if (status === 'cancelled') return 'cancelled'
  if (status === 'paused') return 'paused'
  return null
}

function progressFor(task: AiTask): ProgressView | null {
  const currentExecution = task.execution?.id ?? null
  const currentAttempt = task.execution?.attempt_no ?? null
  const stored = progressByTask.value[task.id]
  const terminalPhase = terminalProgressPhase(task.status)
  if (task.status === 'pending') {
    // Manual retry/resume goes back to pending while the old execution id is
    // still stored. That execution is history: show a fresh waiting state, not
    // the old terminal reasoning/phase or its elapsed time.
    const key = progressKey(task)
    return waitingView(
      task,
      currentExecution,
      currentAttempt,
      pendingSince.value[key] ?? progressNow.value,
    )
  }
  const attemptMatches =
    currentAttempt === null ||
    stored?.attempt_no === null ||
    stored?.attempt_no === currentAttempt
  if (stored && stored.execution_id === currentExecution && attemptMatches) {
    if (task.status === 'claimed' && isTerminalProgressPhase(stored.phase)) {
      // A claim is pre-send; a finished snapshot is the previous activity.
      const key = progressKey(task)
      return waitingView(
        task,
        currentExecution,
        currentAttempt,
        progressWaitSince.value[key] ?? progressNow.value,
      )
    }
    if (terminalPhase) {
      const key = progressKey(task)
      const frozenAt = progressTerminalAt.value[key]
      const extra =
        frozenAt !== undefined ? Math.max(0, frozenAt - stored.receivedAt) : 0
      // Freeze the last displayed value at the transition; a closing snapshot
      // may provide a larger, authoritative final elapsed value. A failed
      // closing GET must never make the timer jump backwards or restart.
      const elapsed = Math.max(stored.elapsed_ms, stored.elapsed_ms + extra)
      const lastAge =
        stored.last_data_age_ms === null
          ? null
          : Math.max(
              stored.last_data_age_ms,
              stored.last_data_age_ms + extra,
            )
      return {
        ...stored,
        phase: terminalPhase,
        elapsed_ms: elapsed,
        last_data_age_ms: lastAge,
      }
    }
    let phase = stored.phase
    // Transport success while the task is still live is business validation,
    // not a persisted successful result.
    if (isLiveTask(task) && stored.phase === 'completed') {
      phase = 'validating'
    }
    if (task.status === 'retry_wait') {
      phase = 'retry_wait'
    }
    return { ...stored, phase }
  }
  if (isLiveTask(task)) {
    const key = progressKey(task)
    const started = progressWaitSince.value[key] ?? progressNow.value
    // Immediate feedback before the first progress snapshot arrives. A stored
    // entry for an older execution/attempt is never shown for a new attempt.
    return waitingView(task, currentExecution, currentAttempt, started)
  }
  return null
}

function progressPhaseLabel(progress: ProgressView): string {
  if (progress.phase === 'waiting' && progress.seq === 0) return '正在提交，等待处理'
  return phaseLabel(progress.phase)
}

function progressLabelFor(task: AiTask): string {
  const progress = progressFor(task)
  if (!progress) return ''
  if (progress.phase === 'waiting' && progress.seq === 0) {
    if (task.status === 'pending') return '排队等待处理'
    if (task.status === 'retry_wait') return '等待安全重试'
    if (task.status === 'claimed') return '准备连接供应商'
    if (task.status === 'dispatching') return '等待服务响应'
  }
  return progressPhaseLabel(progress)
}

function progressElapsedSeconds(progress: ProgressView): number {
  const ended = isTerminalProgressPhase(progress.phase)
  const local = Math.max(0, progressNow.value - progress.receivedAt)
  const base = progress.elapsed_ms + (ended ? 0 : local)
  return Math.max(0, Math.floor(base / 1000))
}

function progressLastDataSeconds(progress: ProgressView): number | null {
  if (progress.last_data_age_ms === null) return null
  const ended = isTerminalProgressPhase(progress.phase)
  const local = Math.max(0, progressNow.value - progress.receivedAt)
  const base = progress.last_data_age_ms + (ended ? 0 : local)
  return Math.max(0, Math.floor(base / 1000))
}

function progressElapsedFor(task: AiTask): number {
  const progress = progressFor(task)
  return progress ? progressElapsedSeconds(progress) : 0
}

function progressLastFor(task: AiTask): number | null {
  const progress = progressFor(task)
  return progress ? progressLastDataSeconds(progress) : null
}

function progressTextFor(task: AiTask): string {
  return progressFor(task)?.reasoning ?? ''
}

function progressTruncatedFor(task: AiTask): boolean {
  return progressFor(task)?.truncated === true
}

/**
 * The task history is also reachable after the task finished. Show its
 * diagnostics when a progress snapshot exists, or when a terminal result still
 * has an execution that can be read once from the existing in-memory API.
 */
function hasTaskDiagnostics(task: AiTask): boolean {
  if (progressFor(task)) return true
  return (
    (task.status === 'succeeded' || task.status === 'failed')
    && !!task.execution?.id
  )
}

function diagnosticPhaseText(task: AiTask): string {
  const progress = progressFor(task)
  if (!progress) return taskStatusLabel(task.status)
  return progressLabelFor(task)
}

function diagnosticAttemptNo(task: AiTask): number | null {
  return progressFor(task)?.attempt_no ?? task.execution?.attempt_no ?? null
}

function diagnosticElapsed(task: AiTask): number | null {
  const progress = progressFor(task)
  if (!progress) return null
  // An unavailable terminal snapshot has no real duration; "0 seconds" would
  // imply a measurement that no longer exists after an app restart.
  if (!progress.available && !isLiveTask(task)) return null
  return progressElapsedSeconds(progress)
}

function progressEmptyText(task: AiTask): string {
  const progress = progressFor(task)
  if (!progress) {
    return progressError.value[task.id]
      ? '读取供应商思考过程失败，暂无可显示内容。'
      : '正在读取供应商思考过程…'
  }
  if (progress.reasoning.trim() !== '') return ''
  if (progress.available) return '供应商本次未返回思考过程。'
  if (isLiveTask(task)) return '供应商尚未返回思考过程。'
  return '暂无可用思考过程：供应商未返回，或应用重启后内存缓存已过期。'
}

function progressHasText(task: AiTask): boolean {
  return progressTextFor(task).trim() !== ''
}

function clearProgressError(taskId: string): void {
  if (!progressError.value[taskId]) return
  const next = { ...progressError.value }
  delete next[taskId]
  progressError.value = next
}

/** A new attempt must not show the previous attempt's diagnostic text. */
function resetTaskProgress(taskId: string): void {
  if (progressByTask.value[taskId]) {
    const next = { ...progressByTask.value }
    delete next[taskId]
    progressByTask.value = next
  }
  clearProgressError(taskId)
  const task = tasks.value.find((item) => item.id === taskId)
  if (!task) return
  const key = progressKey(task)
  if (progressTerminalAt.value[key] !== undefined) {
    const next = { ...progressTerminalAt.value }
    delete next[key]
    progressTerminalAt.value = next
  }
  if (progressWaitSince.value[key] !== undefined) {
    const next = { ...progressWaitSince.value }
    delete next[key]
    progressWaitSince.value = next
  }
  progressClosingFetched.delete(key)
}

function progressCollapsedFor(taskId: string): boolean {
  return !!progressCollapsed.value[taskId]
}

function toggleProgress(taskId: string): void {
  progressCollapsed.value = {
    ...progressCollapsed.value,
    [taskId]: !progressCollapsed.value[taskId],
  }
}

async function fetchProgress(): Promise<void> {
  if (!active) return
  const candidates = tasks.value.filter((task) => {
    // A pending task has no current-attempt progress; the old execution id may
    // still be present after manual retry/resume. Never read or project it.
    if (task.status === 'pending') return false
    if (!task.execution?.id) return false
    if (isLiveTask(task)) return true
    const key = progressKey(task)
    const terminalDiagnostic =
      props.dialogOpen !== false
      && (task.status === 'succeeded' || task.status === 'failed')
    // The history is read once per terminal task and only while it is visible;
    // opening the task/history panel later still fetches the in-memory snapshot.
    return (
      props.dialogOpen !== false
      && !progressClosingFetched.has(key)
      && (Boolean(progressByTask.value[task.id]) || terminalDiagnostic)
    )
  })
  for (const task of candidates) {
    if (progressFetching[task.id]) continue
    const executionId = task.execution?.id
    const currentAttempt = task.execution?.attempt_no ?? null
    if (!executionId) continue
    const key = progressKey(task)
    const closing = !isLiveTask(task)
    if (!closing && progressWaitSince.value[key] === undefined) {
      progressWaitSince.value = { ...progressWaitSince.value, [key]: Date.now() }
    }
    progressFetching[task.id] = true
    try {
      const data = await apiGet<AiTaskProgress>(
        `/api/local/ai/tasks/${pathSegment(task.id)}/progress`,
      )
      if (!active) continue
      // Re-read the latest persistent task *after* the await: an execution or
      // attempt that changed while the request was in flight must win, and an
      // old response must never replace the new attempt's text.
      const current = tasks.value.find((item) => item.id === task.id)
      if (!current || current.status === 'pending') continue
      if (current.execution?.id !== executionId) continue
      const latestAttempt = current.execution?.attempt_no ?? null
      if (latestAttempt !== currentAttempt) continue
      if (data.task_id !== task.id) continue
      if (
        latestAttempt !== null &&
        data.attempt_no !== null &&
        data.attempt_no !== latestAttempt
      ) {
        continue
      }
      clearProgressError(task.id)
      if (!data.available) {
        const existing = progressByTask.value[task.id]
        if (
          !existing ||
          existing.execution_id !== executionId ||
          existing.attempt_no !== data.attempt_no
        ) {
          progressByTask.value = {
            ...progressByTask.value,
            [task.id]: {
              ...data,
              phase: 'waiting',
              execution_id: executionId,
              attempt_no: data.attempt_no ?? latestAttempt,
              receivedAt: progressWaitSince.value[key] ?? Date.now(),
            },
          }
        }
        continue
      }
      if (data.execution_id !== executionId) continue
      const existing = progressByTask.value[task.id]
      const sameAttempt =
        existing !== undefined &&
        existing.execution_id === data.execution_id &&
        existing.attempt_no === data.attempt_no
      if (sameAttempt && data.seq < existing.seq) {
        continue
      }
      let elapsed = data.elapsed_ms
      let lastAge = data.last_data_age_ms
      const frozenAt = progressTerminalAt.value[key]
      if (closing && existing && frozenAt !== undefined) {
        const extra = Math.max(0, frozenAt - existing.receivedAt)
        elapsed = Math.max(elapsed, existing.elapsed_ms + extra)
        if (lastAge === null && existing.last_data_age_ms !== null) {
          lastAge = existing.last_data_age_ms + extra
        } else if (lastAge !== null && existing.last_data_age_ms !== null) {
          lastAge = Math.max(lastAge, existing.last_data_age_ms + extra)
        }
      }
      progressByTask.value = {
        ...progressByTask.value,
        [task.id]: {
          ...data,
          elapsed_ms: elapsed,
          last_data_age_ms: lastAge,
          receivedAt: Date.now(),
        },
      }
    } catch {
      // A progress read failure keeps the already shown text; it never changes
      // the task state and never triggers a provider request.
      const current = tasks.value.find((item) => item.id === task.id)
      if (current && current.status !== 'pending') {
        progressError.value = { ...progressError.value, [task.id]: true }
      }
    } finally {
      delete progressFetching[task.id]
      if (closing) progressClosingFetched.add(key)
    }
  }
}

const orderedTasks = computed(() =>
  [...tasks.value].sort((a, b) => {
    const left = a.created_at ?? ''
    const right = b.created_at ?? ''
    if (left === right) return a.id < b.id ? 1 : -1
    return left < right ? 1 : -1
  }),
)
const liveCount = computed(() => tasks.value.filter((task) => isLiveTask(task)).length)
const latestByType = computed(() => {
  const out: Record<string, AiTask | undefined> = {}
  for (const task of orderedTasks.value) {
    if (!out[task.task_type]) out[task.task_type] = task
  }
  return out
})

function inlineTitle(task: AiTask): string {
  const label = TASK_TYPE_LABELS[task.task_type] ?? task.task_type
  if (task.task_type === 'daily_other_activities' && task.input_summary.target_section) {
    return `${label} · ${otherSectionLabel(task.input_summary.target_section)}`
  }
  return label
}

function inlineDetail(task: AiTask): string {
  const parts: string[] = []
  if (task.input_summary.target_grade) {
    parts.push(`目标${GRADE_LABELS[task.input_summary.target_grade] ?? task.input_summary.target_grade}`)
  }
  if (task.input_summary.content_version !== null) {
    parts.push(`内容版本 v${task.input_summary.content_version}`)
  }
  if (task.status === 'retry_wait') {
    if (task.reason) parts.push(taskReasonLabel(task.reason))
    parts.push('首次失败后自动重试一次，不会自动发起第三次')
  } else if (task.status === 'failed' && task.reason) {
    parts.push(taskReasonLabel(task.reason))
  } else if (task.status === 'outcome_unknown') {
    parts.push('请求可能已发送；不会自动重发')
  }
  return parts.join(' · ')
}

function inlineActions(task: AiTask): AiInlineItem['actions'] {
  const actions: NonNullable<AiInlineItem['actions']> = []
  if (pendingActions.value[task.id]) {
    actions.push({ key: 'query-action', label: '查询提交结果' })
    actions.push({ key: 'resubmit-action', label: '重试原提交' })
    return actions
  }
  if (task.allowed_actions.includes('cancel') && isLiveTask(task)) {
    actions.push({ key: 'cancel', label: '取消' })
  }
  if (task.allowed_actions.includes('resume')) {
    actions.push({ key: 'resume', label: '继续' })
  }
  if (
    task.status === 'failed'
    && task.allowed_actions.includes('retry')
    && !!task.execution?.id
  ) {
    actions.push({
      key: 'retry',
      label:
        ackPending.value === task.id && task.retry_requires_ack
          ? '确认可能重复计费并重试'
          : '手动重试',
      kind: 'danger',
    })
  }
  if (task.status === 'outcome_unknown') {
    actions.push({ key: 'open-tasks', label: '核对回执' })
  }
  return actions
}

function inlineSummary(task: AiTask): string {
  if (task.status === 'succeeded' && task.candidate_id) {
    return '候选已生成；成功结果按当前草稿状态自动填入，未填入时会保留原编辑与恢复入口。'
  }
  if (task.status === 'retry_wait') {
    return '本次未生成候选，正在用同一输入自动重试；请勿重复提交。'
  }
  if (task.status === 'failed') {
    return '当前正文、输入与已保存版本已保留；手动重试会发起新的请求。'
  }
  if (task.status === 'outcome_unknown') {
    return '无法确认供应商是否已处理；请先核对回执，避免重复计费。'
  }
  if (task.status === 'paused') {
    return '任务已暂停，尚未自动重发；查看原因后再决定是否继续。'
  }
  if (task.status === 'cancelled') {
    return '任务已取消；当前正文、输入与已保存版本保持不变。'
  }
  return ''
}

/**
 * The inline stack shows every live task (concurrent work is never hidden) and
 * only terminal tasks that this page accepted or watched finish. A page reopen
 * therefore exposes running work, while old history does not pop over the page.
 */
const inlineTasks = computed(() =>
  orderedTasks.value
    .filter((task) =>
      isLiveTask(task)
      || inlineRecent.value[task.id]
      || seenLiveTasks.has(task.id)
      || observedReflectionTaskId.value === task.id,
    )
    .filter((task) => !inlineDismissed.value[task.id])
    .slice(0, 4),
)

const inlineItems = computed<AiInlineItem[]>(() =>
  inlineTasks.value.map((task) => ({
    key: task.id,
    title: inlineTitle(task),
    phase: progressFor(task)?.phase ?? task.status,
    status: task.status,
    detail: inlineDetail(task),
    summary: inlineSummary(task),
    elapsedSeconds: progressFor(task) ? progressElapsedFor(task) : undefined,
    attemptNo: task.execution?.attempt_no ?? null,
    reasoning: progressTextFor(task) || undefined,
    reasoningTruncated: progressTruncatedFor(task),
    reasoningUnavailable: inlineReasoningUnavailable(task),
    actions: inlineActions(task),
    dismissible: !isLiveTask(task),
  })),
)

function inlineReasoningUnavailable(task: AiTask): boolean {
  if (progressError.value[task.id]) return true
  const progress = progressFor(task)
  if (!progress) return false
  return !progress.available && !isLiveTask(task)
}

function dismissInline(taskId: string): void {
  inlineDismissed.value = { ...inlineDismissed.value, [taskId]: true }
}

async function onInlineAction(taskId: string, action: string): Promise<void> {
  const task = tasks.value.find((item) => item.id === taskId)
  if (!task) return
  if (action === 'cancel' || action === 'resume' || action === 'retry') {
    await runAction(taskId, action)
    return
  }
  if (action === 'query-action') {
    await queryAction(taskId)
    return
  }
  if (action === 'resubmit-action') {
    await resubmitAction(taskId)
    return
  }
  if (action === 'open-tasks') {
    emit('update:dialogOpen', true)
  }
}
/** Any unresolved (or in-flight) write: leaving must not lose its key. */
const panelBusy = computed(
  () =>
    Object.keys(pendingCreates.value).length > 0 ||
    Object.keys(pendingActions.value).length > 0 ||
    Object.values(creating.value).some(Boolean) ||
    Object.keys(actionBusy.value).length > 0,
)
watch(panelBusy, (value) => emit('draft-active', value), { immediate: true })

function pageHidden(): boolean {
  try {
    return typeof document !== 'undefined' && document.hidden === true
  } catch {
    return false
  }
}

function putTask(task: AiTask): void {
  const index = tasks.value.findIndex((item) => item.id === task.id)
  if (index >= 0) {
    const next = [...tasks.value]
    next[index] = task
    tasks.value = next
  } else {
    tasks.value = [...tasks.value, task]
  }
}

/** The editor owns reflection creation; this panel owns its existing read-only polling. */
function observeReflectionTask(task: AiTask): boolean {
  if (!active || task.plan_id !== props.planId || task.task_type !== 'daily_reflection_generate' || !task.id) {
    return false
  }
  // An older list request must not erase a task just accepted by the editor.
  refreshSeq += 1
  observedReflectionTaskId.value = task.id
  inlineRecent.value = { ...inlineRecent.value, [task.id]: true }
  inlineDismissed.value = { ...inlineDismissed.value, [task.id]: false }
  putTask(task)
  const key = progressKey(task)
  if (task.status === 'pending' && pendingSince.value[key] === undefined) {
    pendingSince.value = { ...pendingSince.value, [key]: Date.now() }
  }
  if (isLiveTask(task) && progressWaitSince.value[key] === undefined) {
    progressWaitSince.value = { ...progressWaitSince.value, [key]: Date.now() }
  }
  emit('reflection-updated', task)
  void fetchProgress()
  schedulePoll()
  return true
}

/** Announce one succeeded other-activities task, exactly once. */
function announceOtherTask(task: AiTask): void {
  if (
    task.task_type !== 'daily_other_activities' ||
    task.status !== 'succeeded' ||
    !task.candidate_id ||
    announcedOtherCandidates.has(task.id)
  ) {
    return
  }
  announcedOtherCandidates.add(task.id)
  emit('other-generated', task)
}

function announceSplitTask(task: AiTask): void {
  if (
    task.task_type !== 'daily_lesson_split' ||
    task.status !== 'succeeded' ||
    !task.candidate_id ||
    announcedSplitCandidates.has(task.id)
  ) {
    return
  }
  announcedSplitCandidates.add(task.id)
  emit('split-generated', task)
}

/**
 * A successful create/recovery response is an acceptance by *this page*, even
 * when the task is already succeeded before the first refresh. Mark it before
 * any poll so the live→succeeded transition cannot be missed; a merely
 * historical succeeded row loaded at mount never passes through here.
 */
function trackAcceptedTask(task: AiTask): void {
  inlineRecent.value = { ...inlineRecent.value, [task.id]: true }
  inlineDismissed.value = { ...inlineDismissed.value, [task.id]: false }
  if (task.task_type === 'daily_other_activities') {
    seenLiveTasks.add(task.id)
    announceOtherTask(task)
  } else if (task.task_type === 'daily_lesson_split') {
    seenLiveTasks.add(task.id)
    announceSplitTask(task)
  } else if (task.task_type === 'daily_process_adapt') {
    seenLiveTasks.add(task.id)
    emit('adapt-updated', task)
  }
}

function requestId(): string {
  return crypto.randomUUID()
}

/** True only when the live form still has input that was not in the save. */
function formStillDirty(): boolean {
  try {
    return props.hasUnsavedChanges?.() === true
  } catch {
    return false
  }
}

function tasksUrl(cursor: string | null): string {
  let query = `plan_id=${encodeURIComponent(props.planId)}&limit=${PAGE_LIMIT}`
  if (cursor) query += `&cursor=${encodeURIComponent(cursor)}`
  return `/api/local/ai/tasks?${query}`
}

async function refresh(): Promise<void> {
  const seq = ++refreshSeq
  const collected: AiTask[] = []
  let cursor: string | null = null
  try {
    // Traverse every page (no silent cap): a newer live task beyond the first
    // pages must stay visible and polled; the loaded history is kept in full.
    do {
      const data: AiTaskList = await apiGet<AiTaskList>(tasksUrl(cursor))
      if (seq !== refreshSeq) return
      collected.push(...data.items)
      cursor = data.next_cursor
    } while (cursor)
    if (seq !== refreshSeq) return
    tasks.value = collected
    const reflection = collected.find((task) => task.id === observedReflectionTaskId.value
      && task.plan_id === props.planId && task.task_type === 'daily_reflection_generate')
    if (reflection) emit('reflection-updated', reflection)
    // Direct-fill / follow-up only for a task this page itself accepted
    // (create or receipt recovery), never for a live row merely loaded from
    // history. A page reopened on an old running task must not gain automatic
    // chain rights from read-only polling.
    for (const task of collected) {
      if (isLiveTask(task)) {
        if (task.task_type === 'daily_process_adapt') emit('adapt-updated', task)
        continue
      }
      if (!seenLiveTasks.has(task.id)) continue
      if (task.task_type === 'daily_other_activities') announceOtherTask(task)
      else if (task.task_type === 'daily_lesson_split') announceSplitTask(task)
      else if (task.task_type === 'daily_process_adapt') {
        emit('adapt-updated', task)
      }
    }
    // Stable wait start per live task/execution/attempt: a missing progress
    // snapshot must not reset the visible elapsed time on every render.
    const starts = { ...progressWaitSince.value }
    const liveKeys = new Set<string>()
    for (const task of tasks.value) {
      if (isLiveTask(task)) {
        const key = progressKey(task)
        liveKeys.add(key)
        if (starts[key] === undefined) starts[key] = Date.now()
      }
    }
    for (const key of Object.keys(starts)) {
      if (!liveKeys.has(key)) delete starts[key]
    }
    progressWaitSince.value = starts
    // On the first observation of a terminal task, freeze the last displayed
    // elapsed value at this instant. A later one-shot closing snapshot may
    // raise it to the authoritative final value, but a failed GET never makes
    // the timer jump backwards or restart.
    const terminalAt = { ...progressTerminalAt.value }
    const pending = { ...pendingSince.value }
    const statuses = { ...lastTaskStatus.value }
    const taskKeys = new Set<string>()
    const taskIds = new Set<string>()
    for (const task of tasks.value) {
      const key = progressKey(task)
      taskKeys.add(key)
      taskIds.add(task.id)
      const previousStatus = statuses[task.id]
      if (isLiveStatus(previousStatus) && !isLiveTask(task)) {
        inlineRecent.value = { ...inlineRecent.value, [task.id]: true }
      }
      if (isLiveTask(task) && inlineDismissed.value[task.id]) {
        inlineDismissed.value = { ...inlineDismissed.value, [task.id]: false }
      }
      if (task.status === 'pending') {
        if (previousStatus !== 'pending' || pending[key] === undefined) {
          pending[key] = Date.now()
        }
      } else {
        delete pending[key]
      }
      statuses[task.id] = task.status
      if (isLiveTask(task)) {
        delete terminalAt[key]
        progressClosingFetched.delete(key)
      } else if (
        progressByTask.value[task.id] &&
        terminalAt[key] === undefined
      ) {
        terminalAt[key] = Date.now()
      }
    }
    for (const key of Object.keys(terminalAt)) {
      if (!taskKeys.has(key)) delete terminalAt[key]
    }
    for (const key of Object.keys(pending)) {
      if (!taskKeys.has(key)) delete pending[key]
    }
    for (const id of Object.keys(statuses)) {
      if (!taskIds.has(id)) delete statuses[id]
    }
    for (const key of Array.from(progressClosingFetched)) {
      if (!taskKeys.has(key)) progressClosingFetched.delete(key)
    }
    progressTerminalAt.value = terminalAt
    pendingSince.value = pending
    lastTaskStatus.value = statuses
    errorText.value = ''
  } catch (err) {
    if (seq !== refreshSeq) return
    // A partial read never shrinks the visible list or hides a live task: keep
    // the previously loaded tasks and surface the transport error.
    if (err instanceof ApiError) errorText.value = err.message
  }
}

function stopPolling(): void {
  if (pollTimer !== null) {
    clearTimeout(pollTimer)
    pollTimer = null
  }
}

function schedulePoll(): void {
  stopPolling()
  if (!active || liveCount.value === 0) return
  const delay = pageHidden() ? props.pollHiddenMs ?? 5000 : props.pollVisibleMs ?? 2000
  pollTimer = setTimeout(async () => {
    await refresh()
    void fetchProgress()
    schedulePoll()
  }, delay)
}

async function afterMutation(): Promise<void> {
  await refresh()
  void fetchProgress()
  schedulePoll()
}

async function loadGuidanceStatus(): Promise<void> {
  try {
    const data = await apiGet<PromptList>('/api/local/ai/prompts')
    const status: Record<string, 'default' | 'custom' | 'unknown'> = {}
    for (const prompt of data.items) {
      const usingDefault = prompt.fields.every(
        (field) => (prompt.guidance[field.key] ?? field.default_text) === field.default_text,
      )
      status[prompt.task_type] = usingDefault ? 'default' : 'custom'
    }
    guidanceStatus.value = status
  } catch {
    guidanceStatus.value = {}
  }
}

function blockedReason(
  taskType: TaskType,
  targetSection: OtherSection | null = null,
): string | null {
  if (props.frozen) return '窗口正在关闭，暂不能发起新的 AI 任务'
  if (pendingCreates.value[taskType]) return '存在未决提交：请先查询提交结果'
  if (taskType === 'daily_lesson_split' && !props.hasRaw) {
    return '原始教案为空：请先填写或粘贴原文再拆分'
  }
  if (taskType === 'daily_process_adapt' && !props.hasProcess) {
    return '集体活动过程为空：请先填写过程再调整'
  }
  if (taskType === 'daily_process_adapt' && props.hasSplitBaseline === false) {
    return '请先采用并保存教案拆分结果，再发起过程适龄调整'
  }
  const existing = tasks.value.find(
    (task) => task.task_type === taskType && isLiveTask(task),
  )
  if (existing) return '该类型已有任务进行中：请先查询或等待当前任务结束'
  return null
}

async function submitCreate(
  taskType: TaskType,
  requestIdValue: string,
  body: Record<string, unknown>,
): Promise<AiTask | null> {
  try {
    const created = await apiPost<AiTask>(
      `/api/daily-plans/${pathSegment(props.planId)}/ai-tasks`,
      body,
    )
    putTask(created)
    trackAcceptedTask(created)
    void fetchProgress()
    schedulePoll()
    return created
  } catch (err) {
    if (isIndeterminate(err)) {
      // Keep the complete original context; never rebuild or re-key.
      pendingCreates.value = { ...pendingCreates.value, [taskType]: { requestId: requestIdValue, body } }
      createError.value = {
        ...createError.value,
        [taskType]: '提交结果未知：请查询提交结果，或用同一请求 ID 与请求体重试原提交',
      }
      return null
    }
    handleCreateError(taskType, err)
    return null
  }
}

interface TriggerOptions {
  targetSection?: OtherSection | null
  instruction?: string
}

async function trigger(
  taskType: TaskType,
  options: TriggerOptions = {},
): Promise<AiTask | null> {
  // The teacher clicked a visible generation entry: expose its section/state
  // before any await so a slow save, blocked reason or async error stays in
  // context. This is a UI notification only; guards and callbacks are unchanged.
  otherSection.value = options.targetSection ?? null
  otherInstruction.value = options.instruction ?? ''
  emit('action-start', taskType)
  if (creating.value[taskType]) return null
  if (pendingCreates.value[taskType]) {
    createError.value = {
      ...createError.value,
      [taskType]: '存在未决提交：请先查询提交结果，或重试原提交（同一请求 ID 与请求体）',
    }
    return null
  }
  const blocked = blockedReason(taskType, options.targetSection ?? null)
  if (blocked) {
    createError.value = { ...createError.value, [taskType]: blocked }
    return null
  }
  const planAtStart = props.planId
  const createSeq = ++operationSeq
  creating.value = { ...creating.value, [taskType]: true }
  createError.value = { ...createError.value, [taskType]: '' }
  try {
    const outcome = await props.saveCurrent()
    if (createSeq !== operationSeq) return null
    if (props.frozen) {
      createError.value = { ...createError.value, [taskType]: '窗口正在关闭：未发起 AI 任务' }
      return null
    }
    if (props.planId !== planAtStart) return null
    if (outcome !== 'saved' && outcome !== 'unchanged') {
      createError.value = {
        ...createError.value,
        [taskType]: '正文未保存成功：未发起 AI 任务，请先处理保存结果',
      }
      return null
    }
    await nextTick()
    if (createSeq !== operationSeq) return null
    if (props.frozen || props.planId !== planAtStart) {
      createError.value = { ...createError.value, [taskType]: '窗口正在关闭：未发起 AI 任务' }
      return null
    }
    if (formStillDirty()) {
      createError.value = {
        ...createError.value,
        [taskType]:
          '保存完成时仍有新的未保存输入：本次未发起 AI 任务，当前输入已保留；请先保存后再生成',
      }
      return null
    }
    const rid = requestId()
    const body: Record<string, unknown> = {
      request_id: rid,
      task_type: taskType,
      expected_content_version: props.contentVersion,
      target_grade: targetGrade.value,
    }
    if (taskType === 'daily_other_activities' && options.targetSection) {
      body.target_section = options.targetSection
    }
    if (options.instruction?.trim()) {
      body.revision_instruction = options.instruction.trim()
    }
    return await submitCreate(taskType, rid, body)
  } finally {
    creating.value = { ...creating.value, [taskType]: false }
  }
}

async function triggerOtherSection(
  section: OtherSection,
  instruction = '',
): Promise<AiTask | null> {
  return await trigger('daily_other_activities', {
    targetSection: section,
    instruction,
  })
}

/** Continue directly from an unsaved split candidate; never save it first. */
async function continueAfterSplit(
  input: SplitAdaptContinuation,
  isCurrent: () => boolean,
): Promise<AiTask | null> {
  const taskType = 'daily_process_adapt'
  if (
    !active || creating.value[taskType] || pendingCreates.value[taskType]
    || !isCurrent()
    || props.planId !== input.planId || props.contentVersion !== input.contentVersion
  ) return null
  const existing = tasks.value.find(
    (task) => task.task_type === taskType && isLiveTask(task),
  )
  if (existing) {
    createError.value = {
      ...createError.value,
      [taskType]: '已有一个适龄任务进行中：请先查询原任务',
    }
    return null
  }
  if (props.frozen) return null
  creating.value = { ...creating.value, [taskType]: true }
  createError.value = { ...createError.value, [taskType]: '' }
  try {
    const rid = requestId()
    return await submitCreate(taskType, rid, {
      request_id: rid,
      task_type: taskType,
      expected_content_version: input.contentVersion,
      target_grade: input.targetGrade,
      source_candidate_id: input.sourceCandidateId,
      ...(input.revisionInstruction?.trim()
        ? { revision_instruction: input.revisionInstruction.trim() }
        : {}),
    })
  } finally {
    creating.value = { ...creating.value, [taskType]: false }
  }
}

async function queryCreate(taskType: TaskType): Promise<void> {
  const pending = pendingCreates.value[taskType]
  if (!pending) return
  const query = await queryAiReceipt(pending.requestId)
  // A late receipt must never overwrite a newer operation for this task type.
  if (pendingCreates.value[taskType]?.requestId !== pending.requestId) return
  if (query.state === 'found') {
    const recovered = query.result as unknown as AiTask
    putTask(recovered)
    // A receipt recovered for this pending create is still an acceptance by
    // this page: it must notify even when the original task already finished
    // before the first poll.
    trackAcceptedTask(recovered)
    clearPendingCreate(taskType)
    createError.value = { ...createError.value, [taskType]: '' }
    schedulePoll()
    return
  }
  createError.value = { ...createError.value, [taskType]: receiptMessage(query) }
}

/** Explicitly re-submit the SAME request id + full body (engineering §5.1). */
async function resubmitCreate(taskType: TaskType): Promise<void> {
  const pending = pendingCreates.value[taskType]
  if (!pending || creating.value[taskType] || props.frozen) return
  creating.value = { ...creating.value, [taskType]: true }
  createError.value = { ...createError.value, [taskType]: '' }
  try {
    const ok = await submitCreate(taskType, pending.requestId, pending.body)
    if (ok) {
      clearPendingCreate(taskType)
    } else if (pendingCreates.value[taskType]) {
      // The resubmit was definitely refused (e.g. the executor is unavailable),
      // but that only proves THIS attempt was rejected — it does not prove the
      // ORIGINAL request did not commit concurrently. Keep the key/body and ask
      // the teacher to verify the original result first.
      const base = createError.value[taskType] || ''
      createError.value = {
        ...createError.value,
        [taskType]: base
          ? `${base}（原请求结果仍待核对，请先查询提交结果）`
          : '原请求结果仍待核对，请先查询提交结果',
      }
    }
  } finally {
    creating.value = { ...creating.value, [taskType]: false }
  }
}

function clearPendingCreate(taskType: TaskType): void {
  const next = { ...pendingCreates.value }
  delete next[taskType]
  pendingCreates.value = next
}

function handleCreateError(taskType: TaskType, err: unknown): void {
  if (err instanceof ApiError) {
    if (err.code === 'AI_NOT_CONFIGURED') {
      createError.value = {
        ...createError.value,
        [taskType]: '尚未配置可用的 AI 地址、模型与密钥：请在设置中完成后再试',
      }
    } else if (err.code === 'AI_TASK_ACTIVE') {
      createError.value = { ...createError.value, [taskType]: '该类型已有任务进行中：已刷新任务状态' }
      void refresh()
    } else {
      createError.value = { ...createError.value, [taskType]: err.message }
    }
  } else {
    createError.value = { ...createError.value, [taskType]: `发起任务失败：${String(err)}` }
  }
}

function actionAllowed(task: AiTask, action: string): boolean {
  return task.allowed_actions.includes(action)
}

function buildActionBody(task: AiTask, kind: 'cancel' | 'resume' | 'retry'): Record<string, unknown> {
  const body: Record<string, unknown> = { request_id: requestId() }
  if (kind === 'retry') {
    body.expected_execution_id = task.execution?.id ?? ''
    body.ack_duplicate_cost = task.retry_requires_ack
  } else {
    body.expected_execution_id = task.execution?.id ?? null
  }
  return body
}

async function submitAction(
  taskId: string,
  kind: 'cancel' | 'resume' | 'retry',
  body: Record<string, unknown>,
): Promise<boolean> {
  try {
    const updated = await apiPost<AiTask>(
      `/api/local/ai/tasks/${pathSegment(taskId)}/${kind}`,
      body,
    )
    // An explicit retry/resume starts a new activity on the same task row; the
    // previous execution's diagnostic text must never survive into it.
    if (kind === 'retry' || kind === 'resume') resetTaskProgress(taskId)
    putTask(updated)
    await afterMutation()
    return true
  } catch (err) {
    if (isIndeterminate(err)) {
      pendingActions.value = {
        ...pendingActions.value,
        [taskId]: { kind, requestId: String(body.request_id), body },
      }
      actionError.value = {
        ...actionError.value,
        [taskId]: '操作结果未知：请查询提交结果，或重试原提交（同一请求 ID 与请求体）',
      }
      return false
    }
    handleActionError(taskId, err)
    return false
  }
}

async function runAction(taskId: string, kind: 'cancel' | 'resume' | 'retry'): Promise<void> {
  if (actionBusy.value[taskId] || pendingActions.value[taskId]) return
  const task = tasks.value.find((item) => item.id === taskId)
  if (!task) return
  if (props.frozen) {
    actionError.value = { ...actionError.value, [taskId]: '窗口正在关闭：未执行任务操作' }
    return
  }
  if (!actionAllowed(task, kind)) {
    actionError.value = { ...actionError.value, [taskId]: '该操作当前不可用：已刷新任务状态' }
    void refresh()
    return
  }
  if (
    kind === 'retry'
    && (task.status === 'outcome_unknown' || task.retry_requires_ack)
    && ackPending.value !== taskId
  ) {
    // Only an unknown/possibly-processed result needs a second explicit risk
    // acknowledgement. A definite failed task's “手动重试” executes on this
    // click; the inline card already states that it starts a new request.
    ackPending.value = taskId
    return
  }
  ackPending.value = null
  const body = buildActionBody(task, kind)
  actionBusy.value = { ...actionBusy.value, [taskId]: kind }
  actionError.value = { ...actionError.value, [taskId]: '' }
  try {
    await submitAction(taskId, kind, body)
  } finally {
    const next = { ...actionBusy.value }
    delete next[taskId]
    actionBusy.value = next
  }
}

async function queryAction(taskId: string): Promise<void> {
  const pending = pendingActions.value[taskId]
  if (!pending) return
  const query = await queryAiReceipt(pending.requestId)
  if (pendingActions.value[taskId]?.requestId !== pending.requestId) return
  if (query.state === 'found') {
    const recovered = query.result as unknown as AiTask
    // A recovered retry/resume receipt is still the start of a new activity;
    // never leave the previous attempt's diagnostic text under it.
    if (pending.kind === 'retry' || pending.kind === 'resume') {
      resetTaskProgress(taskId)
    }
    putTask(recovered)
    deletePendingAction(taskId)
    actionError.value = { ...actionError.value, [taskId]: '' }
    await afterMutation()
    return
  }
  actionError.value = { ...actionError.value, [taskId]: receiptMessage(query) }
}

async function resubmitAction(taskId: string): Promise<void> {
  const pending = pendingActions.value[taskId]
  if (!pending || actionBusy.value[taskId] || props.frozen) return
  actionBusy.value = { ...actionBusy.value, [taskId]: pending.kind }
  actionError.value = { ...actionError.value, [taskId]: '' }
  try {
    const ok = await submitAction(taskId, pending.kind as 'cancel' | 'resume' | 'retry', pending.body)
    if (ok) deletePendingAction(taskId)
  } finally {
    const next = { ...actionBusy.value }
    delete next[taskId]
    actionBusy.value = next
  }
}

function deletePendingAction(taskId: string): void {
  const next = { ...pendingActions.value }
  delete next[taskId]
  pendingActions.value = next
}

function handleActionError(taskId: string, err: unknown): void {
  if (err instanceof ApiError) {
    if (err.code === 'AI_RETRY_ACK_REQUIRED') {
      actionError.value = { ...actionError.value, [taskId]: '重试前需要确认可能重复处理或计费' }
    } else if (err.code === 'AI_TASK_STATE_CONFLICT') {
      actionError.value = { ...actionError.value, [taskId]: '任务状态已变化：已刷新' }
      void refresh()
    } else {
      actionError.value = { ...actionError.value, [taskId]: err.message }
    }
  } else {
    actionError.value = { ...actionError.value, [taskId]: `操作失败：${String(err)}` }
  }
}

function viewCandidate(task: AiTask): void {
  if (task.candidate_id) {
    emit(
      'open-candidate',
      task.candidate_id,
      task.task_type,
      task.task_type === 'daily_other_activities'
        ? task.input_summary.target_section ?? null
        : null,
    )
  }
}

function guidanceLabel(taskType: TaskType): string {
  const status = guidanceStatus.value[taskType]
  if (status === 'custom') return '使用个人指导'
  if (status === 'default') return '使用默认指导'
  return '指导状态未知'
}

// Terminal diagnostics are read once when the task/history panel becomes
// visible. A hidden inline panel must not keep reading old history.
watch(
  () => props.dialogOpen,
  (open) => {
    if (open === true && active) void fetchProgress()
  },
)

onMounted(() => {
  ;(window as unknown as { __d1AiTasks?: object }).__d1AiTasks = {
    tasks: () => orderedTasks.value,
    rawTasks: () => tasks.value,
    liveCount: () => liveCount.value,
    panelBusy: () => panelBusy.value,
    targetGrade: () => targetGrade.value,
    setTargetGrade: (grade: Grade) => {
      targetGrade.value = grade
    },
    errorText: () => errorText.value,
    createError: (taskType: TaskType) => createError.value[taskType] ?? '',
    actionError: (taskId: string) => actionError.value[taskId] ?? '',
    ackPending: () => ackPending.value,
    pendingCreates: () => pendingCreates.value,
    pendingActions: () => pendingActions.value,
    guidanceStatus: () => guidanceStatus.value,
    blockedReason: (taskType: TaskType, targetSection: OtherSection | null = null) =>
      blockedReason(taskType, targetSection),
    trigger: (taskType: TaskType) => trigger(taskType),
    triggerOtherSection: (section: OtherSection, instruction = '') =>
      triggerOtherSection(section, instruction),
    queryCreate: (taskType: TaskType) => queryCreate(taskType),
    resubmitCreate: (taskType: TaskType) => resubmitCreate(taskType),
    runAction: (taskId: string, kind: 'cancel' | 'resume' | 'retry') => runAction(taskId, kind),
    queryAction: (taskId: string) => queryAction(taskId),
    resubmitAction: (taskId: string) => resubmitAction(taskId),
    viewCandidate: (task: AiTask) => viewCandidate(task),
    openGuidance: (taskType: TaskType) => emit('open-guidance', taskType),
    refresh: () => refresh(),
    loadGuidanceStatus: () => loadGuidanceStatus(),
    stopPolling: () => stopPolling(),
    progress: (taskId: string) => {
      const task = tasks.value.find((item) => item.id === taskId)
      return task ? progressFor(task) : null
    },
    toggleProgress: (taskId: string) => toggleProgress(taskId),
    progressCollapsed: (taskId: string) => !!progressCollapsed.value[taskId],
    fetchProgress: () => fetchProgress(),
    progressTick: () => {
      progressNow.value = Date.now()
    },
    observeReflectionTask,
  }
  void refresh().then(() => {
    void fetchProgress()
    schedulePoll()
  })
  void loadGuidanceStatus()
  progressTimer = setInterval(() => {
    progressNow.value = Date.now()
  }, 1000)
})

onBeforeUnmount(() => {
  active = false
  refreshSeq += 1
  operationSeq += 1
  stopPolling()
  if (progressTimer !== null) {
    clearInterval(progressTimer)
    progressTimer = null
  }
  emit('draft-active', false)
  delete (window as unknown as { __d1AiTasks?: object }).__d1AiTasks
})
defineExpose({ trigger, triggerOtherSection, continueAfterSplit, observeReflectionTask })
</script>

<template>
  <AiInlineProgress
    :items="inlineItems"
    @action="onInlineAction"
    @close="dismissInline"
  />
  <div
    v-if="dialogOpen"
    class="ai-task-backdrop"
    data-d1="ai-task-backdrop"
    @click.self="emit('update:dialogOpen', false)"
  ></div>
  <el-card
    class="section"
    :class="{ 'ai-task-dialog': dialogOpen === true, 'ai-task-inline-hidden': dialogOpen === false }"
    :role="dialogOpen === true ? 'dialog' : undefined"
    :aria-modal="dialogOpen === true ? 'true' : undefined"
    data-d1="ai-tasks"
  >
    <template #header>
      <div class="head">
        <span>{{ dialogOpen ? 'AI 任务与历史' : 'AI 任务状态与历史' }}</span>
        <el-tag v-if="liveCount" size="small" type="warning">{{ liveCount }} 个进行中</el-tag>
        <el-tag v-if="panelBusy" size="small" type="danger">有未决提交</el-tag>
        <el-button
          v-if="dialogOpen"
          size="small"
          text
          data-d1="ai-task-dialog-close"
          @click="emit('update:dialogOpen', false)"
        >
          关闭
        </el-button>
      </div>
    </template>
    <div class="trigger-row">
      <label class="grade-label">本次目标年级</label>
      <el-select v-model="targetGrade" size="small" :disabled="frozen" data-d1="ai-target-grade">
        <el-option label="小班" value="small" />
        <el-option label="中班" value="middle" />
        <el-option label="大班" value="large" />
      </el-select>
      <span class="muted">默认使用本计划年级；仅影响本次候选。</span>
    </div>
    <div
      v-for="type in TASK_TYPES"
      :key="type"
      class="type-row"
      :class="{ 'type-row-teleported': !!rowTargets[type] }"
      :data-d1="`ai-row-${type}`"
    >
      <Teleport :to="rowTargets[type] ?? 'body'" :disabled="!rowTargets[type]">
        <div class="type-head">
          <strong>{{ TASK_TYPE_LABELS[type] }}</strong>
          <el-tag size="small" type="info">{{ guidanceLabel(type) }}</el-tag>
          <el-tag v-if="latestByType[type]" size="small" :type="isLiveTask(latestByType[type]!) ? 'warning' : 'info'">
            最近：{{ taskStatusLabel(latestByType[type]!.status) }}
          </el-tag>
          <el-button size="small" text data-d1="open-guidance" @click="emit('open-guidance', type)">
            查看/编辑指导
          </el-button>
        </div>
        <div class="trigger-row">
          <el-button
            v-if="!(hideOtherRow && type === 'daily_other_activities')"
            size="default"
            type="primary"
            :loading="!!creating[type]"
            :disabled="frozen || !!blockedReason(type)"
            :data-d1="`ai-trigger-${type}`"
            @click="trigger(type)"
          >
            发起{{ TASK_TYPE_LABELS[type] }}
          </el-button>
          <template v-if="pendingCreates[type]">
            <el-button size="small" type="warning" :data-d1="`ai-query-create-${type}`" @click="queryCreate(type)">
              查询提交结果
            </el-button>
            <el-button size="small" type="danger" :loading="!!creating[type]" :data-d1="`ai-resubmit-create-${type}`" @click="resubmitCreate(type)">
              重试原提交（同一请求）
            </el-button>
          </template>
          <span class="muted hint">{{ TASK_TYPE_HINTS[type] }}</span>
        </div>
        <p v-if="type === 'daily_process_adapt' && hasSplitBaseline === false" class="muted" data-d1="adapt-baseline-hint">
          请先采用并保存教案拆分结果，再发起过程适龄调整。
        </p>
        <el-alert v-if="createError[type]" type="warning" :closable="false" :title="createError[type]" />
      </Teleport>
    </div>

    <el-alert v-if="errorText" type="warning" :closable="false" class="section" data-d1="ai-task-error" :title="errorText" />

    <h4 class="history-head">任务历史（新到旧）</h4>
    <template v-for="task in orderedTasks" :key="task.id">
    <Teleport
      :to="reflectionProgressTarget || 'body'"
      :disabled="task.id !== observedReflectionTaskId || !reflectionProgressTarget"
    >
    <el-card
      shadow="never"
      class="task-card"
      data-d1="ai-task"
    >
      <div class="task-head">
        <strong>{{ TASK_TYPE_LABELS[task.task_type] }}</strong>
        <el-tag size="small" :type="isLiveTask(task) ? 'warning' : task.status === 'succeeded' ? 'success' : 'info'">
          {{ taskStatusLabel(task.status) }}
        </el-tag>
        <span v-if="task.input_summary.target_grade" class="muted">
          年级：{{ GRADE_LABELS[task.input_summary.target_grade] || task.input_summary.target_grade }}
        </span>
        <span
          v-if="task.task_type === 'daily_other_activities' && task.input_summary.target_section"
          class="muted"
        >
          栏目：{{ otherSectionLabel(task.input_summary.target_section) }}
        </span>
        <span class="muted">内容版本 v{{ task.input_summary.content_version ?? '—' }}</span>
      </div>
      <p v-if="task.reason" class="reason">{{ taskReasonLabel(task.reason) }}</p>
      <p v-if="task.input_summary.calendar_coverage_warning" class="muted">
        {{ describeCalendarWarning(task.input_summary.calendar_coverage_warning) }}
      </p>
      <div v-if="hasTaskDiagnostics(task)" class="progress-block" :data-d1="`ai-progress-${task.id}`">
        <div class="progress-head">
          <strong>{{ diagnosticPhaseText(task) }}</strong>
          <span v-if="diagnosticAttemptNo(task) !== null" class="muted">
            第 {{ diagnosticAttemptNo(task) }} 次尝试
          </span>
          <span v-else class="muted">尝试次数未知</span>
          <span v-if="diagnosticElapsed(task) !== null" class="muted">
            已等待 {{ diagnosticElapsed(task) }} 秒
          </span>
          <span v-else class="muted">耗时未知</span>
          <span v-if="isLiveTask(task) && progressLastFor(task) !== null" class="muted">
            最近数据 {{ progressLastFor(task) }} 秒前
          </span>
        </div>
        <p class="muted progress-note">
          只读诊断：阶段、尝试次数与耗时来自任务状态；供应商思考过程来自已返回的进度，不写入正文、备份或导出。
        </p>
        <div class="progress-reasoning" :data-d1="`ai-progress-reasoning-${task.id}`">
          <div class="progress-reasoning-head">
            <strong>供应商思考过程</strong>
            <span class="muted">只读 · 仅用于排查</span>
          </div>
          <pre
            v-if="progressHasText(task)"
            class="progress-text"
            :data-d1="`ai-progress-text-${task.id}`"
          >{{ progressTextFor(task) }}</pre>
          <p
            v-else
            class="muted progress-empty"
            :data-d1="`ai-progress-empty-${task.id}`"
          >
            {{ progressEmptyText(task) }}
          </p>
          <p
            v-if="progressTruncatedFor(task)"
            class="muted progress-truncated"
            :data-d1="`ai-progress-truncated-${task.id}`"
          >
            内容过长，已截断：仅显示供应商最近返回的部分。
          </p>
          <p
            v-if="progressError[task.id]"
            class="muted progress-error"
            :data-d1="`ai-progress-error-${task.id}`"
          >
            读取思考过程失败：{{ progressHasText(task) ? '显示上次已读取的内容。' : '暂无可显示内容。' }}
          </p>
        </div>
      </div>
      <el-alert
        v-if="task.status === 'outcome_unknown'"
        type="warning"
        :closable="false"
        class="section"
        title="结果不明：可能已发送。不会自动重发；如需重试必须确认可能重复处理或计费。"
      />
      <el-alert v-if="actionError[task.id]" type="warning" :closable="false" class="section" :title="actionError[task.id]" />
      <div class="actions">
        <template v-if="pendingActions[task.id]">
          <el-button size="small" type="warning" :data-d1="`ai-query-action-${task.id}`" @click="queryAction(task.id)">
            查询提交结果
          </el-button>
          <el-button size="small" type="danger" :loading="!!actionBusy[task.id]" :data-d1="`ai-resubmit-action-${task.id}`" @click="resubmitAction(task.id)">
            重试原提交（同一请求）
          </el-button>
        </template>
        <template v-else>
          <el-button
            v-if="actionAllowed(task, 'cancel')"
            size="small"
            :disabled="frozen || !!actionBusy[task.id]"
            :data-d1="`ai-cancel-${task.id}`"
            @click="runAction(task.id, 'cancel')"
          >
            取消
          </el-button>
          <el-button
            v-if="actionAllowed(task, 'resume')"
            size="small"
            :disabled="frozen || !!actionBusy[task.id]"
            @click="runAction(task.id, 'resume')"
          >
            继续
          </el-button>
          <el-button
            v-if="actionAllowed(task, 'retry')"
            size="small"
            type="warning"
            :disabled="frozen || !!actionBusy[task.id]"
            :data-d1="`ai-retry-${task.id}`"
            @click="runAction(task.id, 'retry')"
          >
            {{ ackPending === task.id ? (task.retry_requires_ack ? '确认可能重复计费并重试' : '确认新请求可能计费并重试') : '重试' }}
          </el-button>
        </template>
      </div>
    </el-card>
    </Teleport>
    </template>
    <p v-if="!orderedTasks.length" class="muted">暂无任务记录。</p>
  </el-card>
</template>

<style scoped>
.section {
  margin-top: 16px;
}
.ai-task-backdrop {
  position: fixed;
  inset: 0;
  background: rgba(0, 0, 0, 0.35);
  z-index: 1500;
}
.ai-task-inline-hidden {
  display: none;
}
.ai-task-dialog {
  position: fixed;
  z-index: 1501;
  left: 50%;
  top: 50%;
  transform: translate(-50%, -50%);
  width: min(860px, 94vw);
  max-height: 88vh;
  overflow: auto;
  margin: 0;
  background: var(--kgm-surface);
}
.head {
  display: flex;
  justify-content: space-between;
  align-items: center;
}

.trigger-row {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  margin-bottom: 8px;
}

.type-row {
  border-top: 1px dashed var(--kgm-border);
  padding-top: 8px;
  margin-bottom: 6px;
}
/* The row content lives in a #19 field anchor; keep the in-panel slot out of
   the flow (Teleport leaves only its start/end comment markers here). */
.type-row-teleported {
  display: none;
}
.type-head {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.grade-label {
  font-size: 0.85rem;
  color: var(--kgm-text);
}
.hint {
  margin: 0;
}
.history-head {
  margin: 12px 0 4px;
}
.task-card {
  margin-top: 10px;
  background: var(--kgm-bg);
}
.progress-block {
  margin: 8px 0;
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
.progress-reasoning-head {
  display: flex;
  align-items: baseline;
  gap: 8px;
  flex-wrap: wrap;
}
.progress-empty,
.progress-truncated,
.progress-error {
  margin: 4px 0 0;
}
.progress-text {
  margin: 4px 0 0;
  padding: 8px;
  max-height: 180px;
  overflow: auto;
  white-space: pre-wrap;
  word-break: break-word;
  background: var(--kgm-surface);
  border: 1px solid var(--kgm-border);
  border-radius: 4px;
  font-family: inherit;
  font-size: 0.8rem;
  line-height: 1.5;
}
.task-head {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}
.reason {
  margin: 8px 0 0;
  color: var(--kgm-warning);
}
.actions {
  display: flex;
  gap: 8px;
  margin-top: 10px;
  flex-wrap: wrap;
}
.muted {
  color: var(--kgm-muted);
  font-size: 0.85rem;
}
.muted.progress-error {
  color: var(--kgm-warning);
}
</style>
