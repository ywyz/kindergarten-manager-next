import { isWeekInTerm, localTodayIso, pickDefaultSelection } from './calendar.ts'
import {
  cloneContent,
  cloneSnapshot,
  cloneSummary,
  cloneWeek,
  contentEquals,
  mergeConfirmations,
  summaryFromSnapshot,
  toWireContent,
  upsertConfirmation,
  validateContent,
} from './content.ts'
import { compareThreeWay, mergeThreeWay } from './diff.ts'
import { createRequestId } from './id.ts'
import {
  canEditContent,
  isDirty,
  isVersionConfirmed,
  type ConflictChoice,
  type ConflictState,
  type Notice,
  type OperationRecord,
  type PlanState,
  type SuspendedWork,
  type ViewMode,
} from './state.ts'
import type {
  ConfirmationSummary,
  Context,
  DayField,
  GameEntry,
  GameKey,
  Snapshot,
  TargetSelection,
  Week,
  WeekContent,
  WeekTarget,
} from './types.ts'
import type { ApiResult, WebApi } from './web-api.ts'

export interface PlanControllerDeps {
  state: PlanState
  api: WebApi
  initialMode?: ViewMode
  newId?: () => string
  today?: () => string
}

export interface PlanController {
  bootstrap(): Promise<void>
  retryBootstrap(): Promise<void>
  login(code: string): Promise<void>
  logout(force?: boolean): Promise<void>
  retryLogout(): Promise<void>
  revalidateSession(): Promise<void>
  retryRevalidate(): Promise<void>
  discardStash(): void
  selectClass(classId: string): Promise<void>
  switchTarget(termId: string, weekStart: string, options?: { discardDraft?: boolean }): Promise<boolean>
  retryLoad(): Promise<void>
  refresh(): Promise<void>
  setMode(mode: ViewMode): void
  selectDay(index: number): void
  editDayField(index: number, field: DayField, value: string): void
  editGameName(key: GameKey, value: string): void
  editGameDate(key: GameKey, date: string | null): void
  editGameEntry(key: GameKey, entry: GameEntry | null): void
  clearGame(key: GameKey): void
  discardDraft(): void
  save(): Promise<void>
  confirm(): Promise<void>
  reconcilePending(): Promise<void>
  setConflictChoice(fieldId: string, choice: ConflictChoice): void
  setAllConflictChoices(choice: ConflictChoice): void
  applyConflictResolution(): boolean
  takeLatest(): void
  retryConflictFetch(): Promise<void>
  openSnapshot(confirmationId: string): Promise<void>
  closeSnapshot(): void
  dismissNotice(): void
  dismissLastConfirmed(): void
}

function cloneOperation(op: OperationRecord): OperationRecord {
  return {
    ...op,
    content: op.content ? cloneContent(op.content) : undefined,
  }
}

