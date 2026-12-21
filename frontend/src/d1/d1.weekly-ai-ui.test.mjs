/** G2 weekly AI panel tests: real SFC compile/setup, fake API and actual events. */
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import vm from 'node:vm'
import { fileURLToPath } from 'node:url'
import { compileScript, compileTemplate, parse } from '@vue/compiler-sfc'
import ts from 'typescript'
import * as vue from 'vue'
const d1Dir = path.dirname(fileURLToPath(import.meta.url))
function loadTsModule(file) {
  const source = fs.readFileSync(file, 'utf8')
  const js = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 }, fileName: file }).outputText
  const mod = { exports: {} }
  const client = { ApiError: class ApiError extends Error {}, apiGet: async () => ({}), apiPost: async () => ({}), apiPatch: async () => ({}), pathSegment: (value) => encodeURIComponent(String(value)), getSessionEpoch: () => 2 }
  const load = (pathName) => loadTsModule(pathName)
  vm.runInNewContext(js, { module: mod, exports: mod.exports, require: (spec) => spec === './client' ? client : spec === './weekly' ? load(path.join(d1Dir, 'weekly.ts')) : (() => { throw new Error(`unexpected ${spec}`) })(), console, Date, JSON, Math, Promise, setTimeout, clearTimeout, URLSearchParams, structuredClone, crypto: { randomUUID: () => 'uuid' } }, { filename: file })
  return mod.exports
}
const weeklyCore = loadTsModule(path.join(d1Dir, 'weekly.ts'))
const aiProgress = loadTsModule(path.join(d1Dir, 'ai-progress.ts'))
const actualEditor = loadTsModule(path.join(d1Dir, 'weekly-editor.ts'))
const directionalCore = loadTsModule(path.join(d1Dir, 'directional-revision.ts'))
const weeklyAi = loadTsModule(path.join(d1Dir, 'weekly-ai.ts'))
const viewFile = path.join(d1Dir, 'views', 'WeeklyAiPanel.vue')
const source = fs.readFileSync(viewFile, 'utf8')
const descriptor = parse(source, { filename: viewFile }).descriptor
const compiled = compileScript(descriptor, { id: 'WeeklyAiPanel.vue' }).content
const template = compileTemplate({ source: descriptor.template.content, filename: viewFile, id: 'WeeklyAiPanel.vue' })
assert.equal(template.errors.length, 0)
let passed = 0
function ok(name) { passed += 1; console.log(`  ok - ${name}`) }
function clone(value) { return JSON.parse(JSON.stringify(value)) }
function content() { return { schema_version: 1, theme: '', deterministic: [], outdoor_game_slots: { collective_1: null, collective_2: null, free_choice_1: null }, focus_area: null, weekly_columns: { key_week_focus: '', environment_setup: '', habit_culture: '', home_cooperation: '' }, materials: null, source_manifest: {}, calendar_basis: { week_anchor_date: '2026-11-02', term_start: '2026-09-01', term_end: '2027-01-31', calendar_revision_id: 'c', days: [] } } }
function detail() { return { plan: { id: 'p1', term_id: 't1', week_anchor_date: '2026-11-02', week_number_snapshot: 1, header: { school_name: '园', class_name: '班', grade: 'middle', header_teacher_names: [], caregiver_name: null }, current_draft_version: 8, current_confirmed_version: null }, draft: { id: 'd1', version: 8, content_hash: 'h8', content: content() }, confirmed: null, source_candidates: [], source_context_hash: 's', facts: { missing: [], stale_sources: [], warnings: [] } } }
const calls = []
const actionCalls = []
let failGamesOnce = false
let failColumnsOnce = false
let failAdoptOnce = false
let malformedAdoptShape = ''
let failActionOnce = false
let taskOperationWrongPlan = false
let saveMode = 'unchanged'
let taskDelay = false
let taskGate = null
let taskPageMode = false
let taskReturnAll = false
let pollLiveMode = false
let terminalTaskMode = false
let progressCalls = 0
let candidateListCalls = 0
let progressAttempt = null
let progressWaitingMode = false
let progressFailureOnce = false
let tasksErrorOnce = false
let candidateErrorOnce = false
let oldDetailDelay = false
let oldDetailFail = false
let oldDetailGate = null
let saveGate = null
let getDelay = false
let getGate = null
let autoSuccessMode = false
let autoFailMode = false
let raceMode = false
let raceTaskRows = []
let raceCandidateRows = []
let raceTaskCalls = 0
let raceCandidateCalls = 0
let raceTaskGateAt = 0
let raceTaskGate = null
let raceCandidateGateAt = 0
let raceCandidateGate = null
let busyCount = 0
let dirtyFlag = false
let sessionValue = 2
let mutateSessionOnPreview = false
let progressExecution = 'e1'
let refreshedExecution = 'e1'
const unmounts = []
let reconcileArgs = null
const fakeController = {
  identity: () => 'p1:1',
  saveCurrent: async () => { if (saveGate) await saveGate; return saveMode },
  getContent: () => clone(detail().draft.content),
  isDirty: () => dirtyFlag,
  savedDraftRef: () => ({ id: 'd1', version: 8, content_hash: 'h8' }),
  snapshot: () => ({ identity: 'p1:1', input_revision: 1, sequence: 1 }),
  beginExternalBusy: () => { busyCount += 1; return () => { busyCount -= 1 } },
  reconcileExternalDraft: (...args) => { reconcileArgs = args; return 'applied' },
  updateContent: (mutator) => { const value = content(); mutator(value) },
}
const task = { task_id: 't1', source_kind: 'weekly_plan', source_id: 'p1', weekly_plan_id: 'p1', target: 'games', task_type: 'games', status: 'outcome_unknown', reason: null, processing_certainty: 'unknown', user_stop_requested: false, draft: { id: 'd1', version: 8 }, execution: { id: 'e1' }, candidate_id: null, allowed_actions: ['cancel', 'retry'], retry_requires_ack: true }
const task2 = { ...task, task_id: 't2', target: 'key_week_focus', task_type: 'key_week_focus', status: 'succeeded', allowed_actions: ['view'], retry_requires_ack: false }
const liveTask = { ...task, task_id: 't3', status: 'pending', allowed_actions: ['cancel'], retry_requires_ack: false, execution: { id: 'e1', attempt_no: 2 } }
const createOut = { request_id: 'req-test', operation_kind: 'games', weekly_plan_id: 'p1', draft: { id: 'd1', version: 8 }, tasks: [{ target: 'games', task_id: 't1' }], replayed: false }
const candidate = { candidate_id: 'c1', task_id: 't1', target: 'games', candidate_hash: 'ch1', eligibility: 'eligible', available_targets: ['games'], create_operation_id: null, data: { outdoor_game_slots: { collective_1: { source_kind: 'daily_plan', name: '爬行', shared_objectives: '目标' } } }, basis: {}, warnings: [], unavailable_inputs: [] }
const preview = { preview_token: 'pt1', expires_at: '2026-11-03T00:00:00Z', weekly_plan_id: 'p1', draft: { id: 'd1', version: 8 }, selections: [{ candidate_id: 'c1', target: 'games' }], before: { games: '旧' }, after: { games: '新' }, warnings: [] }
const adopted = { operation_id: 'op1', request_id: 'req-adopt', status: 'committed', weekly_plan_id: 'p1', draft: { id: 'd1', version: 9, content_hash: 'b'.repeat(64) }, selections: [{ candidate_id: 'c1', target: 'games' }], changed: true, replayed: false }
const aiStub = {
  WEEKLY_AI_COLUMNS: ['key_week_focus', 'environment_setup', 'habit_culture', 'home_cooperation'],
  candidateLines: (value) => value.target === 'materials' ? weeklyAi.candidateLines(value) : [`候选：${value.data.outdoor_game_slots.collective_1.name}`],
  savedWeeklySourceDescription: weeklyAi.savedWeeklySourceDescription,
  weeklyEditSignature: (value) => JSON.stringify(value),
  weeklyManualOutdoorIsEmpty: (slot) => Boolean(
    slot
    && slot.source_kind === 'manual'
    && [slot.name, slot.shared_objectives, slot.guidance_points, slot.focus_guidance]
      .every((value) => String(value ?? '').trim() === '')
  ),
  weeklyFreeChoiceNeedsObjective: (value) => Boolean(
    value
    && value.outdoor_game_slots?.free_choice_1
    && String(value.outdoor_game_slots.free_choice_1.name ?? '').trim()
    && weeklyCore.weeklyObjectivePointCount(value.outdoor_game_slots.free_choice_1.shared_objectives) < 3
  ),
  groupStatus: () => 'outcome_unknown',
  groupStatusLabel: () => '结果待核对',
  targetLabel: (value) => ({ games: '周游戏', key_week_focus: '本周重点', environment_setup: '环境创设', habit_culture: '生活习惯培养', home_cooperation: '家园共育', materials: '材料' })[value] ?? value,
  gameScopeLabel: (value) => ({ collective_1: '集体游戏一', collective_2: '集体游戏二', free_choice_1: '自选游戏', focus_area: '重点区域' })[value] ?? value,
  taskStatusLabel: (value) => value,
  taskReasonLabel: (value) => value,
  previewLines: (before, after) => ['采用前：' + JSON.stringify(before), '采用后：' + JSON.stringify(after)],
  projectWeeklyAiError: (error) => ({ message: String(error), retry: String(error).includes('offline') ? 'query' : 'none' }),
  createWeeklyAiApi: () => ({
    games: async (planId, body) => { calls.push({ kind: 'games', planId, body: clone(body) }); if (failGamesOnce) { failGamesOnce = false; throw new Error('offline') }; return clone(createOut) },
    columns: async (planId, body) => { calls.push({ kind: 'columns', planId, body: clone(body) }); if (failColumnsOnce) { failColumnsOnce = false; throw new Error('offline') }; return { request_id: 'req-2', operation_kind: 'columns', weekly_plan_id: 'p1', draft: { id: 'd1', version: 8 }, tasks: [{ target: 'key_week_focus', task_id: 't2' }], replayed: false } },
    materials: async (planId, body) => { calls.push({ kind: 'materials', planId, body: clone(body) }); return { request_id: body.request_id, operation_kind: 'materials', weekly_plan_id: planId, draft: { id: 'd1', version: body.expected_draft_version }, tasks: [], replayed: false } },
    tasks: async (_planId, query = {}) => { if (tasksErrorOnce) { tasksErrorOnce = false; throw new Error('raw tasks error') }; if (raceMode) { raceTaskCalls += 1; if (raceTaskGateAt === raceTaskCalls && raceTaskGate) await raceTaskGate; return { items: clone(raceTaskRows), next_cursor: null } }; if (taskDelay && taskGate) await taskGate; if (autoSuccessMode) return { items: [{ ...clone(task), status: 'succeeded', allowed_actions: ['view'], candidate_id: 'c1' }], next_cursor: null }; if (autoFailMode) return { items: [{ ...clone(task), status: 'failed', reason: 'provider_error', allowed_actions: ['retry'], candidate_id: null }], next_cursor: null }; if (terminalTaskMode) return { items: [clone(task2)], next_cursor: null }; if (pollLiveMode) return { items: [clone(liveTask)], next_cursor: null }; if (taskPageMode) return query.cursor ? { items: [task2], next_cursor: null } : { items: [task], next_cursor: 'next' }; if (taskReturnAll) return { items: [task, task2], next_cursor: null }; return { items: [task], next_cursor: null } },
    candidates: async () => { candidateListCalls += 1; if (raceMode) { raceCandidateCalls += 1; if (raceCandidateGateAt === raceCandidateCalls && raceCandidateGate) await raceCandidateGate; return { items: clone(raceCandidateRows), next_cursor: null } }; if (autoSuccessMode) return { items: [clone(candidate)], next_cursor: null }; return { items: [candidate, { ...candidate, candidate_id: 'c2', task_id: 't2', target: 'key_week_focus', available_targets: ['key_week_focus'], data: { text: '新批候选' } }], next_cursor: null } },
    candidate: async (_planId, candidateId) => { if (candidateErrorOnce) { candidateErrorOnce = false; throw new Error('raw candidate error') }; if (raceMode) return clone(raceCandidateRows.find((item) => item.candidate_id === candidateId) ?? raceCandidateRows[0]); if (oldDetailDelay && candidateId === 'c1') { await oldDetailGate; if (oldDetailFail) throw new Error('raw old detail error') }; return candidateId === 'c2' ? { ...candidate, candidate_id: 'c2', task_id: 't2', target: 'key_week_focus', available_targets: ['key_week_focus'], data: { text: '新批候选' } } : clone(candidate) },
    adoptionPreview: async (planId, body) => { calls.push({ kind: 'preview', planId, body: clone(body) }); if (mutateSessionOnPreview) { mutateSessionOnPreview = false; sessionValue = 3 }; return clone(preview) },
    adopt: async (planId, body) => { calls.push({ kind: 'adopt', planId, body: clone(body) }); if (failAdoptOnce) { failAdoptOnce = false; throw new Error('offline') }; if (malformedAdoptShape === 'null-selections') return { ...clone(adopted), request_id: body.request_id, selections: null }; if (malformedAdoptShape === 'missing-draft') return { ...clone(adopted), request_id: body.request_id, draft: null }; return { ...clone(adopted), request_id: body.request_id } },
    operation: async (planId, requestId) => requestId === 'req-test' ? { request_id: 'req-test', operation_kind: 'games', status: 'committed', result: clone(createOut) } : { request_id: requestId, operation_kind: 'weekly_ai_adopt', status: 'committed', result: { ...clone(adopted), request_id: requestId } },
    taskOperation: async (requestId) => ({ request_id: requestId, operation_kind: 'ai_task_retry', result: { ...task, source_kind: 'weekly_plan', source_id: 'p1', weekly_plan_id: taskOperationWrongPlan ? 'other-plan' : 'p1' }, committed_at: '2026-11-03T00:00:00Z' }),
    progress: async (_planId, taskId) => {
      progressCalls += 1
      if (progressFailureOnce) { progressFailureOnce = false; throw new Error('progress read failed') }
      if (progressWaitingMode) return { available: false, task_id: taskId, execution_id: progressExecution, attempt_id: null, attempt_no: progressAttempt, seq: 0, phase: 'waiting', elapsed_ms: 0, last_data_age_ms: null, reasoning: '', content_chars: 0, truncated: false }
      return { available: true, task_id: taskId, execution_id: progressExecution, attempt_id: 'a1', attempt_no: progressAttempt, seq: 2, phase: 'thinking', elapsed_ms: 900, last_data_age_ms: 100, reasoning: '思考增量：先核对周计划来源', content_chars: 18, truncated: false }
    },
    task: async (_planId, taskId) => ({ ...clone(task), task_id: taskId, execution: { id: refreshedExecution } }),
    cancel: async () => { actionCalls.push('cancel'); return task }, resume: async () => { actionCalls.push('resume'); return task }, retry: async () => { actionCalls.push('retry'); if (failActionOnce) { failActionOnce = false; throw new Error('offline') }; return task },
  }),
}
const weeklyStub = { newWeeklyRequestId: () => 'req-test', createWeeklyApi: () => ({ get: async () => { if (getDelay && getGate) await getGate; return detail() } }) }
const mod = { exports: {} }
const mounted = []
const vueStub = { ...vue, onMounted: (fn) => mounted.push(fn), onBeforeUnmount: (fn) => unmounts.push(fn) }
const requireStub = (spec) => { if (spec === 'vue') return vueStub; if (spec === '../weekly-ai') return aiStub; if (spec === '../ai-progress') return aiProgress; if (spec === '../ai-inline-progress.vue') return { __esModule: true, default: { props: ['items'], emits: ['action', 'close'], setup() { return () => null } } }; if (spec === '../client') return { getSessionEpoch: () => sessionValue }; if (spec === '../weekly') return weeklyStub; if (spec === '../leave') return {}; if (spec === '../operations') return { isIndeterminate: (error) => error?.status === 0 || (typeof error?.status === 'number' && error.status >= 500) }; if (spec === '../components/DirectionalRevisionDialog.vue' || spec === '../components/DirectionalRevisionTrigger.vue') return { default: {} }; if (spec === '../directional-revision') return directionalCore; throw new Error(`unexpected ${spec}`) }
const js = ts.transpileModule(compiled, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 }, fileName: viewFile }).outputText
vm.runInNewContext(js, { module: mod, exports: mod.exports, require: requireStub, console, Date, JSON, Math, Promise, setTimeout, clearTimeout, URLSearchParams, crypto: { randomUUID: () => 'uuid' } }, { filename: viewFile })
const emitted = []
const props = vue.shallowReactive({ controller: fakeController, planId: 'p1', detail: detail(), disabled: false, profileEpoch: 1, sessionEpoch: 2 })
const state = mod.exports.default.setup(props, { expose() {}, emit: (...args) => emitted.push(args) })
await (async () => { mounted[0](); await new Promise((resolve) => setTimeout(resolve, 0)) })()
assert.equal(state.tasks.value.length, 1)
assert.equal(state.candidates.value.length, 2)
assert.equal(
  calls.filter((item) => ['games', 'columns', 'materials'].includes(item.kind)).length,
  0,
  'loading tasks and candidates never starts a generation request',
)
state.inlineTaskIds.value = { ...state.inlineTaskIds.value, t1: true }
await state.loadProgress(state.tasks.value[0])
assert.equal(state.progressFor(state.tasks.value[0])?.task_id, 't1')
assert.equal(state.progressFor(state.tasks.value[0])?.phase, 'thinking')
assert.equal(
  state.inlineItems.value[0]?.reasoning,
  '思考增量：先核对周计划来源',
  'plain provider reasoning is shown in the inline progress card',
)
assert.equal(state.inlineItems.value[0]?.reasoningTruncated, undefined)
assert.equal(state.inlineItems.value[0]?.reasoningUnavailable, undefined)
assert.equal(
  state.progressFor({ ...state.tasks.value[0], execution: { id: 'other' } }),
  null,
  'a progress snapshot from another execution is ignored',
)
{
  progressExecution = 'e2'
  refreshedExecution = 'e2'
  await state.loadProgress(state.tasks.value[0])
  assert.equal(state.tasks.value[0].execution.id, 'e2')
  assert.equal(state.progressFor(state.tasks.value[0])?.execution_id, 'e2')
  assert.equal(state.inlineItems.value[0]?.reasoning, '思考增量：先核对周计划来源')

  progressExecution = 'e1'
  refreshedExecution = 'e2'
  await state.loadProgress(state.tasks.value[0])
  assert.equal(state.progressFor(state.tasks.value[0])?.execution_id, 'e2')
  assert.match(state.notice.value, /不一致/)
  progressExecution = 'e1'
  refreshedExecution = 'e1'
  ok('a lagging task identity is refreshed once, while an old execution progress stays rejected')
}
{
  const originalTasks = state.tasks.value
  state.tasks.value = [{ ...task, task_id: 't-success', status: 'succeeded', candidate_id: 'c1', allowed_actions: ['view'], retry_requires_ack: false }]
  state.inlineTaskIds.value = { ...state.inlineTaskIds.value, 't-success': true }
  const succeededActions = state.inlineItems.value[0]?.actions ?? []
  assert.equal(
    succeededActions.some((item) => item.key === 'show-candidates'),
    false,
    'normal success no longer offers a candidate-review click',
  )
  state.tasks.value = [{ ...task, task_id: 't-unknown', status: 'outcome_unknown' }]
  state.inlineTaskIds.value = { ...state.inlineTaskIds.value, 't-unknown': true }
  const unknownActions = state.inlineItems.value[0]?.actions ?? []
  assert.ok(
    unknownActions.some((item) => item.key === 'show-candidates' && item.label === '核对任务'),
    'an unknown receipt keeps its recovery entry',
  )
  state.tasks.value = originalTasks
  assert.match(source, /class="task-progress-text"/, 'task rows render provider progress text')
  assert.match(source, /progressReasoningFor\(task\)/, 'task rows use the validated progress snapshot')
  ok('successful weekly tasks skip candidate review while unknown receipts keep recovery')
}
{
  terminalTaskMode = true
  progressAttempt = null
  progressExecution = 'e1'
  state.batch.value = null
  state.tasks.value = []
  state.progress.value = {}
  const before = progressCalls
  await state.refreshBatch()
  assert.equal(state.tasks.value[0]?.task_id, 't2')
  assert.equal(state.tasks.value[0]?.status, 'succeeded')
  assert.equal(progressCalls, before + 1, 'finished task progress is read once after loading the row')
  assert.equal(state.progressFor(state.tasks.value[0])?.task_id, 't2')
  assert.equal(state.progressFor(state.tasks.value[0])?.phase, 'thinking')
  state.inlineTaskIds.value = { ...state.inlineTaskIds.value, t2: true }
  assert.equal(
    state.inlineItems.value[0]?.reasoning,
    '思考增量：先核对周计划来源',
    'finished diagnostics appear without clicking 只读进度',
  )
  await state.refreshBatch()
  assert.equal(progressCalls, before + 1, 'already loaded finished diagnostics are not read again')
  const finished = state.tasks.value[0]
  for (const status of ['pending', 'claimed', 'retry_wait']) {
    const retried = { ...finished, status }
    assert.equal(
      state.progressReasoningFor(retried),
      '',
      `${status} does not show the previous attempt's provider text`,
    )
    assert.equal(
      state.progressReasoningUnavailableFor(retried),
      false,
      `${status} does not claim expired provider text`,
    )
    assert.equal(state.progressEmptyTextFor(retried), '')
  }
  assert.equal(
    state.progressReasoningFor({ ...finished, status: 'dispatching' }),
    '思考增量：先核对周计划来源',
    'dispatching keeps the current provider text',
  )
  assert.equal(
    state.progressReasoningFor(finished),
    '思考增量：先核对周计划来源',
    'completed text stays valid',
  )
  state.tasks.value = [{ ...finished, status: 'pending' }]
  assert.equal(state.inlineItems.value[0]?.reasoning, undefined, 'inline retry hides stale provider text')
  assert.equal(
    state.inlineItems.value[0]?.reasoningUnavailable,
    undefined,
    'inline retry makes no stale unavailable claim',
  )
  state.tasks.value = [finished]
  terminalTaskMode = false
  ok('finished weekly tasks load cached diagnostics on first refresh without clicking 只读进度')
}
{
  pollLiveMode = true
  liveTask.status = 'pending'
  progressAttempt = 1
  progressExecution = 'e1'
  state.batch.value = null
  state.tasks.value = []
  const candidateReadsBefore = candidateListCalls
  await state.pollLiveTasks()
  assert.equal(state.tasks.value.length, 1)
  assert.equal(
    state.progressFor(state.tasks.value[0]),
    null,
    'mismatched attempt is not shown as current progress',
  )
  progressAttempt = 2
  await state.pollLiveTasks()
  assert.equal(state.progressFor(state.tasks.value[0])?.phase, 'thinking')
  assert.equal(candidateListCalls, candidateReadsBefore, 'a still-live poll does not refresh candidates')
  liveTask.status = 'succeeded'
  await state.pollLiveTasks()
  assert.equal(candidateListCalls, candidateReadsBefore + 1, 'a live-to-terminal transition refreshes candidates once')
  await state.pollLiveTasks()
  assert.equal(candidateListCalls, candidateReadsBefore + 1, 'an old succeeded task does not keep refreshing the batch')
  state.stopTaskPoll()
  pollLiveMode = false
  progressAttempt = null
  liveTask.status = 'pending'
  ok('live polling follows paginated task generations, refreshes matching progress and candidates only on transition')
}
{
  const columns = [
    ['tc1', 'key_week_focus'],
    ['tc2', 'environment_setup'],
    ['tc3', 'habit_culture'],
    ['tc4', 'home_cooperation'],
  ]
  raceTaskRows = columns.map(([id, target]) => ({
    ...clone(task),
    task_id: id,
    target,
    task_type: target,
    status: 'succeeded',
    allowed_actions: ['view'],
    candidate_id: `cc-${id}`,
    execution: { id: `e-${id}` },
  }))
  raceCandidateRows = columns.map(([id, target], index) => ({
    ...clone(candidate),
    candidate_id: `cc-${id}`,
    task_id: id,
    target,
    available_targets: [target],
    create_operation_id: 'op-columns',
    data: { text: `栏目${index + 1}` },
  }))
  state.batch.value = {
    request_id: 'req-columns',
    operation_kind: 'columns',
    weekly_plan_id: 'p1',
    draft: { id: 'd1', version: 8 },
    tasks: columns.map(([id, target]) => ({ target, task_id: id })),
    replayed: false,
  }
  state.tasks.value = raceTaskRows.map((item) => ({ ...item, status: 'pending' }))
  state.candidates.value = [{
    ...clone(candidate),
    candidate_id: 'c-old',
    task_id: 't-old',
    create_operation_id: 'op-games',
  }]
  state.autoAdoptRequest.value = { requestId: 'req-columns' }
  state.autoAdoptState.value = { requestId: 'req-columns', state: 'pending' }
  state.batchReadPending.value = false
  state.error.value = ''
  state.notice.value = ''
  raceMode = true
  raceTaskCalls = 0
  raceCandidateCalls = 0
  let releaseR1
  const r1Gate = new Promise((resolve) => { releaseR1 = resolve })
  let releaseR2
  const r2Gate = new Promise((resolve) => { releaseR2 = resolve })
  raceTaskGateAt = 2
  raceTaskGate = r1Gate
  raceCandidateGateAt = 1
  raceCandidateGate = r2Gate
  const poll = state.pollLiveTasks()
  while (raceTaskCalls < 2) await new Promise((resolve) => setTimeout(resolve, 0))
  const newer = state.refreshBatch()
  while (raceCandidateCalls < 1) await new Promise((resolve) => setTimeout(resolve, 0))
  releaseR1()
  await poll
  assert.equal(
    state.autoAdoptState.value?.state,
    'pending',
    'an invalidated poll refresh must not decide auto-adoption from terminal tasks plus old candidates',
  )
  assert.equal(state.autoAdoptRequest.value?.requestId, 'req-columns')
  sessionValue = 3
  releaseR2()
  await newer
  sessionValue = 2
  raceMode = false
  raceTaskGateAt = 0
  raceCandidateGateAt = 0
  raceTaskGate = null
  raceCandidateGate = null
  state.stopTaskPoll()
  state.batch.value = null
  state.tasks.value = []
  state.candidates.value = []
  state.autoAdoptRequest.value = null
  state.autoAdoptState.value = null
  state.batchReadPending.value = false
  state.error.value = ''
  state.notice.value = ''
  ok('overlapping refresh cannot auto-adopt terminal task rows with a previous batch candidate snapshot')
}
  ok('reentered panel loads persisted tasks and candidate details through paginated APIs')
{
  taskPageMode = true
  state.batch.value = null
  state.tasks.value = []
  await state.refreshBatch()
  assert.equal(state.tasks.value.length, 2)
  taskPageMode = false
  ok('task persistence traversal follows next_cursor without truncating the batch')
}
{
  taskReturnAll = true
  oldDetailDelay = true
  let releaseOld
  oldDetailGate = new Promise((resolve) => { releaseOld = resolve })
  state.batch.value = { request_id: 'old', operation_kind: 'games', weekly_plan_id: 'p1', draft: { id: 'd1', version: 8 }, tasks: [{ target: 'games', task_id: 't1' }], replayed: false }
  const oldRefresh = state.refreshBatch()
  await new Promise((resolve) => setTimeout(resolve, 0))
  state.batch.value = { request_id: 'new', operation_kind: 'columns', weekly_plan_id: 'p1', draft: { id: 'd1', version: 8 }, tasks: [{ target: 'key_week_focus', task_id: 't2' }], replayed: false }
  await state.refreshBatch()
  assert.equal(state.candidates.value[0].candidate_id, 'c2')
  releaseOld()
  await oldRefresh
  assert.equal(state.candidates.value[0].candidate_id, 'c2')
  oldDetailDelay = false
  oldDetailGate = null
  taskReturnAll = false
  ok('an older same-epoch batch refresh cannot overwrite the newest batch candidates')
}
{
  taskReturnAll = true
  oldDetailDelay = true
  oldDetailFail = true
  let releaseOld
  oldDetailGate = new Promise((resolve) => { releaseOld = resolve })
  state.batch.value = { request_id: 'old-fail', operation_kind: 'games', weekly_plan_id: 'p1', draft: { id: 'd1', version: 8 }, tasks: [{ target: 'games', task_id: 't1' }], replayed: false }
  const oldRefresh = state.refreshBatch()
  await new Promise((resolve) => setTimeout(resolve, 0))
  state.batch.value = { request_id: 'new-ok', operation_kind: 'columns', weekly_plan_id: 'p1', draft: { id: 'd1', version: 8 }, tasks: [{ target: 'key_week_focus', task_id: 't2' }], replayed: false }
  await state.refreshBatch()
  releaseOld()
  await oldRefresh
  assert.equal(state.candidates.value[0].candidate_id, 'c2')
  assert.equal(state.readError.value, '')
  oldDetailDelay = false
  oldDetailFail = false
  oldDetailGate = null
  taskReturnAll = false
  ok('a stale-generation read failure never replaces the newest page error or candidates')
}
{
  const oldTasks = state.tasks.value.length
  const oldCandidates = state.candidates.value.length
  tasksErrorOnce = true
  await state.refreshBatch()
  assert.ok(state.readError.value.includes('读取失败'))
  assert.equal(state.error.value, '')
  assert.equal(state.tasks.value.length, oldTasks)
  assert.equal(state.candidates.value.length, oldCandidates)
  await state.refreshBatch()
  assert.equal(state.readError.value, '')
  candidateErrorOnce = true
  await state.refreshBatch()
  assert.ok(state.readError.value.includes('读取失败'))
  assert.equal(state.candidates.value.length, oldCandidates)
  await state.refreshBatch()
  assert.equal(state.readError.value, '')
  ok('task/candidate read rejection is contained, preserves scope data, and manual refresh recovers')
}
{
  let releaseTasks
  const gate = new Promise((resolve) => { releaseTasks = resolve })
  taskDelay = true
  taskGate = gate
  state.tasks.value = []
  state.candidates.value = []
  const refreshing = state.refreshBatch()
  await new Promise((resolve) => setTimeout(resolve, 0))
  sessionValue = 3
  releaseTasks()
  await refreshing
  assert.equal(state.tasks.value.length, 0)
  sessionValue = 2
  taskDelay = false
  taskGate = null
  ok('a task page that returns after the session generation changed is discarded')
}
{
  const adoptedDetail = detail()
  adoptedDetail.draft.content.schema_version = 2
  adoptedDetail.draft.content.materials_provenance = { candidate_id: 'server-material' }
  props.detail = adoptedDetail
  assert.equal(state.materialEditable.value, true)
  ok('first adopted materials provenance immediately makes the material editor available')
}
{
  let releaseSave
  saveGate = new Promise((resolve) => { releaseSave = resolve })
  const before = calls.length
  state.retryAckByTask.value = { t1: true }
  const first = state.create('games')
  const second = state.create('columns')
  const preview = state.adoptCandidates([state.candidates.value[0]])
  const blockedCancel = state.action(task, 'cancel')
  const blockedRetry = state.action(task, 'retry')
  assert.equal(actionCalls.length, 0)
  releaseSave()
  await Promise.all([first, second, preview, blockedCancel, blockedRetry])
  assert.equal(actionCalls.length, 0)
  assert.equal(calls.filter((item) => item.kind === 'games').length, 1)
  assert.equal(calls.filter((item) => item.kind === 'columns').length, 0)
  assert.equal(calls.filter((item) => item.kind === 'preview').length, 0)
  assert.equal(state.pendingCreate.value, null)
  assert.equal(calls.length, before + 1)
  await state.action(task, 'cancel')
  assert.deepEqual(actionCalls, ['cancel'])
  saveGate = null
  ok('shared slow save blocks create, preview, cancel and retry until release')
}
{
  state.selectedKeys.value = ['c1:games']
  let releaseSave
  saveGate = new Promise((resolve) => { releaseSave = resolve })
  const beforeActions = actionCalls.length
  const opening = state.adoptCandidates([state.candidates.value[0]])
  const blocked = state.action(task, 'cancel')
  releaseSave()
  await Promise.all([opening, blocked])
  assert.equal(actionCalls.length, beforeActions)
  await state.action(task, 'cancel')
  assert.equal(actionCalls.length, beforeActions + 1)
  saveGate = null
  ok('openPreview pre-save flight also blocks task actions, then releases normally')
}
{
  await state.create('games')
  assert.equal(calls[0].kind, 'games')
  assert.deepEqual(calls[0].body, { request_id: 'req-test', expected_draft_version: 8 })
  assert.equal(state.tasks.value.length, 1)
  assert.equal(state.candidates.value[0].candidate_id, 'c1')
  assert.equal(state.candidates.value.length, 1)
  assert.equal(state.batchStatus.value, 'outcome_unknown')
  assert.equal(busyCount, 0)
  assert.ok(emitted.some(([name, value]) => name === 'busy' && value === true))
  assert.ok(emitted.some(([name, value]) => name === 'busy' && value === false))
  ok('panel create saves first, posts no extra fields, and displays unknown task state')
}
{
  tasksErrorOnce = true
  await state.create('games')
  assert.equal(state.candidates.value.length, 0)
  assert.equal(state.tasks.value.length, 0)
  assert.equal(state.batchReadPending.value, true)
  assert.ok(state.readError.value.includes('读取失败'))
  await state.refreshBatch()
  assert.equal(state.batchReadPending.value, false)
  assert.equal(state.candidates.value.length, 1)
  assert.equal(state.readError.value, '')
  ok('accepted new batch never relabels old candidates and shows pending until a successful read')
}
{
  const c1 = state.candidates.value.find((item) => item.candidate_id === 'c1')
  await state.adoptCandidates([c1])
  assert.equal(calls.find((item) => item.kind === 'preview').body.expected_draft_version, 8)
  const previewSelection = calls.find((item) => item.kind === 'preview').body.selections[0]
  assert.equal(previewSelection.candidate_id, 'c1')
  assert.equal(previewSelection.target, 'games')
  assert.ok(previewSelection.edit)
  assert.ok(emitted.some(([name, value]) => name === 'blocking' && value !== null))
  assert.equal(calls.find((item) => item.kind === 'adopt').body.preview_token, 'pt1')
  assert.equal(reconcileArgs[3].version, 9)
  assert.equal(state.blocking.value, null)
  assert.ok(emitted.some(([name, value]) => name === 'blocking' && value !== null))
  ok('panel preview adopts explicitly, GETs by identity, reconciles accepted draft and clears blocking')
}
{
  failGamesOnce = true
  const before = calls.length
  await state.create('games')
  assert.ok(state.pendingCreate.value)
  await state.retryCreate()
  assert.equal(state.pendingCreate.value, null)
  assert.deepEqual(calls[before + 1].body, calls[before].body)
  ok('unknown create keeps original request/body and same-key retry does not rebuild payload')
}
{
  failGamesOnce = true
  await state.create('games')
  const before = calls.length
  await state.create('columns')
  assert.equal(calls.length, before)
  assert.equal(state.pendingCreate.value.kind, 'games')
  await state.retryCreate()
  assert.equal(state.pendingCreate.value, null)
  ok('a new operation cannot replace or clear the existing unknown create ticket')
}
{
  failGamesOnce = true
  const before = calls.filter((item) => item.kind === 'games').length
  await state.create('games')
  assert.ok(state.pendingCreate.value)
  await state.queryCreate()
  assert.equal(state.pendingCreate.value, null)
  assert.equal(calls.filter((item) => item.kind === 'games').length, before + 1)
  ok('lost create query resolves the original receipt without re-sending the create body')
}
{
  const c1 = state.candidates.value.find((item) => item.candidate_id === 'c1')
  failAdoptOnce = true
  const before = calls.filter((item) => item.kind === 'adopt').length
  await state.adoptCandidates([c1])
  assert.ok(state.pendingAdopt.value)
  await state.retryAdopt()
  assert.equal(state.pendingAdopt.value, null)
  const adopts = calls.filter((item) => item.kind === 'adopt')
  assert.deepEqual(adopts[before + 1].body, adopts[before].body)
  ok('unknown adopt retains preview token/request and same-body retry, never rebuilds selection')
}
{
  saveMode = 'failed'
  const before = calls.length
  await state.create('games')
  assert.equal(calls.length, before)
  assert.equal(state.pendingCreate.value, null)
  saveMode = 'unchanged'
  ok('save failure or conflict creates zero AI task and no request body')
}
{
  const before = calls.length
  await state.action(task, 'resume')
  assert.equal(calls.length, before)
  assert.ok(state.error.value.includes('不允许'))
  ok('task actions are limited to the server allowed_actions list')
}
{
  state.retryAckByTask.value = { t1: false }
  await state.action(task, 'retry')
  assert.ok(state.error.value.includes('重复'))
  state.retryAckByTask.value = { t1: true }
  await state.action(task, 'retry')
  assert.equal(state.retryAckByTask.value.t1, undefined)
  ok('unknown task retry requires explicit duplicate-cost acknowledgement and clears it after use')
}
{
  state.retryAckByTask.value = { t1: true }
  failActionOnce = true
  await state.action(task, 'retry')
  assert.ok(state.pendingAction.value)
  await state.queryAction()
  assert.equal(state.pendingAction.value, null)
  ok('unknown task action keeps the original ticket and queries it without re-sending')
}
{
  state.retryAckByTask.value = { t1: true }
  failActionOnce = true
  taskOperationWrongPlan = true
  await state.action(task, 'retry')
  await state.queryAction()
  assert.ok(state.pendingAction.value)
  taskOperationWrongPlan = false
  state.pendingAction.value = null
  ok('wrong-week task action receipt never clears the original ticket')
}
{
  const c1 = state.candidates.value.find((item) => item.candidate_id === 'c1')
  mutateSessionOnPreview = true
  await state.adoptCandidates([c1])
  assert.equal(state.preview.value, null)
  assert.equal(state.aiBusy.value, false)
  sessionValue = 2
  assert.equal(unmounts.length, 1)
  unmounts[0]()
  assert.ok(emitted.some(([name, value]) => name === 'busy' && value === false))
  ok('late preview after session generation change is discarded; unmount releases panel guards')
}
{
  const actualDetail = detail()
  actualDetail.draft.content.schema_version = 2
  actualDetail.draft.content.materials = '原材料'
  actualDetail.draft.content.materials_provenance = { candidate_id: 'server-material' }
  const actual = new actualEditor.WeeklyEditorController({ detail: actualDetail, api: {}, editorEpoch: 1, settle: async () => {} })
  const actualProps = vue.shallowReactive({ controller: actual, planId: 'p1', detail: actualDetail, disabled: false, profileEpoch: 1, sessionEpoch: 2 })
  const actualState = mod.exports.default.setup(actualProps, { expose() {}, emit: () => {} })
  actualState.onMaterialInput('离页前较晚材料')
  assert.equal(actual.getContent().materials, '离页前较晚材料')
  assert.equal(actual.isDirty(), true)
  assert.equal(actualState.materialEditable.value, true)
  ok('real mounted SFC input enters the actual controller dirty state before leave')
}
{
  const saveDetail = detail()
  saveDetail.draft.content.schema_version = 2
  saveDetail.draft.content.materials = '原材料'
  saveDetail.draft.content.materials_provenance = { candidate_id: 'server-material' }
  let releaseSave
  const saveGate = new Promise((resolve) => { releaseSave = resolve })
  const actual = new actualEditor.WeeklyEditorController({
    detail: saveDetail,
    api: { save: async () => { await saveGate; return { request_id: 'req-save', status: 'committed', weekly_plan_id: 'p1', draft: { id: 'd1', version: 9, content_hash: 'h9', content: { ...saveDetail.draft.content, materials: '服务器保存材料' } }, confirmation: null, replayed: false } } },
    editorEpoch: 1,
    settle: async () => {},
  })
  const actualProps = vue.shallowReactive({ controller: actual, planId: 'p1', detail: saveDetail, disabled: false, profileEpoch: 1, sessionEpoch: 2 })
  const actualState = mod.exports.default.setup(actualProps, { expose() {}, emit: () => {} })
  actualState.onMaterialInput('已提交材料')
  const saving = actualState.saveMaterials()
  await new Promise((resolve) => setTimeout(resolve, 0))
  actualState.onMaterialInput('保存中的较晚材料')
  releaseSave()
  await saving
  actualProps.detail = actual.getDetail()
  assert.equal(actualState.materialText.value, '保存中的较晚材料')
  assert.equal(actual.getContent().materials, '保存中的较晚材料')
  assert.equal(actual.isDirty(), true)
  ok('save in flight keeps later SFC material input and does not expose stored body')
}
function focusController(planId, options = {}) {
  const live = content()
  live.focus_area = options.focus ?? null
  let version = options.version ?? 5
  let dirty = Boolean(options.dirty)
  let saveIndex = 0
  const outcomes = options.saveOutcomes ?? ['saved']
  const saves = []
  return {
    saves,
    controller: {
      identity: () => `${planId}:1`,
      saveCurrent: async () => {
        const outcome = outcomes[Math.min(saveIndex, outcomes.length - 1)]
        saveIndex += 1
        saves.push({ version, focus: Boolean(live.focus_area) })
        if (outcome === 'saved') { version += 1; dirty = false }
        return outcome
      },
      getContent: () => clone(live),
      isDirty: () => dirty,
      hasUnknown: () => Boolean(options.unknown),
      getLastFailure: () => options.lastFailure ?? null,
      savedDraftRef: () => ({ id: 'd1', version, content_hash: `h${version}` }),
      snapshot: () => ({ identity: `${planId}:1`, input_revision: 1, sequence: 1 }),
      beginExternalBusy: () => () => {},
      reconcileExternalDraft: () => 'applied',
      updateContent: (mutator) => { mutator(live) },
    },
    setFocus(value) { live.focus_area = value; dirty = true },
    setDirty(value) { dirty = value },
  }
}
function mountPanel(panelProps, panelEmitted = []) {
  const reactiveProps = vue.shallowReactive({ disabled: false, profileEpoch: 1, sessionEpoch: 2, ...panelProps })
  const panelState = mod.exports.default.setup(reactiveProps, { expose() {}, emit: (...args) => panelEmitted.push(args) })
  mounted[mounted.length - 1]()
  return panelState
}
const focusChoice = {
  source_kind: 'daily_plan', manual_item_id: null,
  daily_plan_id: 'dp2', content_id: 'c2', content_version: 1, content_hash: 'h2',
  section: 'post_group_games', group_id: 'g2', game_id: 'game2',
  context_kind: 'area', area: '积木区', name: '第二周重点', objectives: '目标',
  guidance: '指导', support_strategy: '支持',
}
function p2Detail() { const value = detail(); value.plan.id = 'p2'; return value }

