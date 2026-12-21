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
  DayField,
  GameEntry,
  GameKey,
  SessionInfo,
  Snapshot,
  TeacherKey,
  Week,
  WeekContent,
} from './types.ts'
import type { WebApi } from './web-api.ts'

export interface PlanControllerDeps {
  state: PlanState
  api: WebApi
  initialMode?: ViewMode
  newId?: () => string
}

export interface PlanController {
  selectTeacher(teacher: TeacherKey): Promise<void>
  discardStash(): void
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
  logout(force?: boolean): Promise<void>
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
  let noticeSeq = 0

  function setNotice(kind: Notice['kind'], message: string): void {
    noticeSeq += 1
    s.notice = { id: noticeSeq, kind, message }
  }

  function buildReview(baseServer: Week, latest: Week, draft: WeekContent): ConflictState {
    return {
      status: 'review',
      latest: cloneWeek(latest),
      comparison: compareThreeWay(baseServer.content, draft, latest.content),
      choices: {},
    }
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
    s.identityError = null
    s.identityNotice = null
    s.identityPending = null
  }

  function initFresh(week: Week): void {
    installPlan(week, week.content)
    s.notice = null
    s.lastConfirmed = null
  }

  function resetToIdentity(): void {
    s.session = null
    s.week = null
    s.draft = null
    s.pending = null
    s.conflict = null
    s.refreshing = false
    s.loadingWeek = false
    s.loadError = null
    s.snapshotView = null
    s.lastConfirmed = null
    s.notice = null
    s.identityPending = null
    s.identityError = null
    s.identityNotice = null
    s.stash = null
    s.mode = defaultMode
    s.activeDay = 0
  }

  /**
   * 401 会话失效：把尚未保存的草稿 / 待核实的原操作留在内存中的 stash，
   * 回到身份选择页；重新选择同一位老师后恢复并核对，避免静默丢稿。
   */
  function handleUnauthorized(message = '会话已过期，请重新选择身份。'): void {
    const session = s.session
    if (session && s.week && s.draft) {
      const dirty = isDirty(s)
      let stashPending: OperationRecord | null = null
      if (s.pending) {
        stashPending = cloneOperation(s.pending)
        if (stashPending.phase === 'reconciling') stashPending.phase = 'unknown'
        else if (stashPending.phase === 'inflight') stashPending = null
      }
      if (dirty || stashPending) {
        s.stash = {
          teacher: session.teacher,
          server: cloneWeek(s.week),
          draft: cloneContent(s.draft),
          pending: stashPending,
        }
      }
    }
    s.session = null
    s.week = null
    s.draft = null
    s.pending = null
    s.conflict = null
    s.refreshing = false
    s.loadingWeek = false
    s.loadError = null
    s.snapshotView = null
    s.notice = null
    s.lastConfirmed = null
    s.identityPending = null
    s.identityError = null
    s.identityNotice = message
    s.mode = defaultMode
    s.activeDay = 0
  }

