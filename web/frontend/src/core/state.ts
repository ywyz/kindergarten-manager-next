import { contentEquals, normalizeContent, validateContent } from './content.ts'
import type { ValidationIssue } from './content.ts'
import type { ThreeWayComparison } from './diff.ts'
import type {
  ConfirmationSummary,
  Context,
  Snapshot,
  Week,
  WeekContent,
} from './types.ts'

export type ViewMode = 'overview' | 'edit'
export type OperationKind = 'save' | 'confirm'
export type OperationPhase = 'inflight' | 'unknown' | 'reconciling'

export interface OperationRecord {
  kind: OperationKind
  request_id: string
  expected_version: number
  /** 仅保存操作：点击保存那一刻提交的规范正文 */
  content?: WeekContent
  phase: OperationPhase
  error?: string
}

export type ConflictChoice = 'mine' | 'theirs'

export type ConflictState =
  | { status: 'loading' }
  | { status: 'error'; message: string }
  | {
      status: 'review'
      latest: Week
      comparison: ThreeWayComparison
      choices: Record<string, ConflictChoice>
    }

export interface SuspendedWork {
  teacher_id: string
  teacher_name: string
  class_id: string
  class_name: string
  term_id: string
  term_name: string
  week_start: string
  server: Week
  draft: WeekContent
  pending: OperationRecord | null
}

export interface SnapshotViewState {
  confirmationId: string
  status: 'loading' | 'ready' | 'error'
  snapshot: Snapshot | null
  error: string | null
}

export interface Notice {
  id: number
  kind: 'success' | 'info' | 'warning' | 'error'
  message: string
}

export interface PlanState {
  bootstrapping: boolean
  bootError: string | null

  logoutState: 'idle' | 'pending' | 'failed'
  logoutError: string | null
  revalidating: boolean
  revalidateError: string | null

  context: Context | null
  loginPending: boolean
  loginError: string | null
  loginNotice: string | null
  classPending: boolean
  classError: string | null
  stash: SuspendedWork | null

  selectedTermId: string | null
  selectedWeekStart: string | null
  loadingWeek: boolean
  loadError: string | null

  week: Week | null
  draft: WeekContent | null
  mode: ViewMode
  activeDay: number

  pending: OperationRecord | null
  conflict: ConflictState | null
  refreshing: boolean

  snapshotView: SnapshotViewState | null
  lastConfirmed: { id: string; confirmation_version: number; version: number } | null
  notice: Notice | null
}

export function createInitialState(initialMode: ViewMode = 'overview'): PlanState {
  return {
    bootstrapping: false,
    bootError: null,

    logoutState: 'idle',
    logoutError: null,
    revalidating: false,
    revalidateError: null,

    context: null,
    loginPending: false,
    loginError: null,
    loginNotice: null,
    classPending: false,
    classError: null,
    stash: null,

    selectedTermId: null,
    selectedWeekStart: null,
    loadingWeek: false,
    loadError: null,

    week: null,
    draft: null,
    mode: initialMode,
    activeDay: 0,

    pending: null,
    conflict: null,
    refreshing: false,

    snapshotView: null,
    lastConfirmed: null,
    notice: null,
  }
}

export function isDirty(state: PlanState): boolean {
  if (!state.week || !state.draft) return false
  if (state.week.class_id !== state.context?.class_id) return false
  if (state.week.term_id !== state.selectedTermId) return false
  if (state.week.week_start !== state.selectedWeekStart) return false
  return !contentEquals(state.draft, state.week.content)
}

export function isVersionConfirmed(week: Week | null | undefined, version: number): boolean {
  if (!week || !Number.isInteger(version) || version <= 0) return false
  return (week.confirmations ?? []).some((c) => c.version === version)
}

export function confirmationForVersion(
  week: Week | null | undefined,
  version: number,
): ConfirmationSummary | null {
  if (!week) return null
  return (week.confirmations ?? []).find((c) => c.version === version) ?? null
}

export function hasBlockingPending(state: PlanState): boolean {
  return state.pending !== null && state.pending.phase !== 'inflight'
}

function weekMatchesSelection(state: PlanState): boolean {
  if (!state.context || !state.context.class_id || !state.week) return false
  if (!state.selectedTermId || !state.selectedWeekStart) return false
  return (
    state.week.class_id === state.context.class_id &&
    state.week.term_id === state.selectedTermId &&
    state.week.week_start === state.selectedWeekStart
  )
}