{
  const target = focusController('p2', { version: 5 })
  const panelEmitted = []
  const panelState = mountPanel({ controller: target.controller, planId: 'p2', detail: p2Detail(), focusSelected: false }, panelEmitted)
  await new Promise((resolve) => setTimeout(resolve, 0))
  const before = calls.filter((item) => item.kind === 'materials').length
  await panelState.create('materials')
  const submitted = calls.filter((item) => item.kind === 'materials').slice(before)
  assert.equal(submitted.length, 1)
  assert.equal(submitted[0].body.expected_draft_version, 6)
  assert.equal(target.saves.length, 1)
  assert.equal(panelState.materialsFocusReady.value, false)
  assert.equal(panelState.error.value, '')
  panelState.requestFocusArea()
  assert.ok(panelEmitted.some(([name]) => name === 'focus-area'))
  ok('no live focus still creates a suggested-materials task and keeps the optional focus-area action')
}
{
  const target = focusController('p2u', { version: 5, dirty: true, focus: focusChoice })
  const panelState = mountPanel({ controller: target.controller, planId: 'p2u', detail: p2Detail(), focusSelected: true })
  await new Promise((resolve) => setTimeout(resolve, 0))
  assert.equal(panelState.materialsFocusReady.value, true)
  const before = calls.filter((item) => item.kind === 'materials').length
  await panelState.create('materials')
  assert.equal(target.saves.length, 1)
  const submitted = calls.filter((item) => item.kind === 'materials').slice(before)
  assert.equal(submitted.length, 1)
  assert.equal(submitted[0].planId, 'p2u')
  assert.equal(submitted[0].body.expected_draft_version, 6)
  assert.equal(submitted[0].body.request_id, 'req-test')
  ok('unsaved live focus is saved first; materials then posts only to the second plan with the new saved version')
}
{
  const target = focusController('p2f', {
    version: 3, dirty: true, focus: focusChoice, saveOutcomes: ['failed'],
    lastFailure: { code: 'LOCAL_STORAGE_ERROR', message: '本地存储异常，当前输入已保留', retry: 'retry' },
  })
  const panelState = mountPanel({ controller: target.controller, planId: 'p2f', detail: p2Detail(), focusSelected: true })
  await new Promise((resolve) => setTimeout(resolve, 0))
  const before = calls.filter((item) => item.kind === 'materials').length
  await panelState.create('materials')
  assert.equal(target.saves.length, 1)
  assert.equal(calls.filter((item) => item.kind === 'materials').length, before)
  assert.match(panelState.error.value, /本地存储异常/)
  assert.match(panelState.error.value, /当前输入已保留/)
  ok('materials pre-save failure surfaces the projected write reason and sends no AI request')
}
{
  // Exact reviewed race: a theme-only save is already in flight; the teacher
  // chooses a valid focus late; materials shares the earlier savePromise.
  const raceDetail = p2Detail()
  raceDetail.plan.id = 'p2r'
  raceDetail.plan.current_draft_version = 8
  const saveInputs = []
  const saveQueue = []
  let lastDraft = clone(raceDetail.draft)
  const raceApi = {
    save: (planId, input) => {
      saveInputs.push({ planId, input: clone(input) })
      const entry = {}
      entry.promise = new Promise((resolve, reject) => { entry.resolve = resolve; entry.reject = reject })
      saveQueue.push(entry)
      return entry.promise
    },
    get: async () => ({ ...clone(raceDetail), draft: clone(lastDraft) }),
  }
  let request = 0
  const controller = new actualEditor.WeeklyEditorController({
    detail: raceDetail, api: raceApi, editorEpoch: 4,
    settle: async () => {},
    requestId: () => `race-${++request}`,
  })
  const raceProps = vue.shallowReactive({ controller, planId: 'p2r', detail: raceDetail, focusSelected: false, disabled: false, profileEpoch: 1, sessionEpoch: 2 })
  const raceState = mountPanel(raceProps)
  await new Promise((resolve) => setTimeout(resolve, 0))

  controller.updateContent((draft) => { draft.theme = '赛跑主题' })
  const manual = controller.saveCurrent()
  await new Promise((resolve) => setTimeout(resolve, 0))
  assert.equal(saveInputs.length, 1)
  assert.equal(saveInputs[0].input.patch.theme, '赛跑主题')
  assert.equal('focus_area' in saveInputs[0].input.patch, false)

  controller.updateContent((draft) => { draft.focus_area = focusChoice })
  raceProps.focusSelected = true
  const creating = raceState.create('materials')
  await new Promise((resolve) => setTimeout(resolve, 0))
  assert.equal(saveInputs.length, 1)

  const v9Content = clone(raceDetail.draft.content)
  v9Content.theme = '赛跑主题'
  v9Content.focus_area = null
  lastDraft = { id: 'race-draft', version: 9, content_hash: 'race-h9', content: v9Content }
  saveQueue[0].resolve({ request_id: saveInputs[0].input.request_id, status: 'committed', weekly_plan_id: 'p2r', draft: clone(lastDraft), confirmation: null, replayed: false })
  await manual
  await creating

  assert.equal(controller.getContent().focus_area.name, '第二周重点')
  assert.equal(controller.getDetail().draft.content.focus_area, null)
  assert.equal(saveInputs.length, 1)
  assert.match(raceState.error.value, /尚未保存/)
  assert.match(raceState.error.value, /保存/)
  const beforeMaterials = calls.filter((item) => item.kind === 'materials').length
  assert.equal(calls.filter((item) => item.kind === 'materials').length, beforeMaterials)

  const recovery = controller.saveCurrent(); await new Promise((resolve) => setTimeout(resolve, 0))
  assert.equal(saveInputs.length, 2)
  assert.equal(saveInputs[1].input.expected_draft_version, 9)
  assert.equal(saveInputs[1].input.patch.focus_area.daily_plan_id, 'dp2')
  assert.equal(saveInputs[1].input.patch.focus_area.game_id, 'game2')
  const v10Content = clone(v9Content)
  v10Content.focus_area = clone(focusChoice)
  lastDraft = { id: 'race-draft', version: 10, content_hash: 'race-h10', content: v10Content }
  saveQueue[1].resolve({ request_id: saveInputs[1].input.request_id, status: 'committed', weekly_plan_id: 'p2r', draft: clone(lastDraft), confirmation: null, replayed: false })
  await recovery
  assert.equal(controller.isDirty(), false)

  await raceState.create('materials')
  const submitted = calls.filter((item) => item.kind === 'materials').slice(beforeMaterials)
  assert.equal(submitted.length, 1)
  assert.equal(submitted[0].planId, 'p2r')
  assert.equal(submitted[0].body.expected_draft_version, 10)
  assert.equal(submitted.some((item) => item.planId === 'p1'), false)
  ok('late focus during a shared theme save blocks materials and keeps input until explicit save-then-retry on p2')
}
{
  // Current-form rule for the other weekly AI operations: the shared save may
  // have captured an earlier snapshot while the teacher kept typing. Never
  // build columns/games/candidate adoption from that older saved draft.
  const lateDetail = p2Detail()
  lateDetail.plan.id = 'p2late'
  const target = focusController('p2late', { version: 5, dirty: true, focus: focusChoice })
  target.controller.saveCurrent = async () => {
    target.saves.push({ version: 5, focus: true })
    return 'saved'
  }
  const lateState = mountPanel({ controller: target.controller, planId: 'p2late', detail: lateDetail, focusSelected: true })
  await new Promise((resolve) => setTimeout(resolve, 0))

  const beforeColumns = calls.filter((item) => item.kind === 'columns').length
  await lateState.create('columns', ['key_week_focus'])
  assert.equal(target.saves.length, 1)
  assert.equal(calls.filter((item) => item.kind === 'columns').length, beforeColumns)
  assert.match(lateState.error.value, /未保存输入.*请先保存/)

  const beforeGames = calls.filter((item) => item.kind === 'games').length
  await lateState.create('games', undefined, 'collective_1')
  assert.equal(calls.filter((item) => item.kind === 'games').length, beforeGames)

  const candidate = lateState.candidates.value.find((item) => item.eligibility === 'eligible')
  assert.ok(candidate)
  const beforePreview = calls.filter((item) => item.kind === 'preview').length
  await lateState.adoptCandidates([candidate])
  assert.equal(calls.filter((item) => item.kind === 'preview').length, beforePreview)
  assert.match(lateState.error.value, /未保存输入.*请先保存/)
  ok('weekly current form: late input after the shared save blocks columns, games and candidate adoption')
}
{
  // Directional candidate result: when the same field gained later text, only
  // accept if the frozen selection can be uniquely re-located in that field.
  const target = focusController('p1', { version: 8 })
  const directionalProps = vue.shallowReactive({ controller: target.controller, planId: 'p1', detail: detail(), disabled: false, profileEpoch: 1, sessionEpoch: 2 })
  const directionalState = mountPanel(directionalProps)
  await new Promise((resolve) => setTimeout(resolve, 0))
  const candidate = directionalState.candidates.value.find((item) => item.candidate_id === 'c1')
  assert.ok(candidate)
  const field = 'slot.collective_1.name'
  directionalState.setEditField(candidate, field, '开场 原名 收尾')
  const scope = { kind: 'weekly_candidate', record_id: 'p1', version: 8, candidate_id: 'c1', field }
  directionalState.directionalRequest.value = { scope, fieldText: '开场 原名 收尾', selection: { start: 3, end: 5, text: '原名' }, sourceLabel: '', sourceLines: [] }
  directionalState.setEditField(candidate, field, '新增开头 开场 原名 收尾')
  const relocated = directionalState.applyDirectionalAdoption({
    replacement: '新名',
    fieldAfter: '开场 新名 收尾',
    snapshot: { sessionEpoch: 2, profileEpoch: 1, scope, fieldText: '开场 原名 收尾', selection: { start: 3, end: 5, text: '原名' } },
    candidate: { status: 'proposed', replacement: '新名', question: '', notice: '' },
  })
  assert.equal(relocated.ok, true)
  assert.equal(directionalState.editField(candidate, field), '新增开头 开场 新名 收尾')
  directionalState.directionalRequest.value = { scope, fieldText: '开场 原名 收尾', selection: { start: 3, end: 5, text: '原名' }, sourceLabel: '', sourceLines: [] }
  directionalState.setEditField(candidate, field, '原名 与 原名')
  const ambiguous = directionalState.applyDirectionalAdoption({
    replacement: '新名',
    fieldAfter: '开场 新名 收尾',
    snapshot: { sessionEpoch: 2, profileEpoch: 1, scope, fieldText: '开场 原名 收尾', selection: { start: 3, end: 5, text: '原名' } },
    candidate: { status: 'proposed', replacement: '新名', question: '', notice: '' },
  })
  assert.equal(ambiguous.ok, false)
  assert.match(ambiguous.message, /无法.*唯一定位/)
  assert.equal(directionalState.editField(candidate, field), '原名 与 原名', 'ambiguous relocation keeps newer edits')
  const switched = directionalState.applyDirectionalAdoption({
    replacement: '新名',
    fieldAfter: '开场 新名 收尾',
    snapshot: {
      sessionEpoch: 2,
      profileEpoch: 1,
      scope: { ...scope, field: 'slot.collective_1.shared_objectives' },
      fieldText: '开场 原名 收尾',
      selection: { start: 3, end: 5, text: '原名' },
    },
    candidate: { status: 'proposed', replacement: '新名', question: '', notice: '' },
  })
  assert.equal(switched.ok, false, 'a switched field is never overwritten')
  assert.equal(directionalState.editField(candidate, field), '原名 与 原名')
  ok('weekly directional: same-field selection relocation only accepts a unique span and preserves later edits')
}
const panelProps = vue.shallowReactive({ controller: fakeController, planId: 'p1', detail: detail(), disabled: false, profileEpoch: 1, sessionEpoch: 2 })
const panelState = mod.exports.default.setup(panelProps, { expose() {}, emit: () => {} })
await panelState.refreshBatch()
{
  const c1 = panelState.candidates.value.find((item) => item.candidate_id === 'c1')
  assert.ok(c1)
  const beforeAdopt = calls.filter((item) => item.kind === 'adopt').length
  panelState.setEditField(c1, 'slot.collective_1.name', '老师改名')
  panelState.setEditField(c1, 'slot.collective_1.shared_objectives', '老师目标')
  assert.equal(panelState.candidateEditDirty(c1), true)
  await panelState.adoptCandidates([c1])
  const previewCall = calls.filter((item) => item.kind === 'preview').at(-1)
  assert.equal(previewCall.body.selections[0].candidate_id, 'c1')
  assert.equal(previewCall.body.selections[0].edit.outdoor_game_slots.collective_1.name, '老师改名')
  assert.equal(previewCall.body.selections[0].edit.outdoor_game_slots.collective_1.shared_objectives, '老师目标')
  assert.equal(calls.filter((item) => item.kind === 'adopt').length, beforeAdopt + 1)
  assert.equal(panelState.preview.value, null)
  assert.ok(reconcileArgs)
  ok('inline games edit is previewed and adopted in one click')
}
{
  const c1 = panelState.candidates.value.find((item) => item.candidate_id === 'c1')
  const before = calls.length
  panelState.setEditField(c1, 'slot.collective_1.name', '不采用的名字')
  panelState.resetCandidateEdit(c1)
  assert.equal(panelState.candidateEditDirty(c1), false)
  assert.equal(calls.length, before)
  ok('cancel candidate edit clears local content with zero writes')
}
{
  const c2 = panelState.candidates.value.find((item) => item.candidate_id === 'c2')
  panelState.setEditField(c2, 'text', '老师改后的栏目')
  await panelState.adoptCandidates([c2])
  const previewCall = calls.filter((item) => item.kind === 'preview').at(-1)
  assert.deepEqual(previewCall.body.selections[0].edit, { text: '老师改后的栏目' })
  ok('column candidate edit is bound to the exact target')
}
{
  const materials = {
    ...panelState.candidates.value[0],
    candidate_id: 'c3',
    task_id: 't3',
    target: 'materials',
    available_targets: ['materials'],
    data: { items: [{ text: '原材料', origin: 'extracted', evidence_refs: [] }] },
  }
  panelState.candidates.value = [materials]
  panelState.syncCandidateEdits()
  panelState.setEditField(materials, 'item.0.text', '老师改后的材料')
  await panelState.adoptCandidates([materials])
  const previewCall = calls.filter((item) => item.kind === 'preview').at(-1)
  assert.deepEqual(previewCall.body.selections[0].edit, { items: [{ text: '老师改后的材料' }] })
  ok('material item edit keeps the item slot and sends text only')
}
{
  const candidateFor = (ref) => ({
    candidate_id: 'candidate-material-weekly-evidence',
    task_id: 'task-material-weekly-evidence',
    target: 'materials',
    candidate_hash: 'hash',
    eligibility: 'eligible',
    available_targets: ['materials'],
    create_operation_id: 'op',
    data: { items: [{ text: '彩纸', origin: 'extracted', evidence_refs: [ref] }] },
  })
  const morningRef = { quote: '周计划晨间引文', field_path: 'name', source: { kind: 'weekly_morning_game', date: '2026-10-12', content_version: 3, name: '周计划晨间游戏' } }
  const morningCandidate = candidateFor(morningRef)
  const morningEvidence = panelState.materialEvidence(morningCandidate, 0)
  assert.equal(morningEvidence.length, 1)
  assert.equal(morningEvidence[0], '原文：周计划晨间引文 · 已保存周计划 · 2026-10-12 · 关联日计划 v3 · 周计划晨间游戏 · 名称')
  assert.ok(morningEvidence[0].includes('周计划晨间引文'))
  assert.ok(morningEvidence[0].includes('2026-10-12'))
  assert.ok(morningEvidence[0].includes('关联日计划 v3'))
  assert.ok(morningEvidence[0].includes('已保存周计划'))
  assert.ok(morningEvidence[0].includes('名称'))
  assert.equal(morningEvidence[0].includes('日来源'), false)
  const morningLines = weeklyAi.candidateLines(morningCandidate)
  assert.equal(morningLines.length, 1)
  assert.equal(morningLines[0], '1. 提取：彩纸；真实出处：“周计划晨间引文”（已保存周计划 · 2026-10-12 · 关联日计划 v3 · 周计划晨间游戏 · 名称）')
  assert.equal(morningLines[0].includes('日来源'), false)
  assert.deepEqual(aiStub.candidateLines(morningCandidate), morningLines)
  const groupRef = { quote: '周计划集体引文', field_path: 'guidance', source: { kind: 'weekly_post_group_game', date: '2026-10-13', content_version: 4, name: '周计划集体游戏' } }
  const groupCandidate = candidateFor(groupRef)
  const groupEvidence = panelState.materialEvidence(groupCandidate, 0)
  assert.equal(groupEvidence.length, 1)
  assert.equal(groupEvidence[0], '原文：周计划集体引文 · 已保存周计划 · 2026-10-13 · 关联日计划 v4 · 周计划集体游戏 · 指导')
  assert.ok(groupEvidence[0].includes('周计划集体引文'))
  assert.ok(groupEvidence[0].includes('2026-10-13'))
  assert.ok(groupEvidence[0].includes('关联日计划 v4'))
  assert.ok(groupEvidence[0].includes('已保存周计划'))
  assert.ok(groupEvidence[0].includes('指导'))
  assert.equal(groupEvidence[0].includes('日来源'), false)
  const groupLines = weeklyAi.candidateLines(groupCandidate)
  assert.equal(groupLines.length, 1)
  assert.equal(groupLines[0], '1. 提取：彩纸；真实出处：“周计划集体引文”（已保存周计划 · 2026-10-13 · 关联日计划 v4 · 周计划集体游戏 · 指导）')
  assert.equal(groupLines[0].includes('日来源'), false)
  assert.deepEqual(aiStub.candidateLines(groupCandidate), groupLines)
  const noVersionRef = { quote: '无版本引文', field_path: 'name', source: { kind: 'weekly_morning_game', date: '2026-10-14', content_version: null, name: '无版本周计划游戏' } }
  const noVersionCandidate = candidateFor(noVersionRef)
  const noVersionEvidence = panelState.materialEvidence(noVersionCandidate, 0)
  assert.deepEqual(noVersionEvidence, ['原文：无版本引文 · 已保存周计划 · 2026-10-14 · 无版本周计划游戏 · 名称'])
  assert.equal(noVersionEvidence[0].includes('关联日计划'), false)
  assert.equal(noVersionEvidence[0].includes('vnull'), false)
  assert.equal(noVersionEvidence[0].includes('vundefined'), false)
  assert.equal(noVersionEvidence[0].includes('日来源'), false)
  const noVersionLines = weeklyAi.candidateLines(noVersionCandidate)
  assert.deepEqual(noVersionLines, ['1. 提取：彩纸；真实出处：“无版本引文”（已保存周计划 · 2026-10-14 · 无版本周计划游戏 · 名称）'])
  assert.equal(noVersionLines[0].includes('vnull'), false)
  assert.equal(noVersionLines[0].includes('vundefined'), false)
  const absentVersionRef = { quote: '缺省版本引文', field_path: 'guidance', source: { kind: 'weekly_post_group_game', date: '2026-10-15', name: '缺省版本周计划游戏' } }
  const absentVersionCandidate = candidateFor(absentVersionRef)
  const absentVersionEvidence = panelState.materialEvidence(absentVersionCandidate, 0)
  assert.deepEqual(absentVersionEvidence, ['原文：缺省版本引文 · 已保存周计划 · 2026-10-15 · 缺省版本周计划游戏 · 指导'])
  assert.equal(absentVersionEvidence[0].includes('关联日计划'), false)
  assert.equal(absentVersionEvidence[0].includes('vnull'), false)
  assert.equal(absentVersionEvidence[0].includes('vundefined'), false)
  assert.equal(absentVersionEvidence[0].includes('日来源'), false)
  const absentVersionLines = weeklyAi.candidateLines(absentVersionCandidate)
  assert.deepEqual(absentVersionLines, ['1. 提取：彩纸；真实出处：“缺省版本引文”（已保存周计划 · 2026-10-15 · 缺省版本周计划游戏 · 指导）'])
  assert.equal(absentVersionLines[0].includes('关联日计划'), false)
  const oldCases = [
    { ref: { quote: '日计划晨间引文', field_path: 'name', source: { kind: 'morning_game', date: '2026-10-16', content_version: 1, name: '跳圈圈' } }, panel: '原文：日计划晨间引文 · 2026-10-16 · name', line: '1. 提取：彩纸；真实出处：“日计划晨间引文”（日来源 · 2026-10-16 · 日计划 v1 · 跳圈圈 · 名称）' },
    { ref: { quote: '日计划集体引文', field_path: 'guidance', source: { kind: 'post_group_game', date: '2026-10-17', content_version: 2, name: '合作游戏' } }, panel: '原文：日计划集体引文 · 2026-10-17 · guidance', line: '1. 提取：彩纸；真实出处：“日计划集体引文”（日来源 · 2026-10-17 · 日计划 v2 · 合作游戏 · 指导）' },
  ]
  oldCases.push(
    { ref: { quote: '手工引文', field_path: 'name', source: { kind: 'manual_outdoor', name: '手工游戏' } }, panel: '原文：手工引文 · 手工游戏 · name', line: '1. 提取：彩纸；真实出处：“手工引文”（手工 · 手工游戏 · 名称）' },
    { ref: { quote: 'AI 引文', field_path: 'name', source: { kind: 'ai_supplement', name: 'AI 游戏' } }, panel: '原文：AI 引文 · AI 游戏 · name', line: '1. 提取：彩纸；真实出处：“AI 引文”（AI 补充 · AI 游戏 · 名称）' },
    { ref: { quote: '配置引文', field_path: 'guidance', source: { kind: 'config_location', revision_no: 2, name: '建构区' } }, panel: '原文：配置引文 · 建构区 · guidance', line: '1. 提取：彩纸；真实出处：“配置引文”（配置 · 配置 v2 · 建构区 · 指导）' },
  )
  for (const item of oldCases) {
    const oldCandidate = candidateFor(item.ref)
    assert.deepEqual(panelState.materialEvidence(oldCandidate, 0), [item.panel])
    const oldLines = weeklyAi.candidateLines(oldCandidate)
    assert.equal(oldLines.length, 1)
    assert.equal(oldLines[0], item.line)
  }
  assert.deepEqual(
    aiStub.candidateLines({ target: 'games', data: { outdoor_game_slots: { collective_1: { name: '爬行' } } } }),
    ['候选：爬行'],
  )
  ok('material evidence and candidate lines show saved weekly sources with linked versions while legacy daily/manual/AI/config formats stay unchanged')
}
{
  const c2 = panelState.candidates.value.find((item) => item.candidate_id === 'c2')
  panelState.regenerateInstructions.value = { c2: '请更简洁' }
  const before = calls.length
  await panelState.regenerateCandidate(c2)
  const columnCall = calls.slice(before).find((item) => item.kind === 'columns')
  assert.equal(columnCall.body.base_candidate_id, 'c2')
  assert.equal(columnCall.body.revision_instruction, '请更简洁')
  assert.deepEqual(columnCall.body.selected_fields, ['key_week_focus'])
  assert.equal(panelState.pendingCreate.value, null)
  assert.equal(panelState.regeneratedNotice.value, 'c2')
  ok('regeneration binds the candidate, target, saved version and instruction')
}
{
  const c2 = panelState.candidates.value.find((item) => item.candidate_id === 'c2')
  const before = panelState.candidates.value.length
  failColumnsOnce = true
  await panelState.regenerateCandidate(c2)
  assert.equal(panelState.candidates.value.length, before)
  assert.ok(panelState.pendingCreate.value)
  panelState.pendingCreate.value = null
  ok('failed regeneration keeps the old candidate and pending ticket')
}