  async function resumeStash(session: SessionInfo, fetched: Week, stash: SuspendedWork): Promise<void> {
    const draft = cloneContent(stash.draft)
    const oldServer = cloneWeek(stash.server)
    const token = session.token
    s.session = session

    if (stash.pending) {
      const pending: OperationRecord = { ...cloneOperation(stash.pending), phase: 'unknown' }
      const res = await deps.api.getOperation(token, pending.request_id)
      if (!s.session || s.session.token !== token) return

      if (res.ok) {
        if (res.data.kind !== pending.kind) {
          installPlan(oldServer, draft)
          pending.error = '查询到的操作类型与原记录不一致，请勿重复提交。'
          s.pending = pending
          setNotice('error', `${pending.error} 可稍后重新查询结果。`)
          return
        }
        if (pending.kind === 'save') {
          const result = cloneWeek(res.data.result as Week)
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
        const summary = summaryFromSnapshot(snapshot)
        const head = cloneWeek(fetched)
        head.confirmations = mergeConfirmations(head.confirmations, [summary])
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
        s.session = null
        s.stash = { teacher: session.teacher, server: oldServer, draft, pending: cloneOperation(pending) }
        s.identityPending = null
        s.identityNotice = '会话已过期，请重新选择身份。你的输入和原操作编号已保留，重新选择同一位老师可继续核实。'
        s.week = null
        s.draft = null
        s.pending = null
        s.conflict = null
        s.snapshotView = null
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

  async function selectTeacher(teacher: TeacherKey): Promise<void> {
    if (s.identityPending) return
    s.identityPending = teacher
    s.identityError = null
    const res = await deps.api.createSession(teacher)
    if (!res.ok) {
      s.identityPending = null
      s.identityError = res.error.message
      return
    }
    const session = res.data
    const sameStash = s.stash && s.stash.teacher === teacher ? s.stash : null
    if (s.stash && s.stash.teacher !== teacher) s.stash = null

    s.session = session
    s.identityError = null
    s.identityPending = null
    s.loadingWeek = true
    s.loadError = null
    s.notice = null
    s.snapshotView = null
    const token = session.token
    const weekRes = await deps.api.getWeek(token)
    if (!s.session || s.session.token !== token) return
    s.loadingWeek = false
    if (!weekRes.ok) {
      if (weekRes.error.kind === 'http' && weekRes.error.status === 401) {
        s.session = null
        s.identityNotice = '会话已失效，请重新选择身份。'
        return
      }
      s.loadError = weekRes.error.message
      return
    }
    if (sameStash) {
      s.stash = null
      await resumeStash(session, weekRes.data, sameStash)
    } else {
      initFresh(weekRes.data)
    }
  }

  async function retryLoad(): Promise<void> {
    const session = s.session
    if (!session || s.loadingWeek) return
    s.loadingWeek = true
    s.loadError = null
    const token = session.token
    const res = await deps.api.getWeek(token)
    if (!s.session || s.session.token !== token) return
    s.loadingWeek = false
    if (!res.ok) {
      if (res.error.kind === 'http' && res.error.status === 401) {
        handleUnauthorized()
        return
      }
      s.loadError = res.error.message
      return
    }
    const stash = s.stash && s.stash.teacher === session.teacher ? s.stash : null
    if (stash) {
      s.stash = null
      await resumeStash(session, res.data, stash)
    } else {
      initFresh(res.data)
    }
  }

  async function refresh(): Promise<void> {
    const session = s.session
    if (!session || !s.week || !s.draft) return
    if (s.loadingWeek || s.refreshing || s.pending || s.conflict) return
    s.refreshing = true
    const token = session.token
    const res = await deps.api.getWeek(token)
    if (!s.session || s.session.token !== token) return
    s.refreshing = false
    if (!res.ok) {
      if (res.error.kind === 'http' && res.error.status === 401) {
        handleUnauthorized()
        return
      }
      setNotice('error', `刷新失败：${res.error.message}`)
      return
    }
    const latest = res.data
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
    if (!s.session || !s.week || !s.draft) return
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

  async function fetchLatestForConflict(): Promise<void> {
    const session = s.session
    if (!session || !s.week || !s.draft) return
    const token = session.token
    const res = await deps.api.getWeek(token)
    if (!s.session || s.session.token !== token) return
    if (!res.ok) {
      if (res.error.kind === 'http' && res.error.status === 401) {
        handleUnauthorized()
        return
      }
      s.conflict = { status: 'error', message: res.error.message }
      return
    }
    const latest = res.data
    if (s.week && latest.version === s.week.version) {
      s.week = cloneWeek(latest)
      s.conflict = null
      setNotice('error', '保存未成功：版本未发生变化，本次操作未生效，请重试。')
      return
    }
    if (s.week && s.draft) {
      s.conflict = buildReview(s.week, latest, s.draft)
    }
  }

  async function save(): Promise<void> {
    const session = s.session
    if (!session || !s.week || !s.draft) return
    if (s.pending || s.conflict || s.refreshing || s.loadingWeek) return
    if (!isDirty(s)) return
    const wire = toWireContent(s.draft)
    const issues = validateContent(wire)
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
    const token = session.token
    const res = await deps.api.saveWeek(token, {
      request_id: op.request_id,
      expected_version: op.expected_version,
      content: op.content!,
    })
    if (!s.session || s.session.token !== token) return
    if (!s.pending || s.pending.request_id !== op.request_id) return

    if (res.ok) {
      applySaveSuccess(op, res.data)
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
        await fetchLatestForConflict()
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
      s.week = result
      if (!newer) s.draft = cloneContent(result.content)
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
    const summary = summaryFromSnapshot(snapshot)
    if (s.week) {
      const week = cloneWeek(s.week)
      week.confirmations = mergeConfirmations(week.confirmations, [summary])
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
    const session = s.session
    if (!op || !session) return
    if (op.phase !== 'unknown') return
    op.phase = 'reconciling'
    const token = session.token
    const res = await deps.api.getOperation(token, op.request_id)
    if (!s.session || s.session.token !== token) return
    if (!s.pending || s.pending.request_id !== op.request_id) return

    if (res.ok) {
      if (res.data.kind !== op.kind) {
        op.phase = 'unknown'
        op.error = '查询到的操作类型与原记录不一致，请勿重复提交。'
        setNotice('error', `${op.error} 可稍后重新查询结果。`)
        return
      }
      if (op.kind === 'save') {
        applyReconciledSave(op, cloneWeek(res.data.result as Week))
      } else {
        applyReconciledConfirm(res.data.result as Snapshot)
      }
      return
    }
    const err = res.error
    if (err.kind === 'http') {
      if (err.status === 401) {
        op.phase = 'unknown'
        op.error = '会话已过期，请重新选择身份后核实。'
        handleUnauthorized('会话已过期，请重新选择身份。你的输入和原操作编号已保留，重新选择同一位老师后可继续核实。')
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

  async function handleConfirmConflict(): Promise<void> {
    const session = s.session
    if (!session || !s.week || !s.draft) return
    const token = session.token
    const res = await deps.api.getWeek(token)
    if (!s.session || s.session.token !== token) return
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
    const latest = res.data
    if (!s.week) return
    const draftHasNewEdits = !contentEquals(s.draft, s.week.content)
    if (!draftHasNewEdits) {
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
      setNotice(
        'warning',
        '确认未成功：版本已变化或该版本已确认。出现了新版本，你的新修改已保留，请处理差异。',
      )
      return
    }
    s.week = cloneWeek(latest)
    setNotice('warning', '确认未成功：版本已变化或该版本已确认。你的新修改已保留。')
  }

  async function confirm(): Promise<void> {
    const session = s.session
    if (!session || !s.week || !s.draft) return
    if (s.pending || s.conflict || s.refreshing || s.loadingWeek) return
    if (isDirty(s)) {
      setNotice('warning', '请先保存草稿，再确认共享周计划。')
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
    const token = session.token
    const res = await deps.api.confirmWeek(token, {
      request_id: op.request_id,
      expected_version: op.expected_version,
    })
    if (!s.session || s.session.token !== token) return
    if (!s.pending || s.pending.request_id !== op.request_id) return

    if (res.ok) {
      const snapshot = res.data
      const summary = cloneSummary(summaryFromSnapshot(snapshot))
      if (s.week) {
        const week = cloneWeek(s.week)
        upsertConfirmation(week, summary)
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
        await handleConfirmConflict()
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
    const c = s.conflict
    if (!c || c.status !== 'review' || !s.week || !s.draft) return false
    const unresolved = c.comparison.conflicts.filter(
      (f) => c.choices[f.id] !== 'mine' && c.choices[f.id] !== 'theirs',
    )
    if (unresolved.length > 0) {
      setNotice('warning', `还有 ${unresolved.length} 项冲突未选择，请先选择每一项保留哪一方。`)
      return false
    }
    const merged = mergeThreeWay(c.comparison, c.choices)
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
    const c = s.conflict
    if (!c || c.status !== 'review') return
    s.week = cloneWeek(c.latest)
    s.draft = cloneContent(c.latest.content)
    s.conflict = null
    setNotice('info', `已采用最新版本 v${s.week.version}，你的旧修改已放弃。`)
  }

  async function retryConflictFetch(): Promise<void> {
    if (!s.conflict || s.conflict.status === 'review' || !s.session) return
    s.conflict = { status: 'loading' }
    await fetchLatestForConflict()
  }

  async function logout(force = false): Promise<void> {
    const session = s.session
    if (!session) return
    if (!force && (isDirty(s) || s.pending || s.conflict)) return
    const token = session.token
    try {
      await deps.api.deleteSession(token)
    } catch {
      // 本地会话只在内存中，即使退出请求失败也不保留令牌
    }
    if (s.session && s.session.token === token) {
      resetToIdentity()
    }
  }

  async function openSnapshot(confirmationId: string): Promise<void> {
    const session = s.session
    if (!session) return
    const token = session.token
    s.snapshotView = { confirmationId, status: 'loading', snapshot: null, error: null }
    const res = await deps.api.getConfirmation(token, confirmationId)
    if (!s.session || s.session.token !== token) return
    if (!s.snapshotView || s.snapshotView.confirmationId !== confirmationId) return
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

  function discardStash(): void {
    if (s.session) return
    s.stash = null
  }

  function dismissNotice(): void {
    s.notice = null
  }

  function dismissLastConfirmed(): void {
    s.lastConfirmed = null
  }

  return {
    selectTeacher,
    discardStash,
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
    logout,
    openSnapshot,
    closeSnapshot,
    dismissNotice,
    dismissLastConfirmed,
  }
}