/** 是否允许修改草稿：保存/确认请求在途时允许继续输入（结果返回时不会覆盖新输入）；结果未知或冲突时锁定。 */
export function canEditContent(state: PlanState): boolean {
  if (state.logoutState !== 'idle' || state.revalidating || state.revalidateError !== null) return false
  if (!state.context || !state.week || !state.draft) return false
  if (!weekMatchesSelection(state)) return false
  if (state.loadingWeek || state.loadError !== null) return false
  if (state.refreshing || state.conflict) return false
  if (state.pending && state.pending.phase !== 'inflight') return false
  return true
}

export function canSaveNow(state: PlanState): boolean {
  if (state.logoutState !== 'idle' || state.revalidating || state.revalidateError !== null) return false
  if (!state.context || !state.week || !state.draft) return false
  if (!weekMatchesSelection(state)) return false
  if (state.loadingWeek || state.refreshing || state.pending || state.conflict) return false
  return isDirty(state)
}

export function canConfirmNow(state: PlanState): boolean {
  if (state.logoutState !== 'idle' || state.revalidating || state.revalidateError !== null) return false
  if (!state.context || !state.week || !state.draft) return false
  if (!weekMatchesSelection(state)) return false
  if (state.loadingWeek || state.refreshing || state.pending || state.conflict) return false
  if (state.loadError !== null) return false
  if (state.week.version <= 0) return false
  if (isDirty(state)) return false
  return !isVersionConfirmed(state.week, state.week.version)
}

export function validationIssuesFor(state: PlanState): ValidationIssue[] {
  if (!state.draft || !state.week) return []
  return validateContent(normalizeContent(state.draft), state.week.week_start)
}

export function hasUnsavedRisk(state: PlanState): boolean {
  if (state.logoutState !== 'idle' || state.revalidating || state.revalidateError !== null) return true
  if (state.stash) return true
  if (!state.context) return false
  return isDirty(state) || state.pending !== null || state.conflict !== null
}

export type StatusTone = 'neutral' | 'emerald' | 'apricot' | 'amber' | 'danger' | 'working'

export interface StatusInfo {
  tone: StatusTone
  label: string
}

export function statusInfo(state: PlanState): StatusInfo {
  if (state.loadingWeek) return { tone: 'working', label: '正在载入…' }
  if (state.pending) {
    if (state.pending.phase === 'inflight') {
      return {
        tone: 'working',
        label: state.pending.kind === 'save' ? '保存中…' : '确认中…',
      }
    }
    if (state.pending.phase === 'reconciling') return { tone: 'working', label: '正在核实结果…' }
    return { tone: 'amber', label: '结果待核实' }
  }
  if (state.conflict) return { tone: 'danger', label: '版本冲突 · 待处理' }
  if (state.refreshing) return { tone: 'working', label: '正在刷新…' }
  if (!state.week) return { tone: 'neutral', label: '未载入' }
  if (isDirty(state)) return { tone: 'apricot', label: '有未保存修改' }
  if (state.week.version <= 0) return { tone: 'neutral', label: '空周 · 尚未保存' }
  if (isVersionConfirmed(state.week, state.week.version)) {
    return { tone: 'emerald', label: `已确认 · v${state.week.version}` }
  }
  return { tone: 'emerald', label: `已保存 · v${state.week.version}` }
}

export function actionHint(state: PlanState): string {
  if (state.loadingWeek) return '正在载入共享周计划'
  if (state.pending) {
    if (state.pending.phase === 'inflight') {
      return state.pending.kind === 'save' ? '正在保存本次修改，请稍候' : '正在生成确认快照，请稍候'
    }
    if (state.pending.phase === 'reconciling') return '正在向服务核实上次操作结果'
    return '结果待核实，输入已保留，不会重复提交'
  }
  if (state.conflict) return '请先处理版本差异，再继续保存'
  if (state.refreshing) return '正在获取最新保存版本'
  if (!state.week) return ''
  if (state.week.version <= 0) {
    if (state.draft && isDirty(state)) {
      const issues = validationIssuesFor(state)
      if (issues.length > 0) return issues[0].message
      return '空周草稿保存在当前页面，请填写后保存，之后才能确认'
    }
    return '本周尚无已保存内容；填写并保存后才能确认'
  }
  if (isDirty(state)) {
    const issues = validationIssuesFor(state)
    if (issues.length > 0) return issues[0].message
    return '草稿仅保存在当前页面，请及时保存'
  }
  if (isVersionConfirmed(state.week, state.week.version)) {
    return `v${state.week.version} 已生成只读快照，可继续修改后再确认`
  }
  return '已保存，搭班老师主动刷新后可见；核对无误后可确认'
}