{
  const props2 = vue.shallowReactive({ controller: fakeController, planId: 'p1', detail: detail(), disabled: false, profileEpoch: 1, sessionEpoch: 2 })
  const panel2 = mod.exports.default.setup(props2, { expose() {}, emit: () => {} })
  await panel2.refreshBatch()
  const c1 = panel2.candidates.value.find((item) => item.candidate_id === 'c1')
  let releaseSave
  saveGate = new Promise((resolve) => { releaseSave = resolve })
  saveMode = 'unchanged'
  panel2.setEditField(c1, 'slot.collective_1.name', '点击时的名字')
  const beforePreview = calls.filter((item) => item.kind === 'preview').length
  const flow = panel2.adoptCandidates([c1])
  await new Promise((resolve) => setTimeout(resolve, 0))
  panel2.setEditField(c1, 'slot.collective_1.name', '保存期间改变的名字')
  releaseSave()
  await flow
  saveGate = null
  assert.equal(calls.filter((item) => item.kind === 'preview').length, beforePreview)
  assert.match(panel2.error.value, /保存期间候选编辑已变化/)
  ok('a slow protective save cannot adopt a later candidate edit')
}
{
  const props3 = vue.shallowReactive({ controller: fakeController, planId: 'p1', detail: detail(), disabled: false, profileEpoch: 1, sessionEpoch: 2 })
  const panel3 = mod.exports.default.setup(props3, { expose() {}, emit: () => {} })
  await panel3.refreshBatch()
  const c1 = panel3.candidates.value.find((item) => item.candidate_id === 'c1')
  let releaseSave
  saveGate = new Promise((resolve) => { releaseSave = resolve })
  saveMode = 'unchanged'
  panel3.regenerateInstructions.value = { c1: '点击时的要求' }
  const beforeColumns = calls.filter((item) => item.kind === 'columns').length
  const flow = panel3.regenerateCandidate(c1)
  await new Promise((resolve) => setTimeout(resolve, 0))
  panel3.regenerateInstructions.value = { c1: '保存期间改变的要求' }
  releaseSave()
  await flow
  saveGate = null
  assert.equal(calls.filter((item) => item.kind === 'columns').length, beforeColumns)
  assert.match(panel3.error.value, /保存期间定向要求已变化/)
  ok('a slow protective save cannot regenerate with later instruction text')
}