export function createPlanController(deps: PlanControllerDeps): PlanController {
  const s = deps.state
  const defaultMode: ViewMode = deps.initialMode ?? 'overview'
  const newId = deps.newId ?? createRequestId
  const todayIso = deps.today ?? localTodayIso
  let noticeSeq = 0
  let contextEpoch = 0
  let loadSeq = 0
  let bootInFlight = false
  let logoutAttempt = 0
  const history = new Map<string, ConfirmationSummary[]>()
  let historyOwner: string | null = null

  function isModalBlocked(): boolean {
    return s.logoutState !== 'idle' || s.revalidating || s.revalidateError !== null
  }

  function setNotice(kind: Notice['kind'], message: string): void {
    noticeSeq += 1
    s.notice = { id: noticeSeq, kind, message }
  }

  function targetKeyOf(target: WeekTarget): string {
    return `${target.class_id}|${target.term_id}|${target.week_start}`
  }

  function selectedTarget(): WeekTarget | null {
    const context = s.context
    if (!context || !context.class_id || !s.selectedTermId || !s.selectedWeekStart) return null
    return {
      class_id: context.class_id,
      term_id: s.selectedTermId,
      week_start: s.selectedWeekStart,
    }
  }

  function isTargetAvailable(context: Context, termId: string, weekStart: string): boolean {
    if (!context.class_id) return false
    const term = context.terms.find((item) => item.term_id === termId)
    return Boolean(term && isWeekInTerm(term, weekStart))
  }

  function ensureHistoryOwner(teacherId: string): void {
    if (historyOwner !== teacherId) {
      history.clear()
      historyOwner = teacherId
    }
  }

  /** 本次运行内按“班级 + 学期 + 周”合并已见确认摘要；内容仍由上游响应提供。 */
  function recordHistory(target: WeekTarget, summaries: ConfirmationSummary[]): ConfirmationSummary[] {
    const key = targetKeyOf(target)
    const merged = mergeConfirmations(history.get(key) ?? [], summaries ?? [])
    history.set(key, merged)
    return merged
  }

  function applyWeekFromServer(target: WeekTarget, week: Week): Week {
    const merged = recordHistory(target, week.confirmations ?? [])
    const copy = cloneWeek(week)
    copy.confirmations = merged
    return copy
  }

  function buildReview(baseServer: Week, latest: Week, draft: WeekContent): ConflictState {
    const weekStart = latest.week_start || baseServer.week_start
    return {
      status: 'review',
      latest: cloneWeek(latest),
      comparison: compareThreeWay(baseServer.content, draft, latest.content, weekStart),
      choices: {},
    }
  }

  function clearPlanData(): void {
    s.week = null
    s.draft = null
    s.activeDay = 0
    s.mode = defaultMode
    s.pending = null
    s.conflict = null
    s.refreshing = false
    s.loadingWeek = false
    s.loadError = null
    s.snapshotView = null
    s.lastConfirmed = null
    s.notice = null
  }

  function installPlan(week: Week, draft: WeekContent): void {
    s.week = cloneWeek(week)
    s.draft = cloneContent(draft)
    s.activeDay = 0
    s.mode = defaultMode
    s.pending = null
    s.conflict = null
    s.refreshing = false
    s.loadingWeek = false
    s.loadError = null
    s.snapshotView = null
    s.lastConfirmed = null
    s.classError = null
    s.classPending = false
  }

  function initFresh(week: Week): void {
    installPlan(week, week.content)
    s.notice = null
    s.lastConfirmed = null
  }

  function returnToLoginWithStash(message: string, stash: SuspendedWork | null): void {
    contextEpoch += 1
    loadSeq += 1
    if (stash) s.stash = stash
    s.context = null
    s.selectedTermId = null
    s.selectedWeekStart = null
    clearPlanData()
    s.classPending = false
    s.classError = null
    s.loginPending = false
    s.loginError = null
    s.loginNotice = message
    s.bootstrapping = false
    s.bootError = null
    s.logoutState = 'idle'
    s.logoutError = null
    s.revalidating = false
    s.revalidateError = null
  }

  /**
   * 401 会话失效：把尚未保存的草稿 / 待核实的原操作留在内存中的 stash，
   * 回到登录页；只有重新登录同一教师且同一班级、周次可用时才恢复。
   */
  function handleUnauthorized(message = '会话已过期，请重新登录。'): void {
    if (s.logoutState !== 'idle' || s.revalidating) return
    const context = s.context
    let stash: SuspendedWork | null = null
    if (context && context.class_id && s.week && s.draft && s.selectedTermId && s.selectedWeekStart) {
      const dirty = isDirty(s)
      let stashPending: OperationRecord | null = null
      if (s.pending) {
        stashPending = cloneOperation(s.pending)
        if (stashPending.phase === 'reconciling') stashPending.phase = 'unknown'
        else if (stashPending.phase === 'inflight') stashPending = null
      }
      if (dirty || stashPending) {
        stash = {
          teacher_id: context.teacher_id,
          teacher_name: context.name,
          class_id: context.class_id,
          class_name: s.week.class_name || context.class_name || '',
          term_id: s.selectedTermId,
          term_name: s.week.term_name || '',
          week_start: s.selectedWeekStart,
          server: cloneWeek(s.week),
          draft: cloneContent(s.draft),
          pending: stashPending,
        }
      }
    }
    returnToLoginWithStash(message, stash ?? s.stash)
  }

  async function resumeStash(
    context: Context,
    fetchedBase: Week,
    stash: SuspendedWork,
    target: WeekTarget,
  ): Promise<void> {
    const draft = cloneContent(stash.draft)
    const oldServer = cloneWeek(stash.server)
    const csrf = context.csrf
    const epoch = contextEpoch
    s.context = context

    const combined = recordHistory(target, [
      ...(stash.server.confirmations ?? []),
      ...(fetchedBase.confirmations ?? []),
    ])
    const fetched = cloneWeek(fetchedBase)
    fetched.confirmations = combined
    oldServer.confirmations = mergeConfirmations(oldServer.confirmations, combined)

    if (stash.pending) {
      const pending: OperationRecord = { ...cloneOperation(stash.pending), phase: 'unknown' }
      const res = await deps.api.getOperation(csrf, target, pending.request_id)
      if (epoch !== contextEpoch || !s.context) return

      if (res.ok) {
        if (res.data.kind !== pending.kind) {
          installPlan(oldServer, draft)
          pending.error = '查询到的操作类型与原记录不一致，请勿重复提交。'
          s.pending = pending
          setNotice('error', `${pending.error} 可稍后重新查询结果。`)
          return
        }
        if (pending.kind === 'save') {
          const result = applyWeekFromServer(target, res.data.result as Week)
          const savedExactlyPayload = pending.content ? contentEquals(draft, pending.content) : false
          const restoredDraft = savedExactlyPayload ? cloneContent(result.content) : draft
          if (fetched.version > result.version) {
            if (contentEquals(restoredDraft, result.content)) {
              installPlan(fetched, fetched.content)
              setNotice('info', `已恢复：上次保存已生效，并载入了最新版本 v${fetched.version}。`)
            } else {
              installPlan(result, restoredDraft)
              s.conflict = buildReview(result, fetched, restoredDraft)
              setNotice('info', `上次保存已生效（v${result.version}），对方已保存新版本，请处理差异后再继续。`)
            }
          } else {
            installPlan(result, restoredDraft)
            setNotice(
              'success',
              savedExactlyPayload
                ? `已恢复：上次保存已生效（v${result.version}）。`
                : `已恢复：上次保存已生效（v${result.version}），保存后的新修改已保留。`,
            )
          }
          return
        }

        const snapshot = res.data.result as Snapshot
        const summary = cloneSummary(summaryFromSnapshot(snapshot))
        const head = cloneWeek(fetched)
        const merged = recordHistory(target, [summary])
        head.confirmations = mergeConfirmations(fetched.confirmations, [summary])
        history.set(targetKeyOf(target), mergeConfirmations(merged, head.confirmations))
        const noLocalEdits = contentEquals(draft, oldServer.content)
        const lastConfirmed = {
          id: summary.confirmation_id,
          confirmation_version: summary.confirmation_version,
          version: summary.version,
        }
        if (head.version <= snapshot.version) {
          let base = head
          if (head.version < snapshot.version) {
            base = cloneWeek(oldServer)
            base.confirmations = mergeConfirmations(base.confirmations, [summary])
          }
          installPlan(base, noLocalEdits ? base.content : draft)
          s.lastConfirmed = lastConfirmed
          setNotice(
            'success',
            `已恢复：上次确认已生效（v${snapshot.version} 只读快照）${noLocalEdits ? '' : '，确认期间的新修改已保留'}。`,
          )
          return
        }
        if (noLocalEdits) {
          installPlan(head, head.content)
          s.lastConfirmed = lastConfirmed
          setNotice('info', `已恢复：上次确认已生效，并载入了最新版本 v${head.version}。`)
          return
        }
        const baseServer = cloneWeek(oldServer)
        baseServer.confirmations = mergeConfirmations(baseServer.confirmations, [summary])
        installPlan(baseServer, draft)
        s.conflict = buildReview(baseServer, head, draft)
        s.lastConfirmed = lastConfirmed
        setNotice('info', `上次确认已生效（v${snapshot.version} 只读快照），对方已保存新版本，请处理差异。`)
        return
      }

      const err = res.error
      if (err.kind === 'http' && err.status === 401) {
        const nextStash: SuspendedWork = {
          teacher_id: context.teacher_id,
          teacher_name: context.name,
          class_id: target.class_id,
          class_name: oldServer.class_name || context.class_name || '',
          term_id: target.term_id,
          term_name: oldServer.term_name || '',
          week_start: target.week_start,
          server: cloneWeek(oldServer),
          draft: cloneContent(draft),
          pending: cloneOperation(pending),
        }
        returnToLoginWithStash(
          '会话已过期，请重新登录。你的输入和原操作编号已保留，重新登录同一身份后可继续核实。',
          nextStash,
        )
        return
      }
      if (err.kind === 'http' && err.status === 404) {
        if (fetched.version === oldServer.version) {
          installPlan(fetched, draft)
          setNotice('info', `已恢复未保存的修改。上次${pending.kind === 'save' ? '保存' : '确认'}未生效。`)
        } else {
          installPlan(oldServer, draft)
          s.conflict = buildReview(oldServer, fetched, draft)
          setNotice('info', '已恢复你的修改；对方已保存新版本，请处理差异后再继续。')
        }
        return
      }
      installPlan(oldServer, draft)
      pending.phase = 'unknown'
      pending.error = err.message
      s.pending = pending
      setNotice('warning', `已恢复你的输入，但上次操作结果仍待核实：${err.message}`)
      return
    }

    if (fetched.version === oldServer.version) {
      installPlan(fetched, draft)
      if (isDirty(s)) setNotice('info', '已恢复未保存的修改。')
      return
    }
    if (contentEquals(draft, oldServer.content)) {
      installPlan(fetched, fetched.content)
      setNotice('info', `已载入最新保存版本 v${fetched.version}。`)
      return
    }
    installPlan(oldServer, draft)
    s.conflict = buildReview(oldServer, fetched, draft)
    setNotice('info', '已有新版本，已保留你的修改，请核对差异后再继续。')
  }

  async function loadSelectedTarget(): Promise<void> {
    const context = s.context
    const target = selectedTarget()
    if (!context || !context.class_id || !target) return
    const epoch = contextEpoch
    const seq = ++loadSeq
    clearPlanData()
    s.loadingWeek = true
    const res = await deps.api.getWeek(context.csrf, target)
    if (epoch !== contextEpoch || seq !== loadSeq) return
    if (!s.context || s.context.csrf !== context.csrf) return
    if (s.selectedTermId !== target.term_id || s.selectedWeekStart !== target.week_start) return
    if (!res.ok) {
      s.loadingWeek = false
      if (res.error.kind === 'http' && res.error.status === 401) {
        handleUnauthorized()
        return
      }
      s.loadError = res.error.message
      return
    }
    const fetched = applyWeekFromServer(target, res.data)
    const stash = s.stash
    if (
      stash &&
      stash.teacher_id === context.teacher_id &&
      stash.class_id === target.class_id &&
      stash.term_id === target.term_id &&
      stash.week_start === target.week_start
    ) {
      s.stash = null
      s.context = context
      await resumeStash(context, fetched, stash, target)
    } else {
      initFresh(fetched)
    }
  }

  async function enterContext(context: Context): Promise<void> {
    contextEpoch += 1
    const epoch = contextEpoch
    loadSeq += 1
    ensureHistoryOwner(context.teacher_id)
    s.context = context
    s.bootstrapping = false
    s.bootError = null
    s.loginPending = false
    s.loginError = null
    s.loginNotice = null
    s.classPending = false
    s.classError = null
    s.logoutState = 'idle'
    s.logoutError = null
    s.revalidating = false
    s.revalidateError = null
    s.selectedTermId = null
    s.selectedWeekStart = null
    clearPlanData()
    if (s.stash && s.stash.teacher_id !== context.teacher_id) s.stash = null
    if (context.class_id === null) return

    let postNotice: { kind: Notice['kind']; message: string } | null = null
    let stashTarget: TargetSelection | null = null
    if (s.stash) {
      if (
        s.stash.teacher_id === context.teacher_id &&
        s.stash.class_id === context.class_id &&
        isTargetAvailable(context, s.stash.term_id, s.stash.week_start)
      ) {
        stashTarget = { term_id: s.stash.term_id, week_start: s.stash.week_start }
      } else {
        const old = s.stash
        s.stash = null
        postNotice = {
          kind: 'info',
          message: `原草稿所属的班级、学期或周次已不可用（${old.class_name} · ${old.term_name}），未恢复。`,
        }
      }
    }
    const target = stashTarget ?? pickDefaultSelection(context.terms, todayIso())
    if (!target) {
      s.loadError = '当前班级没有可用的完整工作周。'
      return
    }
    s.selectedTermId = target.term_id
    s.selectedWeekStart = target.week_start
    await loadSelectedTarget()
    if (epoch !== contextEpoch) return
    if (postNotice && s.context && s.context.csrf === context.csrf && !s.loadError && !s.notice) {
      setNotice(postNotice.kind, postNotice.message)
    }
  }

  async function bootstrap(): Promise<void> {
    if (bootInFlight || s.bootstrapping || s.loginPending || s.context || isModalBlocked()) return
    bootInFlight = true
    s.bootstrapping = true
    s.bootError = null
    const res = await deps.api.getSession()
    bootInFlight = false
    if (res.ok) {
      await enterContext(res.data)
      return
    }
    s.bootstrapping = false
    if (res.error.kind === 'http' && res.error.status === 401) {
      s.context = null
      return
    }
    s.bootError = res.error.message
  }

  async function retryBootstrap(): Promise<void> {
    await bootstrap()
  }

  async function login(code: string): Promise<void> {
    if (s.loginPending || s.bootstrapping || s.context || isModalBlocked()) return
    const value = typeof code === 'string' ? code.trim() : ''
    if (!value) {
      s.loginError = '请输入一次性测试码或恢复码。'
      return
    }
    s.loginPending = true
    s.loginError = null
    const epoch = contextEpoch
    const res = await deps.api.login(value)
    if (epoch !== contextEpoch) {
      s.loginPending = false
      return
    }
    if (!res.ok) {
      s.loginPending = false
      s.loginError = res.error.message
      return
    }
    const context = res.data
    if (s.stash && s.stash.teacher_id !== context.teacher_id) {
      const teacherName = s.stash.teacher_name || '另一位老师'
      try {
        await deps.api.logout(context.csrf)
      } catch {
        // 丢弃新会话失败时仍不进入页面，避免把新身份与旧草稿混用
      }
      s.loginPending = false
      s.loginError = `当前页面保留着${teacherName}的未保存内容。请先用该身份重新登录，或先放弃草稿后再使用其他身份。`
      return
    }
    s.loginPending = false
    await enterContext(context)
  }

  function finishLogout(notice: string): void {
    logoutAttempt += 1
    contextEpoch += 1
    loadSeq += 1
    s.context = null
    s.selectedTermId = null
    s.selectedWeekStart = null
    clearPlanData()
    s.stash = null
    s.classPending = false
    s.classError = null
    s.loginPending = false
    s.loginError = null
    s.loginNotice = notice
    s.logoutState = 'idle'
    s.logoutError = null
    s.revalidating = false
    s.revalidateError = null
    s.bootstrapping = false
    s.bootError = null
    history.clear()
    historyOwner = null
  }

  /**
   * 退出必须先确认服务已注销（204）或本机会话已失效（401）才清空并放行登录；
   * 403 表示 Cookie 已换新身份，只关闭旧页面，绝不注销新身份。
   */
  async function performLogoutAttempt(): Promise<void> {
    const context = s.context
    if (!context) return
    contextEpoch += 1
    loadSeq += 1
    const attempt = ++logoutAttempt
    const csrf = context.csrf
    s.logoutState = 'pending'
    s.logoutError = null
    let res: ApiResult<void>
    try {
      res = await deps.api.logout(csrf)
    } catch {
      res = {
        ok: false,
        error: { kind: 'unknown', reason: 'network', message: '网络连接失败或已中断，未收到服务响应。' },
      }
    }
    if (attempt !== logoutAttempt) return
    if (!s.context) {
      if (s.logoutState === 'pending') s.logoutState = 'idle'
      return
    }
    if (s.context.csrf !== csrf) {
      if (s.logoutState === 'pending') s.logoutState = 'idle'
      s.logoutError = null
      return
    }
    if (res.ok) {
      finishLogout('已退出登录，请重新输入测试码。')
      return
    }
    if (res.error.kind === 'http') {
      if (res.error.status === 401) {
        finishLogout('登录状态已失效，已安全退出本页，请重新输入测试码。')
        return
      }
      if (res.error.status === 403) {
        finishLogout(
          '登录状态已变化，本页旧身份已关闭；未注销其他页面的新登录。请重新输入测试码进入。',
        )
        return
      }
    }
    s.logoutState = 'failed'
    s.logoutError = res.error.message
  }

  async function logout(force = false): Promise<void> {
    const context = s.context
    if (!context) return
    if (s.logoutState === 'pending') return
    if (s.logoutState === 'failed' && !force) return
    if (!force && (isDirty(s) || s.pending || s.conflict || s.stash)) return
    await performLogoutAttempt()
  }

  async function retryLogout(): Promise<void> {
    if (s.logoutState !== 'failed' || !s.context) return
    await performLogoutAttempt()
  }

  /**
   * 页面从 BFCache 恢复时核实会话：隐藏旧内容直到确认仍在同一会话；
   * 身份变化时只关闭旧页面并放弃旧草稿，不注销新身份、不串用草稿。
   */
  async function revalidateSession(): Promise<void> {
    if (s.bootstrapping || s.loginPending) return
    if (s.logoutState !== 'idle') {
      await performLogoutAttempt()
      return
    }
    if (!s.context || s.revalidating) return
    s.revalidating = true
    s.revalidateError = null
    const epoch = contextEpoch
    const res = await deps.api.getSession()
    if (epoch !== contextEpoch) {
      s.revalidating = false
      return
    }
    s.revalidating = false
    if (!s.context) return
    if (!res.ok) {
      if (res.error.kind === 'http' && res.error.status === 401) {
        handleUnauthorized('登录状态已失效或已退出，请重新输入测试码。')
        return
      }
      s.revalidateError = res.error.message
      return
    }
    const next = res.data
    const current = s.context
    const sameSession =
      next.teacher_id === current.teacher_id &&
      next.csrf === current.csrf &&
      next.class_id === current.class_id
    if (!sameSession) {
      finishLogout('登录状态已变化，本页旧身份已关闭，旧草稿未保留；请重新输入测试码进入。')
      return
    }
    if (
      next.class_id !== null &&
      (!s.selectedTermId ||
        !s.selectedWeekStart ||
        !isTargetAvailable(next, s.selectedTermId, s.selectedWeekStart))
    ) {
      await enterContext(next)
      if (s.context && s.context.csrf === next.csrf && !s.loadError) {
        setNotice('info', '学期或班级信息已更新，已重新载入。')
      }
      return
    }
    s.context = next
  }

  async function retryRevalidate(): Promise<void> {
    if (s.revalidateError === null) return
    await revalidateSession()
  }

  function discardStash(): void {
    if (s.context && s.context.class_id !== null) return
    if (!s.stash) return
    s.stash = null
    s.loginNotice = null
  }

  async function selectClass(classId: string): Promise<void> {
    const context = s.context
    if (!context || context.class_id !== null || s.classPending || isModalBlocked()) return
    if (!context.classes.some((item) => item.class_id === classId)) {
      s.classError = '请选择列表中的班级。'
      return
    }
    s.classPending = true
    s.classError = null
    const epoch = contextEpoch
    const res = await deps.api.selectClass(context.csrf, classId)
    if (epoch !== contextEpoch) return
    s.classPending = false
    if (!res.ok) {
      if (res.error.kind === 'http' && res.error.status === 401) {
        handleUnauthorized()
        return
      }
      s.classError = res.error.message
      return
    }
    if (res.data.class_id !== classId) {
      s.classError = '班级绑定未生效，请重试。'
      return
    }
    await enterContext(res.data)
  }

  async function switchTarget(
    termId: string,
    weekStart: string,
    options: { discardDraft?: boolean } = {},
  ): Promise<boolean> {
    const context = s.context
    if (!context || !context.class_id) return false
    if (s.loadingWeek || isModalBlocked()) return false
    if (s.pending) {
      setNotice('warning', '请先等待当前保存或确认结果核实完成，再切换学期或周次。')
      return false
    }
    if (s.refreshing) {
      setNotice('info', '正在刷新最新内容，请稍候再切换。')
      return false
    }
    if (!isTargetAvailable(context, termId, weekStart)) {
      setNotice('error', '所选学期或周次不在可用范围内。')
      return false
    }
    if (termId === s.selectedTermId && weekStart === s.selectedWeekStart && s.week) return true
    const hasLocal = isDirty(s) || s.conflict !== null
    if (hasLocal && !options.discardDraft) return false
    s.selectedTermId = termId
    s.selectedWeekStart = weekStart
    await loadSelectedTarget()
    return true
  }

  async function retryLoad(): Promise<void> {
    const context = s.context
    if (!context || !context.class_id || s.loadingWeek || isModalBlocked()) return
    if (!selectedTarget()) return
    s.loadError = null
    await loadSelectedTarget()
  }

  async function refresh(): Promise<void> {
    const context = s.context
    const target = selectedTarget()
    if (!context || !context.class_id || !target || !s.week || !s.draft) return
    if (s.loadingWeek || s.refreshing || s.pending || s.conflict || isModalBlocked()) return
    s.refreshing = true
    const epoch = contextEpoch
    const csrf = context.csrf
    const tKey = targetKeyOf(target)
    const res = await deps.api.getWeek(csrf, target)
    if (epoch !== contextEpoch || !s.context) return
    const current = selectedTarget()
    if (!current || targetKeyOf(current) !== tKey) return
    s.refreshing = false
    if (!res.ok) {
      if (res.error.kind === 'http' && res.error.status === 401) {
        handleUnauthorized()
        return
      }
      setNotice('error', `刷新失败：${res.error.message}`)
      return
    }
    const latest = applyWeekFromServer(target, res.data)
    const wasDirty = isDirty(s)
    if (!wasDirty) {
      s.week = cloneWeek(latest)
      s.draft = cloneContent(latest.content)
      setNotice('info', `已刷新为最新保存版本（v${latest.version}）。`)
      return
    }
    if (s.week && latest.version === s.week.version) {
      s.week = cloneWeek(latest)
      setNotice('info', '已是最新版本，你的未保存修改已保留。')
      return
    }
    if (s.week && s.draft) {
      s.conflict = buildReview(s.week, latest, s.draft)
    }
  }

  function setMode(mode: ViewMode): void {
    s.mode = mode
  }

  function selectDay(index: number): void {
    if (index >= 0 && index < 5) s.activeDay = index
  }

  function applyDraft(next: WeekContent): void {
    if (!canEditContent(s)) return
    s.draft = next
    s.notice = null
  }

  function editDayField(index: number, field: DayField, value: string): void {
    if (!canEditContent(s) || !s.draft) return
    const days = s.draft.days.map((day, i) => (i === index ? { ...day, [field]: value } : day))
    applyDraft({ days, games: s.draft.games })
  }

  function editGameName(key: GameKey, value: string): void {
    if (!canEditContent(s) || !s.draft) return
    const draft = s.draft
    const current = draft.games[key]
    let next: GameEntry | null
    if (!current) {
      if (value === '') return
      next = { name: value, date: null }
    } else if (value === '' && (current.date ?? null) === null) {
      next = null
    } else {
      next = { name: value, date: current.date ?? null }
    }
    applyDraft({ days: draft.days, games: { ...draft.games, [key]: next } })
  }

  function editGameDate(key: GameKey, date: string | null): void {
    if (!canEditContent(s) || !s.draft) return
    const draft = s.draft
    const current = draft.games[key]
    let next: GameEntry | null
    if (!current) {
      if (date === null) return
      next = { name: '', date }
    } else {
      next = { name: current.name, date }
    }
    applyDraft({ days: draft.days, games: { ...draft.games, [key]: next } })
  }

  function editGameEntry(key: GameKey, entry: GameEntry | null): void {
    if (!canEditContent(s) || !s.draft) return
    applyDraft({
      days: s.draft.days,
      games: { ...s.draft.games, [key]: entry ? { name: entry.name, date: entry.date ?? null } : null },
    })
  }

  function clearGame(key: GameKey): void {
    if (!canEditContent(s) || !s.draft) return
    applyDraft({ days: s.draft.days, games: { ...s.draft.games, [key]: null } })
  }

  function discardDraft(): void {
    if (!s.context || !s.week || !s.draft || isModalBlocked()) return
    if (s.pending || s.conflict || s.refreshing) return
    if (!isDirty(s)) return
    s.draft = cloneContent(s.week.content)
    setNotice('info', `已还原为已保存的 v${s.week.version} 内容。`)
  }

  function applySaveSuccess(op: OperationRecord, week: Week): void {
    const newer = s.draft !== null && !contentEquals(s.draft, op.content ?? null)
    const resultWeek = cloneWeek(week)
    s.week = resultWeek
    if (!newer) s.draft = cloneContent(resultWeek.content)
    s.pending = null
    if (newer) {
      setNotice('success', `已保存为 v${resultWeek.version}，保存期间的新修改尚未保存。`)
    } else {
      setNotice('success', `已保存为 v${resultWeek.version}，搭班老师刷新后可见。`)
    }
  }

  async function fetchLatestForConflict(reason?: string): Promise<void> {
    const context = s.context
    const target = selectedTarget()
    if (!context || !target || !s.week || !s.draft) return
    const epoch = contextEpoch
    const csrf = context.csrf
    const tKey = targetKeyOf(target)
    const res = await deps.api.getWeek(csrf, target)
    if (epoch !== contextEpoch || !s.context) return
    const current = selectedTarget()
    if (!current || targetKeyOf(current) !== tKey) return
    if (!res.ok) {
      if (res.error.kind === 'http' && res.error.status === 401) {
        handleUnauthorized()
        return
      }
      s.conflict = { status: 'error', message: res.error.message }
      return
    }
    const latest = applyWeekFromServer(target, res.data)
    if (s.week && latest.version === s.week.version) {
      s.week = cloneWeek(latest)
      s.conflict = null
      setNotice(
        'error',
        reason ? `保存未成功：${reason}` : '保存未成功：版本未发生变化，本次操作未生效，请重试。',
      )
      return
    }
    if (s.week && s.draft) {
      s.conflict = buildReview(s.week, latest, s.draft)
    }
  }

  async function save(): Promise<void> {
    const context = s.context
    const target = selectedTarget()
    if (!context || !context.class_id || !target || !s.week || !s.draft) return
    if (s.pending || s.conflict || s.refreshing || s.loadingWeek || isModalBlocked()) return
    if (!isDirty(s)) return
    const wire = toWireContent(s.draft)
    const issues = validateContent(wire, s.week.week_start)
    if (issues.length > 0) {
      setNotice('error', issues[0].message)
      return
    }
    const op: OperationRecord = {
      kind: 'save',
      request_id: newId(),
      expected_version: s.week.version,
      content: wire,
      phase: 'inflight',
    }
    s.pending = op
    s.notice = null
    const epoch = contextEpoch
    const csrf = context.csrf
    const tKey = targetKeyOf(target)
    const res = await deps.api.saveWeek(csrf, target, {
      request_id: op.request_id,
      expected_version: op.expected_version,
      content: op.content!,
    })
    if (epoch !== contextEpoch || !s.context) return
    const current = selectedTarget()
    if (!current || targetKeyOf(current) !== tKey) return
    if (!s.pending || s.pending.request_id !== op.request_id) return

    if (res.ok) {
      const merged = applyWeekFromServer(target, res.data)
      applySaveSuccess(op, merged)
      return
    }
    const err = res.error
    if (err.kind === 'http') {
      if (err.status === 401) {
        s.pending = null
        handleUnauthorized()
        return
      }
      if (err.status === 409) {
        s.pending = null
        s.conflict = { status: 'loading' }
        await fetchLatestForConflict(err.message)
        return
      }
      s.pending = null
      setNotice('error', `保存未成功：${err.message}`)
      return
    }
    op.phase = 'unknown'
    op.error = err.message
    setNotice('warning', '保存结果尚未确认，正在核实上次操作…')
    await reconcilePending()
  }

  function applyReconciledSave(op: OperationRecord, result: Week): void {
    const newer = s.draft !== null && !contentEquals(s.draft, op.content ?? null)
    if (!s.week || result.version >= s.week.version) {
      const resultWeek = cloneWeek(result)
      s.week = resultWeek
      if (!newer) s.draft = cloneContent(resultWeek.content)
      s.pending = null
      if (newer) {
        setNotice('success', `已核实：保存成功（v${result.version}），后续的新修改尚未保存。`)
      } else {
        setNotice('success', `已核实：保存成功，当前版本 v${result.version}。`)
      }
      return
    }
    if (!newer) s.draft = cloneContent(s.week.content)
    s.pending = null
    setNotice('info', `已核实：原保存已生效（v${result.version}），当前已是最新版本 v${s.week.version}。`)
  }

  function applyReconciledConfirm(snapshot: Snapshot): void {
    const summary = cloneSummary(summaryFromSnapshot(snapshot))
    const target = selectedTarget()
    if (target) recordHistory(target, [summary])
    if (s.week) {
      const week = cloneWeek(s.week)
      upsertConfirmation(week, summary)
      if (target) week.confirmations = recordHistory(target, week.confirmations)
      s.week = week
    }
    s.pending = null
    s.lastConfirmed = {
      id: summary.confirmation_id,
      confirmation_version: summary.confirmation_version,
      version: summary.version,
    }
    setNotice(
      'success',
      `已核实：确认成功（第 ${summary.confirmation_version} 次确认，v${summary.version} 只读快照）。`,
    )
  }

  async function reconcilePending(): Promise<void> {
    const op = s.pending
    const context = s.context
    const target = selectedTarget()
    if (!op || !context || !target || isModalBlocked()) return
    if (op.phase !== 'unknown') return
    op.phase = 'reconciling'
    const epoch = contextEpoch
    const csrf = context.csrf
    const tKey = targetKeyOf(target)
    const res = await deps.api.getOperation(csrf, target, op.request_id)
    if (epoch !== contextEpoch || !s.context) return
    const current = selectedTarget()
    if (!current || targetKeyOf(current) !== tKey) return
    if (!s.pending || s.pending.request_id !== op.request_id) return

    if (res.ok) {
      if (res.data.kind !== op.kind) {
        op.phase = 'unknown'
        op.error = '查询到的操作类型与原记录不一致，请勿重复提交。'
        setNotice('error', `${op.error} 可稍后重新查询结果。`)
        return
      }
      if (op.kind === 'save') {
        const result = applyWeekFromServer(target, res.data.result as Week)
        applyReconciledSave(op, result)
      } else {
        applyReconciledConfirm(res.data.result as Snapshot)
      }
      return
    }
    const err = res.error
    if (err.kind === 'http') {
      if (err.status === 401) {
        op.phase = 'unknown'
        op.error = '会话已过期，请重新登录后核实。'
        handleUnauthorized(
          '会话已过期，请重新登录。你的输入和原操作编号已保留，使用同一身份重新登录后可继续核实。',
        )
        return
      }
      if (err.status === 404) {
        const kind = op.kind
        s.pending = null
        setNotice(
          'info',
          kind === 'save'
            ? '已核实：上次保存未生效，你的修改仍保留，可重新保存。'
            : '已核实：上次确认未生效，可重新确认。',
        )
        return
      }
      op.phase = 'unknown'
      op.error = err.message
      setNotice(
        'error',
        `仍无法核实上次${op.kind === 'save' ? '保存' : '确认'}结果：${err.message}。请稍后重新查询，不会重复提交。`,
      )
      return
    }
    op.phase = 'unknown'
    op.error = err.message
    setNotice(
      'warning',
      `仍无法确认上次${op.kind === 'save' ? '保存' : '确认'}结果：${err.message}。请检查网络后重新查询，不会重复提交。`,
    )
  }

  async function handleConfirmConflict(reason?: string): Promise<void> {
    const context = s.context
    const target = selectedTarget()
    if (!context || !target || !s.week || !s.draft) return
    const epoch = contextEpoch
    const csrf = context.csrf
    const tKey = targetKeyOf(target)
    const res = await deps.api.getWeek(csrf, target)
    if (epoch !== contextEpoch || !s.context) return
    const current = selectedTarget()
    if (!current || targetKeyOf(current) !== tKey) return
    if (!res.ok) {
      if (res.error.kind === 'http' && res.error.status === 401) {
        handleUnauthorized()
        return
      }
      setNotice(
        'warning',
        `确认未成功：版本已变化或该版本已确认。获取最新版本失败（${res.error.message}），请稍后刷新重试。`,
      )
      return
    }
    const latest = applyWeekFromServer(target, res.data)
    if (!s.week) return
    const draftHasNewEdits = s.draft !== null && !contentEquals(s.draft, s.week.content)
    const sameVersion = latest.version === s.week.version
    if (!draftHasNewEdits) {
      if (sameVersion && !isVersionConfirmed(latest, latest.version)) {
        s.week = cloneWeek(latest)
        setNotice('error', `确认未成功：${reason ?? '版本已变化或该版本已确认'}。请核对后再确认。`)
        return
      }
      s.week = cloneWeek(latest)
      s.draft = cloneContent(latest.content)
      setNotice(
        'warning',
        `确认未成功：版本已变化或该版本已确认。已载入最新保存版本 v${latest.version}，请核对后再确认。`,
      )
      return
    }
    if (latest.version !== s.week.version) {
      s.conflict = buildReview(s.week, latest, s.draft)
      setNotice('warning', '确认未成功：版本已变化或该版本已确认。出现了新版本，你的新修改已保留，请处理差异。')
      return
    }
    s.week = cloneWeek(latest)
    setNotice('warning', '确认未成功：版本已变化或该版本已确认。你的新修改已保留。')
  }

  async function confirm(): Promise<void> {
    const context = s.context
    const target = selectedTarget()
    if (!context || !context.class_id || !target || !s.week || !s.draft) return
    if (s.pending || s.conflict || s.refreshing || s.loadingWeek || isModalBlocked()) return
    if (isDirty(s)) {
      setNotice('warning', '请先保存草稿，再确认共享周计划。')
      return
    }
    if (s.week.version <= 0) {
      setNotice('warning', '本周尚未保存任何内容，请先填写并保存后再确认。')
      return
    }
    if (isVersionConfirmed(s.week, s.week.version)) {
      setNotice('info', `当前版本 v${s.week.version} 已确认，无需重复确认。`)
      return
    }
    const op: OperationRecord = {
      kind: 'confirm',
      request_id: newId(),
      expected_version: s.week.version,
      phase: 'inflight',
    }
    s.pending = op
    s.notice = null
    const epoch = contextEpoch
    const csrf = context.csrf
    const tKey = targetKeyOf(target)
    const res = await deps.api.confirmWeek(csrf, target, {
      request_id: op.request_id,
      expected_version: op.expected_version,
    })
    if (epoch !== contextEpoch || !s.context) return
    const current = selectedTarget()
    if (!current || targetKeyOf(current) !== tKey) return
    if (!s.pending || s.pending.request_id !== op.request_id) return

    if (res.ok) {
      const snapshot = res.data
      const summary = cloneSummary(summaryFromSnapshot(snapshot))
      recordHistory(target, [summary])
      if (s.week) {
        const week = cloneWeek(s.week)
        upsertConfirmation(week, summary)
        week.confirmations = recordHistory(target, week.confirmations)
        s.week = week
      }
      s.pending = null
      s.lastConfirmed = {
        id: summary.confirmation_id,
        confirmation_version: summary.confirmation_version,
        version: summary.version,
      }
      s.notice = null
      return
    }
    const err = res.error
    if (err.kind === 'http') {
      if (err.status === 401) {
        s.pending = null
        handleUnauthorized()
        return
      }
      if (err.status === 409) {
        s.pending = null
        await handleConfirmConflict(err.message)
        return
      }
      s.pending = null
      setNotice('error', `确认未成功：${err.message}`)
      return
    }
    op.phase = 'unknown'
    op.error = err.message
    setNotice('warning', '确认结果尚未确认，正在核实上次操作…')
    await reconcilePending()
  }

  function setConflictChoice(fieldId: string, choice: ConflictChoice): void {
    const c = s.conflict
    if (!c || c.status !== 'review') return
    if (!c.comparison.conflicts.some((f) => f.id === fieldId)) return
    c.choices = { ...c.choices, [fieldId]: choice }
  }

  function setAllConflictChoices(choice: ConflictChoice): void {
    const c = s.conflict
    if (!c || c.status !== 'review') return
    const choices: Record<string, ConflictChoice> = {}
    for (const field of c.comparison.conflicts) choices[field.id] = choice
    c.choices = choices
  }

  function applyConflictResolution(): boolean {
    if (isModalBlocked()) return false
    const c = s.conflict
    if (!c || c.status !== 'review' || !s.week || !s.draft) return false
    const unresolved = c.comparison.conflicts.filter(
      (f) => c.choices[f.id] !== 'mine' && c.choices[f.id] !== 'theirs',
    )
    if (unresolved.length > 0) {
      setNotice('warning', `还有 ${unresolved.length} 项冲突未选择，请先选择每一项保留哪一方。`)
      return false
    }
    const merged = mergeThreeWay(c.comparison, c.choices, c.latest.week_start)
    s.week = cloneWeek(c.latest)
    s.draft = merged.content
    s.conflict = null
    if (!isDirty(s)) {
      setNotice('info', `已采用最新版本 v${s.week.version}。`)
    } else {
      setNotice('success', `已合并双方修改（最新版本 v${s.week.version}），请核对后保存草稿。`)
    }
    return true
  }

  function takeLatest(): void {
    if (isModalBlocked()) return
    const c = s.conflict
    if (!c || c.status !== 'review') return
    s.week = cloneWeek(c.latest)
    s.draft = cloneContent(c.latest.content)
    s.conflict = null
    setNotice('info', `已采用最新版本 v${s.week.version}，你的旧修改已放弃。`)
  }

  async function retryConflictFetch(): Promise<void> {
    if (!s.conflict || s.conflict.status === 'review' || !s.context || isModalBlocked()) return
    s.conflict = { status: 'loading' }
    await fetchLatestForConflict()
  }

  async function openSnapshot(confirmationId: string): Promise<void> {
    const context = s.context
    const target = selectedTarget()
    if (!context || !target || isModalBlocked()) return
    const epoch = contextEpoch
    const csrf = context.csrf
    const tKey = targetKeyOf(target)
    s.snapshotView = { confirmationId, status: 'loading', snapshot: null, error: null }
    const res = await deps.api.getConfirmation(csrf, target, confirmationId)
    if (epoch !== contextEpoch || !s.context) return
    if (!s.snapshotView || s.snapshotView.confirmationId !== confirmationId) return
    const current = selectedTarget()
    if (!current || targetKeyOf(current) !== tKey) return
    if (res.ok) {
      s.snapshotView = {
        confirmationId,
        status: 'ready',
        snapshot: cloneSnapshot(res.data),
        error: null,
      }
      return
    }
    if (res.error.kind === 'http' && res.error.status === 401) {
      s.snapshotView = null
      handleUnauthorized()
      return
    }
    s.snapshotView = {
      confirmationId,
      status: 'error',
      snapshot: null,
      error: res.error.message,
    }
  }

  function closeSnapshot(): void {
    s.snapshotView = null
  }

  function dismissNotice(): void {
    s.notice = null
  }

  function dismissLastConfirmed(): void {
    s.lastConfirmed = null
  }

  return {
    bootstrap,
    retryBootstrap,
    login,
    logout,
    retryLogout,
    revalidateSession,
    retryRevalidate,
    discardStash,
    selectClass,
    switchTarget,
    retryLoad,
    refresh,
    setMode,
    selectDay,
    editDayField,
    editGameName,
    editGameDate,
    editGameEntry,
    clearGame,
    discardDraft,
    save,
    confirm,
    reconcilePending,
    setConflictChoice,
    setAllConflictChoices,
    applyConflictResolution,
    takeLatest,
    retryConflictFetch,
    openSnapshot,
    closeSnapshot,
    dismissNotice,
    dismissLastConfirmed,
  }
}