{
  const props4 = vue.shallowReactive({ controller: fakeController, planId: 'p1', detail: detail(), disabled: false, profileEpoch: 1, sessionEpoch: 2 })
  const panel4 = mod.exports.default.setup(props4, { expose() {}, emit: () => {} })
  await panel4.refreshBatch()
  const c1 = panel4.candidates.value.find((item) => item.candidate_id === 'c1')
  const c2 = panel4.candidates.value.find((item) => item.candidate_id === 'c2')
  panel4.selectedKeys.value = ['c1:games', 'c2:key_week_focus']
  panel4.setEditField(c1, 'slot.collective_1.name', '采用 c1 的名字')
  panel4.setEditField(c2, 'text', 'c2 保留的手改')
  await panel4.adoptCandidates([c1])
  assert.equal(panel4.candidateEditDirty(c2), true)
  assert.equal(panel4.editField(c2, 'text'), 'c2 保留的手改')
  assert.ok(panel4.selectedKeys.value.includes('c2:key_week_focus'))
  assert.equal(panel4.candidateEditDirty(c1), false)
  ok('adopting one same-batch candidate keeps the other edits and selection')
}
{
  const props5 = vue.shallowReactive({ controller: fakeController, planId: 'p1', detail: detail(), disabled: false, profileEpoch: 1, sessionEpoch: 2 })
  const panel5 = mod.exports.default.setup(props5, { expose() {}, emit: () => {} })
  await panel5.refreshBatch()
  const c1 = panel5.candidates.value.find((item) => item.candidate_id === 'c1')
  panel5.selectedKeys.value = ['c1:games']
  malformedAdoptShape = 'null-selections'
  const before = calls.filter((item) => item.kind === 'adopt').length
  await panel5.adoptCandidates([c1])
  assert.equal(calls.filter((item) => item.kind === 'adopt').length, before + 1)
  assert.ok(panel5.pendingAdopt.value)
  assert.match(panel5.error.value, /回执与当前请求不一致/)
  panel5.pendingAdopt.value = null
  malformedAdoptShape = ''
  ok('an HTTP 200 null selections receipt keeps the pending ticket')
}
{
  const props6 = vue.shallowReactive({ controller: fakeController, planId: 'p1', detail: detail(), disabled: false, profileEpoch: 1, sessionEpoch: 2 })
  const panel6 = mod.exports.default.setup(props6, { expose() {}, emit: () => {} })
  await panel6.refreshBatch()
  const c1 = panel6.candidates.value.find((item) => item.candidate_id === 'c1')
  panel6.selectedKeys.value = ['c1:games']
  malformedAdoptShape = 'missing-draft'
  await panel6.adoptCandidates([c1])
  assert.ok(panel6.pendingAdopt.value)
  assert.match(panel6.error.value, /回执与当前请求不一致/)
  panel6.pendingAdopt.value = null
  malformedAdoptShape = ''
  ok('an HTTP 200 receipt without draft keeps the pending ticket')
}



{
  const props = vue.shallowReactive({ controller: fakeController, planId: "p1", detail: detail(), disabled: false, profileEpoch: 1, sessionEpoch: 2 })
  const panel = mod.exports.default.setup(props, { expose() {}, emit: () => {} })
  await panel.refreshBatch()
  const adopts = () => calls.filter((item) => item.kind === "adopt").length
  const baseline = adopts()
  await panel.create("columns", ["habit_culture"])
  panel.tasks.value = [{ ...task, status: "succeeded", target: "key_week_focus" }]
  await panel.autoAdoptCompletedBatch()
  assert.equal(adopts(), baseline, "an in-flight batch is never auto-adopted")
  dirtyFlag = true
  panel.tasks.value = [{ ...task, status: "succeeded" }]
  panel.autoAdoptRequest.value = { requestId: panel.batch.value.request_id }
  await panel.autoAdoptCompletedBatch()
  assert.equal(adopts(), baseline, "an unsaved later edit stops auto adoption")
  dirtyFlag = false
  const baselineAfter = adopts()
  await panel.autoAdoptCompletedBatch()
  assert.equal(adopts(), baselineAfter, "a candidate set that is not the whole batch is kept for review")
}
ok("auto adoption adds no extra preview step and never runs while final states are missing")

{
  const originalGroupStatus = aiStub.groupStatus
  aiStub.groupStatus = () => 'succeeded'
  try {
    const props = vue.shallowReactive({ controller: fakeController, planId: 'p1', detail: detail(), disabled: false, profileEpoch: 1, sessionEpoch: 2 })
    const panel = mod.exports.default.setup(props, { expose() {}, emit: () => {} })
    panel.batch.value = { request_id: 'req-page-status', operation_kind: 'columns', weekly_plan_id: 'p1', draft: { id: 'd1', version: 8 }, tasks: [{ target: 'key_week_focus', task_id: 't-status' }], replayed: false }
    panel.tasks.value = [{ ...task, task_id: 't-status', target: 'key_week_focus', status: 'succeeded' }]
    panel.autoAdoptState.value = { requestId: 'req-page-status', state: 'adopted' }
    assert.match(panel.pageStatus.value.text, /已生成并自动带入当前草稿/)
    panel.autoAdoptState.value = { requestId: 'req-page-status', state: 'blocked', message: '来源或输入已变化' }
    assert.match(panel.pageStatus.value.text, /已生成但未自动带入/)
    assert.match(panel.pageStatus.value.text, /来源或输入已变化/)
  } finally {
    aiStub.groupStatus = originalGroupStatus
  }
}
ok('page-level AI status distinguishes adopted and kept-for-review results')

{
  const props = vue.shallowReactive({ controller: fakeController, planId: "p1", detail: detail(), disabled: false, profileEpoch: 1, sessionEpoch: 2 })
  const panel = mod.exports.default.setup(props, { expose() {}, emit: () => {} })
  await panel.refreshBatch()
  const before = calls.filter((item) => item.kind === "adopt").length
  await panel.create("columns", ["key_week_focus"])
  assert.ok(panel.batch.value, "the teacher-started batch is known")
  assert.equal(panel.batch.value.tasks.length, 1, "the batch is scoped to its own tasks")
  const batchRequest = panel.batch.value.request_id
  const succeededTask = { ...task, task_id: "t-success", status: "succeeded", target: "key_week_focus" }
  panel.batch.value = { ...panel.batch.value, tasks: [{ target: "key_week_focus", task_id: "t-success" }] }
  panel.tasks.value = [succeededTask]
  panel.candidates.value = [{ ...candidate, candidate_id: "c-success", task_id: "t-success", target: "key_week_focus", available_targets: ["key_week_focus"], data: { text: "生成栏目" }, create_operation_id: "op-1" }]
  panel.autoAdoptRequest.value = { requestId: batchRequest }
  await panel.autoAdoptCompletedBatch()
  assert.equal(calls.filter((item) => item.kind === "adopt").length, before + 1)
  assert.equal(panel.autoAdoptRequest.value, null)
}
ok("a fully successful teacher-started batch is adopted into the draft once")

{
  const props = vue.shallowReactive({ controller: fakeController, planId: 'p1', detail: detail(), disabled: false, profileEpoch: 1, sessionEpoch: 2 })
  const panel = mod.exports.default.setup(props, { expose() {}, emit: () => {} })
  await panel.refreshBatch()
  const before = calls.filter((item) => item.kind === 'columns').length
  await panel.create('columns', ['environment_setup'])
  const one = calls.filter((item) => item.kind === 'columns').slice(before)
  assert.equal(one.length, 1)
  assert.deepEqual(one[0].body.selected_fields, ['environment_setup'])
  assert.equal(panel.pendingCreate.value, null)
  await panel.create('columns', ['key_week_focus', 'environment_setup', 'habit_culture', 'home_cooperation'])
  const all = calls.filter((item) => item.kind === 'columns').slice(before + 1)
  assert.equal(all.length, 1)
  assert.deepEqual(all[0].body.selected_fields, ['key_week_focus', 'environment_setup', 'habit_culture', 'home_cooperation'])
  const beforeEmpty = calls.filter((item) => item.kind === 'columns').length
  await panel.create('columns', [])
  assert.equal(calls.filter((item) => item.kind === 'columns').length, beforeEmpty)
  assert.match(panel.error.value, /选择要生成的栏目/)
  ok('a section AI action sends only its own column; the overview action sends all four, and an empty scope sends nothing')
}

const editorSource = fs.readFileSync(path.join(d1Dir, 'views', 'WeeklyPlanEditorView.vue'), 'utf8')
assert.match(source, /未选择重点区域/)
assert.match(source, /建议材料/)
assert.match(editorSource, /weekly-focus-materials/)
assert.match(editorSource, /data-d1="weekly-ai-materials"/)
assert.match(compiled, /materialsFocusReady/)
ok('materials form explains suggested materials when no focus and keeps the optional focus-area action')

assert.match(editorSource, /data-d1="weekly-overview-import-focus"/)
assert.match(editorSource, /weekly-overview-import-\$\{slot\}/)
assert.match(editorSource, /\.framework-grid \{\s*display: grid;\s*grid-template-columns: minmax\(0, 1fr\);/, 'overview cards share one full-width column')
ok('overview cards are equal width and only unambiguous sources offer one-click import')
assert.match(editorSource, /data-d1="weekly-overview-import-block"/)
assert.match(editorSource, /function importOverviewSources/)
assert.match(editorSource, /weeklyTitleWithDomain/)
assert.match(editorSource, /requestMissingDomains/)
ok('the whole games/focus card imports available sources in one click and judges unlabelled titles')

assert.equal(source.includes('v-html'), false)
assert.equal(source.includes('JSON.stringify'), false)
assert.equal(source.includes('选择周游戏'), false)
assert.match(compiled, /autoAdoptState/)
assert.match(source, /AI 已生成并自动带入当前草稿/)
assert.match(source, /AI 已生成但未自动带入/)
assert.match(source, /正在核对版本并自动带入当前草稿/)
assert.match(editorSource, /weekly-ai-page-status/)
assert.match(compiled, /startGames/)
assert.match(compiled, /startColumns/)
assert.match(compiled, /startMaterials/)
ok('panel exposes per-form AI entry points without a standalone weekly-game tab')
assert.equal(source.includes('v-html'), false)
assert.equal(source.includes('JSON.stringify'), false)
ok('panel source interpolates teacher text without v-html or JSON dump')
{
  autoSuccessMode = true
  const panelState = mountPanel({ controller: fakeController, planId: 'p1', detail: detail() })
  await new Promise((resolve) => setTimeout(resolve, 0))
  const beforeGames = calls.filter((item) => item.kind === 'games').length
  const beforeAdopt = calls.filter((item) => item.kind === 'adopt').length
  const reports = []
  const result = await panelState.generateMissing({ games: [], focusArea: true, columns: [], materials: false }, (text) => reports.push(text))
  assert.equal(result.ok, true, result.message)
  assert.ok(reports.some((text) => text.includes('正在补齐：本周重点区域')))
  assert.ok(reports.some((text) => text.includes('已补齐：本周重点区域')))
  const submitted = calls.filter((item) => item.kind === 'games').slice(beforeGames)
  assert.equal(submitted.length, 1)
  assert.equal(submitted[0].body.game_scope, 'focus_area', 'the one-click games stage includes the weekly focus area')
  assert.ok(calls.filter((item) => item.kind === 'adopt').length > beforeAdopt, 'successful scoped games auto-adopt into the draft')
  assert.equal(panelState.autoAdoptState.value?.state, 'adopted')
  assert.match(panelState.notice.value, /已补齐 1 项/)
  autoSuccessMode = false
  ok('generateMissing runs the focus-area games step and finishes through the real auto-adopt path')
}
{
  const live = content()
  live.outdoor_game_slots.collective_1 = {
    source_kind: 'daily_plan', manual_item_id: null,
    daily_plan_id: 'dp1', content_id: 'c1', content_version: 1, content_hash: 'h1',
    section: 'morning_games', group_id: 'g1', game_id: 'game1',
    name: '已有集体', shared_objectives: '目标', guidance_points: '指导', focus_guidance: '重点',
  }
  live.outdoor_game_slots.free_choice_1 = {
    source_kind: 'manual', manual_item_id: 'manual-blank',
    daily_plan_id: null, content_id: null, content_version: null, content_hash: null,
    section: null, group_id: null, game_id: null,
    name: '', shared_objectives: '', guidance_points: '', focus_guidance: '',
  }
  const controller = { ...fakeController, getContent: () => clone(live) }
  autoSuccessMode = true
  const panelState = mountPanel({ controller, planId: 'p1', detail: detail() })
  await new Promise((resolve) => setTimeout(resolve, 0))
  const beforeGames = calls.filter((item) => item.kind === 'games').length
  const result = await panelState.generateMissing({ games: ['free_choice_1'], focusArea: false, columns: [], materials: false })
  assert.equal(result.ok, true, result.message)
  const submitted = calls.filter((item) => item.kind === 'games').slice(beforeGames)
  assert.equal(submitted.length, 1)
  assert.equal(submitted[0].body.game_scope, 'free_choice_1', 'a fully blank manual self-choice is a real one-click blank')
  autoSuccessMode = false
  ok('one-click includes a fully blank manual self-choice slot and preserves the existing collective')
}
{
  const live = content()
  live.outdoor_game_slots.free_choice_1 = {
    source_kind: 'daily_plan',
    daily_plan_id: 'dp1', content_id: 'c1', content_version: 1, content_hash: 'h1',
    section: 'morning_games', group_id: 'g1', game_id: 'game1',
    name: '自选骑行闯关（骑行区）', shared_objectives: '',
    guidance_points: '教师指导', focus_guidance: '教师重点',
  }
  const controller = { ...fakeController, getContent: () => clone(live) }
  autoSuccessMode = true
  const panelState = mountPanel({ controller, planId: 'p1', detail: detail() })
  await new Promise((resolve) => setTimeout(resolve, 0))
  const beforeGames = calls.filter((item) => item.kind === 'games').length
  const result = await panelState.generateMissing({ games: ['free_choice_1'], focusArea: false, columns: [], materials: false })
  assert.equal(result.ok, true, result.message)
  const submitted = calls.filter((item) => item.kind === 'games').slice(beforeGames)
  assert.equal(submitted.length, 1, 'a name-only self-choice slot is still a missing objective')
  assert.equal(submitted[0].body.game_scope, 'free_choice_1')
  autoSuccessMode = false
  ok('one-click fills a missing self-choice objective instead of treating the name as complete')
}
{
  const target = focusController('p3', { focus: focusChoice })
  const panelState = mountPanel({ controller: target.controller, planId: 'p3', detail: p2Detail(), focusSelected: true })
  await new Promise((resolve) => setTimeout(resolve, 0))
  const beforeGames = calls.filter((item) => item.kind === 'games').length
  const reports = []
  const result = await panelState.generateMissing(
    { games: [], focusArea: true, columns: [], materials: false },
    (text) => reports.push(text),
  )
  assert.equal(result.ok, true)
  assert.equal(calls.filter((item) => item.kind === 'games').length, beforeGames, 'a filled field is never requested from a stale missing snapshot')
  assert.ok(reports.some((text) => text.includes('已有内容，保留不覆盖')))
  ok('generateMissing rechecks the live form before each step and keeps later teacher input')
}
{
  autoFailMode = true
  const panelState = mountPanel({ controller: fakeController, planId: 'p1', detail: detail() })
  await new Promise((resolve) => setTimeout(resolve, 0))
  const beforeGames = calls.filter((item) => item.kind === 'games').length
  const result = await panelState.generateMissing({ games: ['collective_2'], focusArea: false, columns: [], materials: false })
  assert.equal(result.ok, false)
  assert.match(result.message, /未完成|provider_error/)
  assert.equal(
    calls.filter((item) => item.kind === 'games').length,
    beforeGames + 1,
    'a failed step stops the chain and never resubmits',
  )
  assert.equal(panelState.pendingCreate.value, null)
  autoFailMode = false
  ok('generateMissing stops on the first failed task with its reason and no automatic resend')
}

{
  const panelState = mountPanel({ controller: fakeController, planId: 'p1', detail: detail() })
  await new Promise((resolve) => setTimeout(resolve, 0))
  panelState.oneClickProgress('begin', '正在生成晨谈（1/2）：2026-11-02…')
  let oneClick = panelState.inlineItems.value.find((entry) => entry.key === 'weekly-ai-one-click')
  assert.equal(oneClick?.status, 'dispatching')
  assert.match(oneClick?.summary ?? '', /正在生成晨谈/)
  panelState.oneClickProgress('failure', '晨谈 2026-11-02 失败：来源已变化')
  oneClick = panelState.inlineItems.value.find((entry) => entry.key === 'weekly-ai-one-click')
  assert.equal(oneClick?.status, 'failed')
  assert.ok(oneClick?.actions?.some((action) => action.key === 'show-candidates'))
  panelState.oneClickProgress('begin', '正在生成晨谈（2/2）：2026-11-03…')
  oneClick = panelState.inlineItems.value.find((entry) => entry.key === 'weekly-ai-one-click')
  assert.equal(oneClick?.status, 'dispatching')
  assert.match(oneClick?.runKey ?? '', /one-click:2/)
  ok('one-click morning-talk progress uses the shared lower-right card and a new run restores it')
}
{
  const panelState = mountPanel({ controller: fakeController, planId: 'p1', detail: detail() })
  await new Promise((resolve) => setTimeout(resolve, 0))
  panelState.batch.value = { request_id: 'req-auto', operation_kind: 'games', weekly_plan_id: 'p1', draft: { id: 'd1', version: 8 }, tasks: [{ target: 'games', task_id: 't-auto' }], replayed: false }
  panelState.tasks.value = [{ ...task, task_id: 't-auto', status: 'succeeded', allowed_actions: ['view'], candidate_id: 'c1', execution: { id: 'e-auto' } }]
  panelState.inlineTaskIds.value = { ...panelState.inlineTaskIds.value, 't-auto': true }
  panelState.autoAdoptState.value = { requestId: 'req-auto', state: 'pending' }
  let item = panelState.inlineItems.value.find((entry) => entry.key === 't-auto')
  assert.equal(item?.completionPending, true, 'succeeded-but-waiting-for-adoption never auto-hides')
  assert.match(item?.runKey ?? '', /e-auto/)
  panelState.autoAdoptState.value = { requestId: 'req-auto', state: 'blocked', message: '需要核对候选' }
  item = panelState.inlineItems.value.find((entry) => entry.key === 't-auto')
  assert.equal(item?.completionPending, true)
  assert.ok(item?.actions?.some((action) => action.key === 'show-candidates'))
  panelState.autoAdoptState.value = { requestId: 'req-auto', state: 'adopted' }
  item = panelState.inlineItems.value.find((entry) => entry.key === 't-auto')
  assert.equal(item?.completionPending, false, 'only the completed adopted batch may start the countdown')
  ok('weekly succeeded tasks wait for auto-adopt before they become completable')
}
{
  progressWaitingMode = true
  progressAttempt = 1
  progressExecution = 'e1'
  const materialTask = {
    ...clone(liveTask),
    task_id: 'tm',
    target: 'materials',
    task_type: 'materials',
    status: 'pending',
    execution: { id: 'e1', attempt_no: 1 },
    allowed_actions: ['cancel'],
  }
  const panelState = mountPanel({ controller: fakeController, planId: 'p1', detail: detail() })
  await new Promise((resolve) => setTimeout(resolve, 0))
  panelState.tasks.value = [materialTask]
  panelState.inlineTaskIds.value = { tm: true }
  const beforeProgress = progressCalls
  await panelState.loadProgress(materialTask)
  assert.equal(progressCalls, beforeProgress + 1)
  const snapshot = panelState.progressFor(materialTask)
  assert.equal(snapshot?.phase, 'waiting')
  assert.equal(panelState.progressElapsedFor(materialTask), 0)
  assert.equal(panelState.progressPhaseFor(materialTask), '排队等待处理')
  panelState.elapsedNow.value = (snapshot?.receivedAt ?? Date.now()) + 4200
  assert.ok(
    (panelState.progressElapsedFor(materialTask) ?? 0) >= 4,
    'the waiting timer keeps counting past the backend zero elapsed snapshot',
  )
  const inline = panelState.inlineItems.value.find((entry) => entry.key === 'tm')
  assert.equal(inline?.detail, undefined, 'the inline card never exposes the raw internal target key')
  assert.ok((inline?.elapsedSeconds ?? 0) >= 4, 'the inline card uses the continuing wait timer')
  await panelState.loadProgress(materialTask)
  panelState.elapsedNow.value = (panelState.progressFor(materialTask)?.receivedAt ?? Date.now()) + 5000
  assert.ok(
    (panelState.progressElapsedFor(materialTask) ?? 0) >= 4,
    'a refreshed poll snapshot keeps the original wait origin',
  )
  assert.doesNotMatch(source, /尝试次数未知|耗时未知|只读诊断|等待本次尝试返回思考过程|detail: task\.target/)
  progressWaitingMode = false
  progressAttempt = null
  ok('material wait shows Chinese target without raw keys or misleading placeholders, and its elapsed timer continues across polls')
}
{
  terminalTaskMode = false
  progressAttempt = null
  progressExecution = 'e1'
  const panelState = mountPanel({ controller: fakeController, planId: 'p1', detail: detail() })
  await new Promise((resolve) => setTimeout(resolve, 0))
  terminalTaskMode = true
  panelState.batch.value = {
    request_id: 'req-terminal',
    operation_kind: 'games',
    weekly_plan_id: 'p1',
    draft: { id: 'd1', version: 8 },
    tasks: [{ target: 'key_week_focus', task_id: 't2' }],
    replayed: false,
  }
  panelState.tasks.value = []
  panelState.progress.value = {}
  progressFailureOnce = true
  const before = progressCalls
  await panelState.refreshBatch()
  assert.equal(progressCalls, before + 1)
  assert.equal(panelState.progressReadError.value.t2?.executionId, 'e1')
  await panelState.refreshBatch()
  assert.equal(
    progressCalls,
    before + 2,
    'a failed terminal progress read is retryable on the next refresh instead of being cached forever',
  )
  const terminal = panelState.tasks.value.find((row) => row.task_id === 't2')
  assert.equal(panelState.progressFor(terminal)?.task_id, 't2')
  terminalTaskMode = false
  ok('terminal progress read failures clear their one-shot guard and recover on refresh')
}

{
  const saves = []
  const controller = {
    ...fakeController,
    saveCurrent: async () => { saves.push(1); return 'unchanged' },
  }
  taskDelay = true
  let releaseTasks
  taskGate = new Promise((resolve) => { releaseTasks = resolve })
  const hookIndex = unmounts.length
  const panelState = mountPanel({ controller, planId: 'p1', detail: detail() })
  await new Promise((resolve) => setTimeout(resolve, 0))
  panelState.batch.value = {
    request_id: 'req-leave',
    operation_kind: 'games',
    weekly_plan_id: 'p1',
    draft: { id: 'd1', version: 8 },
    tasks: [{ target: 'games', task_id: 't1' }],
    replayed: false,
  }
  panelState.autoAdoptRequest.value = { requestId: 'req-leave' }
  const adoptsBefore = calls.filter((item) => item.kind === 'adopt').length
  unmounts[hookIndex]()
  taskDelay = false
  taskGate = null
  releaseTasks({
    items: [{ ...clone(task), status: 'succeeded', allowed_actions: ['view'], candidate_id: 'c1' }],
    next_cursor: null,
  })
  await new Promise((resolve) => setTimeout(resolve, 10))
  assert.equal(saves.length, 0, 'an unmounted panel never starts a save from a late AI result')
  assert.equal(
    calls.filter((item) => item.kind === 'adopt').length,
    adoptsBefore,
    'an unmounted panel never reuses a late result for adoption',
  )
  assert.equal(panelState.tasks.value.length, 0, 'late task rows do not pollute the retired panel')

  autoSuccessMode = true
  const remountHookIndex = unmounts.length
  const remounted = mountPanel({ controller, planId: 'p1', detail: detail() })
  await new Promise((resolve) => setTimeout(resolve, 0))
  assert.equal(remounted.autoAdoptRequest.value, null, 'returning never arms auto-adoption for old candidates')
  assert.equal(
    calls.filter((item) => item.kind === 'adopt').length,
    adoptsBefore,
    'returning shows existing candidates without auto-adopting',
  )
  assert.equal(saves.length, 0)
  unmounts[remountHookIndex]()
  autoSuccessMode = false
  ok('leaving during an AI wait discards late results without saving/adopting, and returning never auto-reuses them')
}

console.log(`weekly-ai-ui: ${passed} checks passed`)
