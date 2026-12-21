/** L4 listening AI panel compile + behavior regressions. */
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import vm from 'node:vm'
import { fileURLToPath } from 'node:url'
import { compileScript, compileTemplate, parse } from '@vue/compiler-sfc'
import ts from 'typescript'
import * as vue from 'vue'
import { mountSetup } from './test-support/vue-lifecycle.mjs'

const d1Dir = path.dirname(fileURLToPath(import.meta.url))

function loadAiProgress() {
  const progressFile = path.join(d1Dir, 'ai-progress.ts')
  const compiled = ts.transpileModule(fs.readFileSync(progressFile, 'utf8'), {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
    },
    fileName: progressFile,
  }).outputText
  const module = { exports: {} }
  vm.runInNewContext(compiled, {
    module,
    exports: module.exports,
    require: (spec) => {
      throw new Error(`unexpected import ${spec}`)
    },
    Date,
    JSON,
    Math,
    Object,
    Set,
    String,
    Number,
  })
  return module.exports
}
const aiProgress = loadAiProgress()

function loadRealListeningAi() {
  const aiFile = path.join(d1Dir, 'listening-ai.ts')
  const compiled = ts.transpileModule(fs.readFileSync(aiFile, 'utf8'), {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
      esModuleInterop: true,
    },
    fileName: aiFile,
  }).outputText
  const module = { exports: {} }
  vm.runInNewContext(compiled, {
    module,
    exports: module.exports,
    require: (spec) => {
      if (spec === './client') {
        return {
          ApiError,
          apiGet: async () => {
            throw new Error('unexpected real apiGet')
          },
          apiPost: async () => {
            throw new Error('unexpected real apiPost')
          },
          pathSegment: (value) => encodeURIComponent(String(value)),
        }
      }
      if (spec === './listening') {
        return { newRequestId: () => 'request-real', ListeningDomain: undefined }
      }
      throw new Error(`unexpected import ${spec}`)
    },
    console,
    Date,
    JSON,
    Math,
    Number,
    Object,
    Array,
    String,
    Boolean,
    Promise,
    Map,
    Set,
    URLSearchParams,
    crypto: { randomUUID: () => 'request-real' },
    setTimeout,
    clearTimeout,
  })
  return module.exports
}

const file = path.join(d1Dir, 'components/ListeningAiPanel.vue')
const source = fs.readFileSync(file, 'utf8')
assert.match(
  source,
  /整理本领域倾听记录（\{\{ photoGroups\.length \}\} 张有效照片）/,
)
assert.doesNotMatch(source, /data-d1="listening-ai-group"/)
assert.match(source, /生成本领域评价建议/)
assert.match(source, /AI 协助填写/)
assert.match(source, /data-d1="listening-ai-field"/)
assert.doesNotMatch(source, /旧版单张建议/)
assert.match(source, /使用当前表单（含未保存修改）/)
assert.match(source, /候选不会自动写入 Word/)
assert.match(source, /只说明本次输入没有正文/)
assert.match(source, /AI 可依据图文补写少量幼儿原话/)
assert.match(source, /生成结果直接进入当前草稿/)
assert.match(source, /请核对来源标记/)
assert.match(source, /不能当作现场实际听到的记录/)
assert.match(source, /已有原文（非 AI 新增）/)
assert.match(source, /当前无已存原文/)
assert.match(source, /data-d1="listening-ai-note-ai-notice"/)
assert.match(source, /data-d1="listening-ai-note-hint"/)
assert.doesNotMatch(source, /不会把画面推断写成幼儿原话/)
assert.match(source, /data-d1="listening-ai-adopt"/)
assert.doesNotMatch(source, /v-html/)
assert.doesNotMatch(source, /查看候选/, 'normal progress and task surfaces never ask to open the candidate')
const { descriptor } = parse(source, { filename: file })
assert.ok(descriptor.scriptSetup)
const script = compileScript(descriptor, { id: 'listening-ai-panel' })
const template = compileTemplate({
  source: descriptor.template.content,
  filename: file,
  id: 'listening-ai-panel',
  compilerOptions: { mode: 'function' },
})
assert.deepEqual(template.errors, [])

class ApiError extends Error {
  constructor(status, message) {
    super(message)
    this.status = status
  }
}
let uuid = 0
const calls = { create: [], adopt: [], preview: [], list: [] }
let ensureSavedResult = null
let adoptResponse = null
let adoptError = null
let previewAfterAdopt = null
let adoptGate = null
let listGate = null
const adoptedTargets = new Set()
const task = {
  task_id: 'task-1',
  task_type: 'listening_domain_evaluate',
  status: 'succeeded',
  source_kind: 'one_to_one_listening',
  listening_record_id: 'record-1',
  listening_domain: 'health',
  listening_group_id: null,
  execution: { id: 'exec-1', attempt_no: 1 },
}
const candidateEnvelope = {
  task,
  candidate_id: 'candidate-1',
  candidate: {},
  candidate_hash: 'a'.repeat(64),
  input_id: 'input-1',
}
function previewValue(supportState = 'eligible') {
  return {
    preview_token: 'token-1',
    expires_at: '2026-11-07T00:10:00',
    record_id: 'record-1',
    domain: 'health',
    group_id: null,
    task_type: 'listening_domain_evaluate',
    candidate_id: 'candidate-1',
    candidate_hash: 'a'.repeat(64),
    targets: ['overall_evaluation', 'support_strategy', 'health_1'],
    target_states: {
      overall_evaluation: 'eligible',
      support_strategy: supportState,
      health_1: 'eligible',
    },
    proposed: {
      overall_evaluation: '综合评价建议',
      support_strategy: '支持策略建议',
      items: [
        {
          item_id: 'health_1',
          requirement: '要求一',
          stars: 2,
          basis: '依据',
          current: null,
        },
      ],
    },
    revision: 5,
  }
}
function cumulativePreview() {
  const value = previewValue(
    adoptedTargets.has('support_strategy') ? 'adopted' : 'eligible',
  )
  value.target_states.overall_evaluation = adoptedTargets.has(
    'overall_evaluation',
  )
    ? 'adopted'
    : 'eligible'
  value.target_states.health_1 = adoptedTargets.has('health_1')
    ? 'adopted'
    : 'eligible'
  if (adoptedTargets.size > 0) value.revision = 6
  return value
}
const ai = {
  ...loadRealListeningAi(),
  createListeningAITask: async (payload) => {
    calls.create.push(payload)
    return { ...payload, task_id: 'task-1', operation_kind: 'create', replayed: false }
  },
  getListeningAIOperation: async () => ({ operation_kind: 'create', result: { task_id: 'task-1' } }),
  listListeningAITasks: async (recordId, domain) => {
    calls.list.push([recordId, domain])
    if (listGate) {
      const gate = listGate
      listGate = null
      return gate.promise
    }
    return { items: [], next_cursor: null }
  },
  getListeningAITask: async () => task,
  getListeningAICandidate: async () => candidateEnvelope,
  getListeningAIProgress: async (_recordId, taskId) => ({
    available: true,
    task_id: taskId,
    execution_id: 'exec-1',
    attempt_id: 'attempt-1',
    attempt_no: 1,
    seq: 3,
    phase: 'thinking',
    elapsed_ms: 1200,
    last_data_age_ms: 150,
    reasoning: '思考增量：先核对已保存材料',
    content_chars: 12,
    truncated: false,
  }),
  previewListeningAICandidate: async (recordId, candidateId) => {
    calls.preview.push([recordId, candidateId])
    return previewAfterAdopt || previewValue()
  },
  adoptListeningAICandidate: (payload) => {
    calls.adopt.push(payload)
    if (adoptError) return Promise.reject(adoptError)
    const finish = () => {
      for (const selection of payload.selections) {
        adoptedTargets.add(String(selection.target))
      }
      previewAfterAdopt = cumulativePreview()
      return adoptResponse && typeof adoptResponse === 'object'
        ? { ...adoptResponse, request_id: payload.requestId }
        : adoptResponse
    }
    if (adoptGate) {
      const gate = adoptGate
      adoptGate = null
      return gate.promise.then(finish)
    }
    return Promise.resolve(finish())
  },
  taskIsLive: (value) =>
    ['pending', 'claimed', 'dispatching', 'retry_wait'].includes(value.status),
}
const js = ts.transpileModule(script.content, {
  compilerOptions: {
    module: ts.ModuleKind.CommonJS,
    target: ts.ScriptTarget.ES2022,
    esModuleInterop: true,
  },
}).outputText
const module = { exports: {} }
vm.runInNewContext(js, {
  module,
  exports: module.exports,
  require: (spec) => {
    if (spec === 'vue') return vue
    if (spec === '../client') {
      return { ApiError, getSessionEpoch: () => 1 }
    }
    if (spec === '../listening-ai') return ai
    if (spec === '../ai-progress') return aiProgress
    if (spec === '../ai-inline-progress.vue') {
      return { __esModule: true, default: { props: ['items'], emits: ['action', 'close'], setup: () => () => null } }
    }
    if (spec === '../listening') {
      const domains = ['health', 'language', 'social', 'science', 'art']
      return {
        newRequestId: () => `request-${++uuid}`,
        LISTENING_DOMAINS: domains,
        DOMAIN_LABELS: {
          health: '健康',
          language: '语言',
          social: '社会',
          science: '科学',
          art: '艺术',
        },
        buildListeningCurrentForm: (form) => ({
          schema_version: 1,
          observation_date: form.observation_date ?? null,
          adult_count: form.adult_count ?? null,
          child_age: form.child_age ?? null,
          goal: form.goal ?? null,
          observation_area: form.observation_area ?? null,
          overall_evaluation: form.overall_evaluation ?? null,
          support_strategy: form.support_strategy ?? null,
          groups: form.groups.map((group, index) => ({
            group_id: group.group_id,
            position: index,
            work_date: group.work_date ?? null,
            listening_text: group.listening_text ?? null,
            asset_id: group.asset_id ?? null,
          })),
          evaluation: form.evaluation.map((item) => ({
            item_id: item.item_id,
            stars: item.stars ?? null,
          })),
        }),
      }
    }
    if (spec === './DirectionalRevisionDialog.vue') return { default: {} }
    if (spec === './DirectionalRevisionTrigger.vue') return { default: {} }
    if (spec === '../directional-revision') {
      return {
        captureDirectionalSelection: () => null,
        directionalSelectionKey: (field, group = '', candidate = '') =>
          `${candidate}:${field}:${group}`,
        validateDirectionalSelection: () => '',
        wholeDirectionalSelection: (text) => ({
          start: 0,
          end: text.length,
          text,
        }),
      }
    }
    throw new Error(`unexpected import ${spec}`)
  },
  console,
  Date,
  JSON,
  Math,
  Number,
  Object,
  Array,
  String,
  Boolean,
  Promise,
  Map,
  Set,
  setTimeout,
  clearTimeout,
})
const component = module.exports.default
const emitted = []
const props = vue.reactive({
  recordId: 'record-1',
  domain: 'health',
  groups: [{ group_id: 'group-1', position: 0 }],
  revision: 5,
  disabled: false,
  profileEpoch: 1,

  ensureSaved: async () => ensureSavedResult,
})
const { state, unmount: unmountInitial } = mountSetup(component, props, {
  expose: () => undefined,
  emit: (...args) => emitted.push(args),
})
const tick = () => new Promise((resolve) => setTimeout(resolve, 0))
const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms))
function unmountPanel({ unmount, emitted: panelEmitted }) {
  const emittedBeforeUnmount = panelEmitted.length
  unmount()
  assert.deepEqual(
    panelEmitted.slice(emittedBeforeUnmount),
    [
      ['busy', false],
      ['draft', false],
    ],
    'unmount clears phase flags and releases busy/draft state',
  )
}
await tick()
await tick()

// Save failure/zero commit.
ensureSavedResult = null
await state.startTask('listening_domain_evaluate')
assert.equal(calls.create.length, 0)

// Successful save then one explicit task, followed by candidate view.
ensureSavedResult = 5
await state.startTask('listening_domain_evaluate')
assert.equal(calls.create.length, 1)
assert.equal(calls.create[0].expectedRevision, 5)
assert.equal(calls.create[0].domain, 'health')
// This part exercises the reopened/historical candidate path: without the
// locally accepted task origin, a candidate must still be reviewed manually.
state.autoAdoptOrigin.value = null
await tick()
state.activeTaskId.value = 'task-1'
await state.pollTask()
await tick()
assert.ok(state.candidate.value)
assert.equal(state.draft.value, false, 'viewing a candidate is not an edit')
await state.loadProgress(task)
assert.equal(state.progressForTask(task)?.task_id, 'task-1')
assert.equal(state.progressForTask(task)?.phase, 'thinking')
const progressItem = state.inlineItems.value.find((item) => item.key === 'task-1')
assert.ok(progressItem, 'the live task stays on the inline card')
assert.equal(
  progressItem.reasoning,
  '思考增量：先核对已保存材料',
  'the provider-returned reasoning is shown as display text',
)
assert.equal(progressItem.reasoningTruncated, false)
assert.equal(progressItem.reasoningUnavailable, false)
assert.equal(
  state.inlineActionsFor({ ...task, candidate_id: 'candidate-1' }).some(
    (action) => action.key === 'reveal',
  ),
  false,
  'a succeeded task no longer offers a candidate button',
)
assert.equal(
  state.progressForTask({ ...task, execution: { id: 'other-exec', attempt_no: 1 } }),
  null,
  'a progress snapshot from another execution is ignored',
)
state.tasks.value = [{ ...task, execution: { id: 'other-exec', attempt_no: 1 } }]
const staleItem = state.inlineItems.value.find((item) => item.key === 'task-1')
assert.equal(staleItem.reasoning, undefined, 'stale execution reasoning is not shown')
assert.equal(staleItem.reasoningUnavailable, true, 'stale reasoning is explicitly unavailable')
state.tasks.value = [task]
state.progressById.value = {
  'task-1': {
    available: true,
    task_id: 'task-1',
    execution_id: 'exec-1',
    attempt_id: 'attempt-1',
    attempt_no: 1,
    seq: 4,
    phase: 'thinking',
    elapsed_ms: 1300,
    last_data_age_ms: 200,
    reasoning: '',
    content_chars: 0,
    truncated: true,
    receivedAt: Date.now(),
  },
}
const emptyItem = state.inlineItems.value.find((item) => item.key === 'task-1')
assert.equal(emptyItem.reasoning, undefined, 'empty provider reasoning adds no placeholder text')
assert.equal(emptyItem.reasoningTruncated, false, 'an empty snapshot is not marked truncated')
assert.equal(emptyItem.reasoningUnavailable, true, 'empty reasoning stays explicit')
state.tasks.value = [{ ...task, status: 'failed' }]
const failedItem = state.inlineItems.value.find((item) => item.key === 'task-1')
assert.equal(failedItem.reasoning, undefined, 'failed state with empty snapshot keeps no stale text')
state.progressById.value = {
  ...state.progressById.value,
  'task-1': {
    ...state.progressById.value['task-1'],
    phase: 'failed',
    reasoning: '失败前的有效思考',
    truncated: true,
  },
}
const keptItem = state.inlineItems.value.find((item) => item.key === 'task-1')
assert.equal(keptItem.reasoning, '失败前的有效思考', 'a terminal failure keeps the last valid matching text')
assert.equal(keptItem.reasoningTruncated, true)
state.tasks.value = [task]
delete state.progressById.value['task-1']

// Adopt support only, keep the same candidate and refresh target states.
state.supportText.value = '支持策略建议'
state.toggleTarget('support_strategy', true)
adoptResponse = {
  request_id: 'adopt-1',
  operation_kind: 'listening_ai_adopt',
  listening_record_id: 'record-1',
  domain: 'health',
  group_id: null,
  revision_after: 6,
  adopted: [{ target: 'support_strategy', value: '支持策略建议' }],
  replayed: false,
}
await state.adopt()
await tick()
assert.ok(state.candidate.value, 'same candidate stays open')
assert.deepEqual(JSON.parse(JSON.stringify(state.selectedTargets.value)), [])
assert.equal(state.preview.value.target_states.support_strategy, 'adopted')
assert.ok(emitted.some(([event]) => event === 'adopted'))
assert.equal(state.candidateBaseline.value.support_strategy, '支持策略建议')
assert.equal(state.edited.value, false, 'adopted value is a new baseline')
assert.equal(state.draft.value, false, 'adopted value is not an unsaved draft')

// Adopt a changed star; the adopted 1 must likewise become the baseline even
// though the raw proposal remains 2.
state.setItemStars('health_1', '1')
state.toggleTarget('health_1', true)
adoptResponse = {
  request_id: 'adopt-2',
  operation_kind: 'listening_ai_adopt',
  listening_record_id: 'record-1',
  domain: 'health',
  group_id: null,
  revision_after: 7,
  adopted: [{ target: 'health_1', stars: 1 }],
  replayed: false,
}
await state.adopt()
await tick()
assert.equal(state.itemValues.value.health_1, 1)
assert.equal(state.candidateBaseline.value.health_1, 1)
assert.equal(state.preview.value.target_states.health_1, 'adopted')
assert.equal(state.edited.value, false, 'adopted star is a new baseline')
assert.equal(state.draft.value, false)

// Unknown adopt keeps frozen key/token/selection and exposes enabled query/retry.
state.toggleTarget('overall_evaluation', true)
assert.equal(state.draft.value, true)
adoptError = new ApiError(0, 'network unknown')
await state.adopt()
assert.ok(state.adoptRequestId.value)
assert.equal(state.draft.value, true, 'unknown adopt still blocks leave')
const first = calls.adopt.at(-1)
await state.adopt()
const second = calls.adopt.at(-1)
assert.deepEqual(JSON.parse(JSON.stringify(second.selections)), JSON.parse(JSON.stringify(first.selections)))
assert.equal(second.requestId, first.requestId)
assert.equal(second.previewToken, first.previewToken)

// Deferred reset: a domain switch while the old adopt is awaiting its tail
// must release the old phase flags, let the new domain own taskLoading, and
// never let the old finally clear the new busy state.
adoptError = null
adoptedTargets.clear()
previewAfterAdopt = null
const emitted2 = []
const props2 = vue.reactive({
  recordId: 'record-1',
  domain: 'health',
  groups: [{ group_id: 'group-1', position: 0 }],
  revision: 5,
  disabled: false,
  profileEpoch: 1,

  ensureSaved: async () => ensureSavedResult,
})
const { state: state2, unmount: unmount2 } = mountSetup(component, props2, {
  expose: () => undefined,
  emit: (...args) => emitted2.push(args),
})
await tick()
await tick()
ensureSavedResult = 5
await state2.startTask('listening_domain_evaluate')
state2.autoAdoptOrigin.value = null
await tick()
state2.activeTaskId.value = 'task-1'
await state2.pollTask()
await tick()
assert.ok(state2.candidate.value)
state2.toggleTarget('support_strategy', true)
adoptResponse = {
  request_id: 'adopt-3',
  operation_kind: 'listening_ai_adopt',
  listening_record_id: 'record-1',
  domain: 'health',
  group_id: null,
  revision_after: 6,
  adopted: [{ target: 'support_strategy', value: '支持策略建议' }],
  replayed: false,
}
let releaseAdopt
adoptGate = {
  promise: new Promise((resolve) => {
    releaseAdopt = resolve
  }),
}
const adoptPending = state2.adopt()
await tick()
assert.equal(state2.adopting.value, true)
assert.equal(state2.busy.value, true)

let releaseList
listGate = {
  promise: new Promise((resolve) => {
    releaseList = resolve
  }),
}
props2.domain = 'science'
await vue.nextTick()
await tick()
assert.equal(state2.adopting.value, false, 'reset releases the old phase')
assert.equal(state2.taskLoading.value, true, 'new domain owns taskLoading')
assert.equal(state2.busy.value, true)
assert.equal(state2.preview.value, null)

releaseAdopt()
await adoptPending
await tick()
assert.equal(state2.adopting.value, false)
assert.equal(state2.taskLoading.value, true, 'old finally must not clear new busy')
assert.equal(state2.busy.value, true)
assert.equal(state2.candidate.value, null, 'old candidate did not enter new domain')
assert.equal(state2.error.value, '')

releaseList({ items: [], next_cursor: null })
await tick()
await tick()
assert.equal(state2.taskLoading.value, false)
assert.equal(state2.busy.value, false)
assert.equal(calls.list.at(-1)[1], 'science')
unmountPanel({ unmount: unmount2, emitted: emitted2 })

// The rail exposes the three existing generation choices as direct actions.
{
  calls.create.length = 0
  ensureSavedResult = 5
  const emitted3 = []
  const props3 = vue.reactive({
    recordId: 'record-1',
    domain: 'health',
    groups: [
      {
        group_id: 'group-0',
        position: 0,
        asset_id: 'asset-0',
        listening_text: '已保存的倾听文字',
      },
    ],
    revision: 5,
    disabled: false,
    profileEpoch: 1,

    ensureSaved: async () => ensureSavedResult,
  })
  const { state: state3, unmount: unmount3 } = mountSetup(component, props3, {
    expose: () => undefined,
    emit: (...args) => emitted3.push(args),
  })
  await tick()
  await tick()
  state3.startField('goal')
  await tick()
  await tick()
  state3.startField('note')
  await tick()
  await tick()
  state3.startField('evaluation')
  await tick()
  await tick()
  assert.deepEqual(
    calls.create.map((payload) => payload.taskType),
    [
      'listening_goal_suggest',
      'listening_group_notes',
      'listening_domain_evaluate',
    ],
  )
  assert.equal(
    calls.create.find(
      (payload) => payload.taskType === 'listening_group_notes',
    ).groupId,
    null,
  )
  assert.match(source, /data-d1="listening-ai-run-note"/)
  assert.match(source, /data-d1="listening-ai-run-evaluation"/)
  unmountPanel({ unmount: unmount3, emitted: emitted3 })
}

async function mountNotePanel(groups) {
  const emitted = []
  const props = vue.reactive({
    recordId: 'record-1',
    domain: 'health',
    groups,
    revision: 5,
    disabled: false,
    profileEpoch: 1,

    ensureSaved: async () => ensureSavedResult,
  })
  const { state, unmount } = mountSetup(component, props, {
    expose: () => undefined,
    emit: (...args) => emitted.push(args),
  })
  await tick()
  await tick()
  return { state, props, emitted, unmount }
}

// No valid photos means the note action is unavailable and does not submit.
{
  calls.create.length = 0
  ensureSavedResult = 5
  const panel = await mountNotePanel([
    { group_id: 'group-0', position: 0, asset_id: null, listening_text: '' },
  ])
  const { state } = panel
  assert.equal(state.photoGroups.value.length, 0)
  assert.equal(state.canRunField('note'), false)
  state.startField('note')
  await tick()
  await tick()
  assert.equal(calls.create.length, 0)
  unmountPanel(panel)
}

// A photo in a non-first group is still sendable across the whole domain.
{
  calls.create.length = 0
  ensureSavedResult = 5
  const panel = await mountNotePanel([
    { group_id: 'group-0', position: 0, asset_id: null, listening_text: '' },
    { group_id: 'group-1', position: 1, asset_id: 'asset-1', listening_text: '' },
  ])
  const { state } = panel
  assert.equal(state.photoGroups.value.length, 1)
  assert.equal(state.canRunField('note'), true)
  state.startField('note')
  await tick()
  await tick()
  const payload = calls.create.at(-1)
  assert.equal(payload.taskType, 'listening_group_notes')
  assert.equal(payload.groupId, null)
  assert.equal(payload.expectedRevision, 5)
  unmountPanel(panel)
}

// Removing the last photo disables the note action and blocks submission.
{
  calls.create.length = 0
  ensureSavedResult = 5
  const panel = await mountNotePanel([
    { group_id: 'group-0', position: 0, asset_id: 'asset-0', listening_text: '' },
  ])
  const { state, props } = panel
  assert.equal(state.canRunField('note'), true)
  props.groups[0].asset_id = null
  await vue.nextTick()
  await tick()
  assert.equal(state.photoGroups.value.length, 0)
  assert.equal(state.canRunField('note'), false)
  const before = calls.create.length
  state.startField('note')
  await tick()
  await tick()
  assert.equal(calls.create.length, before)
  unmountPanel(panel)
}

// Two valid photos are sent as one whole-domain note task with no group id.
{
  calls.create.length = 0
  ensureSavedResult = 5
  const panel = await mountNotePanel([
    { group_id: 'group-0', position: 0, asset_id: 'asset-0', listening_text: '' },
    { group_id: 'group-1', position: 1, asset_id: 'asset-1', listening_text: '' },
  ])
  const { state } = panel
  assert.equal(state.photoGroups.value.length, 2)
  state.startField('note')
  await tick()
  await tick()
  const payload = calls.create.at(-1)
  assert.equal(payload.taskType, 'listening_group_notes')
  assert.equal(payload.groupId, null)
  assert.equal(payload.expectedRevision, 5)
  unmountPanel(panel)
}

async function mountCandidatePanel(groups) {
  const emitted = []
  const props = vue.reactive({
    recordId: 'record-1',
    domain: 'health',
    groups,
    revision: 5,
    disabled: false,
    profileEpoch: 1,

    ensureSaved: async () => 5,
  })
  const { state, unmount } = mountSetup(component, props, {
    expose: () => undefined,
    emit: (...args) => emitted.push(args),
  })
  await tick()
  await tick()
  return { state, props, emitted, unmount }
}

// A normal single task auto-adopts its own candidate once; a revision change
// during generation keeps the candidate available without overwriting.
{
  adoptedTargets.clear()
  previewAfterAdopt = null
  adoptError = null
  const emittedAuto = []
  const propsAuto = vue.reactive({
    recordId: 'record-1',
    domain: 'health',
    groups: [{ group_id: 'group-1', position: 0 }],
    revision: 5,
    disabled: false,
    profileEpoch: 1,
    ensureSaved: async () => 5,
  })
  const { state: stateAuto, unmount: unmountAuto } = mountSetup(component, propsAuto, {
    expose: () => undefined,
    emit: (...args) => emittedAuto.push(args),
  })
  await tick()
  await tick()
  adoptResponse = {
    request_id: 'auto-adopt',
    operation_kind: 'listening_ai_adopt',
    listening_record_id: 'record-1',
    domain: 'health',
    group_id: null,
    revision_after: 6,
    adopted: [
      { target: 'overall_evaluation', value: '综合评价建议' },
      { target: 'support_strategy', value: '支持策略建议' },
      { target: 'health_1', stars: 2 },
    ],
    replayed: false,
  }
  const adoptsBefore = calls.adopt.length
  await stateAuto.startTask('listening_domain_evaluate')
  await tick()
  stateAuto.activeTaskId.value = 'task-1'
  await stateAuto.pollTask()
  await tick()
  await tick()
  assert.equal(
    calls.adopt.length,
    adoptsBefore + 1,
    'one normal successful request auto-adopts its candidate',
  )
  assert.ok(
    emittedAuto.some(([event]) => event === 'adopted'),
    'the adopted event reaches the record exactly through the normal path',
  )
  assert.equal(stateAuto.preview.value.target_states.support_strategy, 'adopted')
  assert.equal(stateAuto.draft.value, false)

  adoptedTargets.clear()
  previewAfterAdopt = null
  stateAuto.autoAdoptHandled.clear()
  await stateAuto.startTask('listening_domain_evaluate')
  await tick()
  const adoptsAfterStart = calls.adopt.length
  propsAuto.revision = 6
  stateAuto.activeTaskId.value = 'task-1'
  await stateAuto.pollTask()
  await tick()
  assert.equal(
    calls.adopt.length,
    adoptsAfterStart,
    'a revision change during generation is never overwritten',
  )
  assert.match(stateAuto.error.value, /未自动写入/)
  assert.ok(stateAuto.candidate.value, 'the candidate stays for explicit review')
  unmountPanel({ unmount: unmountAuto, emitted: emittedAuto })
}

// Note-draft candidate: AI may draft quotes, existing text is separate, and
// cancel/edit never writes the record.
{
  const savedText = '已有真实原话'
  const noteTask = {
    ...task,
    task_type: 'listening_note_draft',
    listening_group_id: 'group-0',
  }
  ai.getListeningAICandidate = async () => ({
    task: noteTask,
    candidate_id: 'note-cand',
    candidate: {},
    candidate_hash: 'a'.repeat(64),
    input_id: 'input-note',
  })
  ai.previewListeningAICandidate = async () => ({
    preview_token: 'note-token',
    expires_at: '2026-11-07T00:10:00',
    record_id: 'record-1',
    domain: 'health',
    group_id: 'group-0',
    task_type: 'listening_note_draft',
    candidate_id: 'note-cand',
    candidate_hash: 'a'.repeat(64),
    targets: ['listening_text'],
    target_states: { listening_text: 'eligible' },
    proposed: {
      listening_text: 'AI 补写候选原话',
      uncertainties: ['需核实'],
      photo_only: true,
      current: savedText,
    },
    revision: 5,
  })
  const panel = await mountCandidatePanel([
    {
      group_id: 'group-0',
      position: 0,
      asset_id: 'asset-0',
      listening_text: savedText,
    },
  ])
  const { state, props } = panel
  state.activeTaskId.value = 'task-1'
  await state.pollTask()
  await tick()
  assert.equal(state.preview.value.task_type, 'listening_note_draft')
  assert.equal(state.noteText.value, 'AI 补写候选原话')
  assert.equal(state.preview.value.proposed.current, savedText)
  assert.equal(state.draft.value, false, 'viewing a note candidate is not an edit')
  assert.equal(props.groups[0].listening_text, savedText)
  const adopts = calls.adopt.length
  state.noteText.value = '教师核对后的补写'
  state.markDraft()
  assert.equal(state.draft.value, true)
  assert.equal(props.groups[0].listening_text, savedText)
  state.clearTransient()
  assert.equal(state.preview.value, null)
  assert.equal(state.draft.value, false)
  assert.equal(props.groups[0].listening_text, savedText)
  assert.equal(calls.adopt.length, adopts)
  unmountPanel(panel)
}

// A photo-only AI note is still adopted into the draft; its provenance
// warning remains visible beside the adopted result instead of forcing a
// candidate confirmation.
{
  const savedText = '已有真实原话'
  const noteTask = {
    ...task,
    task_type: 'listening_note_draft',
    listening_group_id: 'group-0',
  }
  ai.getListeningAICandidate = async () => ({
    task: noteTask,
    candidate_id: 'note-cand',
    candidate: {},
    candidate_hash: 'a'.repeat(64),
    input_id: 'input-note',
  })
  ai.previewListeningAICandidate = async () => ({
    preview_token: 'note-token',
    expires_at: '2026-11-07T00:10:00',
    record_id: 'record-1',
    domain: 'health',
    group_id: 'group-0',
    task_type: 'listening_note_draft',
    candidate_id: 'note-cand',
    candidate_hash: 'a'.repeat(64),
    targets: ['listening_text'],
    target_states: { listening_text: 'eligible' },
    proposed: {
      listening_text: 'AI 拟写候选原话',
      uncertainties: ['provenance:ai_draft'],
      photo_only: true,
      current: savedText,
    },
    revision: 5,
  })
  const panel = await mountCandidatePanel([
    {
      group_id: 'group-0',
      position: 0,
      asset_id: 'asset-0',
      listening_text: savedText,
    },
  ])
  const { state } = panel
  state.activeTaskId.value = 'task-1'
  await state.pollTask()
  await tick()
  const before = calls.adopt.length
  adoptResponse = {
    request_id: 'auto-note-adopt',
    operation_kind: 'listening_ai_adopt',
    listening_record_id: 'record-1',
    domain: 'health',
    group_id: 'group-0',
    revision_after: 6,
    adopted: [{ target: 'listening_text', value: 'AI 拟写候选原话' }],
    replayed: false,
  }
  state.autoAdoptHandled.clear()
  state.autoAdoptOrigin.value = {
    recordId: 'record-1',
    domain: 'health',
    taskId: 'task-1',
    taskType: 'listening_note_draft',
    revision: 5,
    formKey: JSON.stringify(state.currentFormSnapshot('health')),
    groupId: 'group-0',
    photoPositions: '',
  }
  await state.maybeAutoAdoptCandidate('task-1', state.candidate.value)
  await tick()
  assert.equal(calls.adopt.length, before + 1, 'the AI-draft note still auto-adopts')
  assert.match(state.adoptedMessage.value, /没有可辨字迹/)
  assert.equal(state.draft.value, false)
  unmountPanel(panel)
}

// Whole-domain group-note candidate: same notice path, existing original
// remains separate, edits stay in the candidate and cancel performs no write.
{
  const savedText = '已有小组原话'
  const groupTask = {
    ...task,
    task_type: 'listening_group_notes',
    listening_group_id: null,
  }
  ai.getListeningAICandidate = async () => ({
    task: groupTask,
    candidate_id: 'group-cand',
    candidate: {
      mode: 'group_notes',
      groups: [
        {
          position: 0,
          text: 'AI 补写小组原话',
          uncertainties: ['需核实'],
        },
      ],
    },
    candidate_hash: 'a'.repeat(64),
    input_id: 'input-group',
  })
  ai.previewListeningAICandidate = async () => ({
    preview_token: 'group-token',
    expires_at: '2026-11-07T00:10:00',
    record_id: 'record-1',
    domain: 'health',
    group_id: null,
    task_type: 'listening_group_notes',
    candidate_id: 'group-cand',
    candidate_hash: 'a'.repeat(64),
    targets: ['health_0'],
    target_states: { health_0: 'eligible' },
    proposed: {
      groups: [
        {
          target: 'health_0',
          position: 0,
          text: 'AI 补写小组原话',
          uncertainties: ['需核实'],
          current: savedText,
        },
      ],
    },
    revision: 5,
  })
  const panel = await mountCandidatePanel([
    {
      group_id: 'group-0',
      position: 0,
      asset_id: 'asset-0',
      listening_text: savedText,
    },
  ])
  const { state, props } = panel
  state.activeTaskId.value = 'task-1'
  await state.pollTask()
  await tick()
  assert.equal(state.preview.value.task_type, 'listening_group_notes')
  assert.equal(state.groupNotes.value[0].current, savedText)
  assert.equal(state.groupNoteValue('health_0'), 'AI 补写小组原话')
  assert.equal(state.draft.value, false, 'viewing a group candidate is not an edit')
  assert.equal(props.groups[0].listening_text, savedText)
  const adopts = calls.adopt.length
  state.setGroupNoteText('health_0', '教师核对后的补写')
  state.markDraft()
  assert.equal(state.draft.value, true)
  assert.equal(props.groups[0].listening_text, savedText)
  state.clearTransient()
  assert.equal(state.preview.value, null)
  assert.equal(state.draft.value, false)
  assert.equal(props.groups[0].listening_text, savedText)
  assert.equal(calls.adopt.length, adopts)
  unmountPanel(panel)
}

// Narrow right-rail footer: actual CSS stack and label-width calculation.
{
  const cssRule = (selector) => {
    const escaped = selector.replace(
      /[.*+?^${}()|[\]\\]/g,
      '\\$&',
    )
    const match = source.match(
      new RegExp(`${escaped}\\s*\\{([^}]*)\\}`, 's'),
    )
    assert.ok(match, `${selector} rule exists`)
    return match[1]
  }
  const footer = cssRule('.ai-footer')
  assert.match(footer, /flex-direction:\s*column/)
  assert.match(footer, /align-items:\s*stretch/)
  assert.match(footer, /gap:\s*8px/)
  const button = cssRule('.ai-footer :deep(.el-button)')
  assert.match(button, /width:\s*100%/)
  assert.match(button, /min-width:\s*0/)
  assert.match(button, /height:\s*auto/)
  assert.match(button, /margin:\s*0/)
  assert.match(button, /white-space:\s*normal/)
  assert.match(button, /overflow-wrap:\s*anywhere/)
  assert.match(button, /box-sizing:\s*border-box/)
  const minHeight = Number(
    (button.match(/min-height:\s*(\d+)px/) || [])[1],
  )
  assert.ok(minHeight >= 34)
  const adjacent = cssRule(
    '.ai-footer :deep(.el-button + .el-button)',
  )
  assert.match(adjacent, /margin-left:\s*0/)
  assert.doesNotMatch(footer, /(?:color|background)\s*:/)
  assert.doesNotMatch(button, /(?:color|background)\s*:/)

  const footerMarkup = source.match(
    /<div class="ai-footer">([\s\S]*?)<\/div>/,
  )[1]
  for (const label of [
    '取消候选',
    '重新预览',
    '采用所选项（一次保存；未选保持原样）',
  ]) {
    assert.ok(footerMarkup.includes(label))
  }
  assert.ok(
    footerMarkup.indexOf('取消候选') <
      footerMarkup.indexOf('重新预览'),
  )
  assert.ok(
    footerMarkup.indexOf('重新预览') <
      footerMarkup.indexOf('采用所选项'),
  )

  const labels = [
    '取消候选',
    '重新预览',
    '采用所选项（一次保存；未选保持原样）',
  ]
  const glyphWidth = 14
  const horizontalPadding = 24
  const gap = 8
  const rowMinWidth =
    labels.reduce(
      (sum, label) => sum + label.length * glyphWidth + horizontalPadding,
      0,
    ) +
    gap * (labels.length - 1)
  const availableWidths = [240 - 28, 280 - 28]
  assert.ok(rowMinWidth > availableWidths[1], 'old single row overflows')
  assert.ok(
    labels[2].length * glyphWidth > availableWidths[0],
    'long primary label needs wrapping at 240px rail',
  )
  for (const available of availableWidths) {
    assert.ok(available > 0)
    assert.match(button, /width:\s*100%/)
  }
}

// One explicit "generate all" click schedules every applicable current-form
// job, waits only for task completion (not adoption), and keeps each result.
{
  const previousCreate = ai.createListeningAITask
  const previousGetTask = ai.getListeningAITask
  const byId = new Map()
  let seq = 0
  calls.create.length = 0
  calls.adopt.length = 0
  ai.createListeningAITask = async (payload) => {
    calls.create.push(payload)
    seq += 1
    const taskId = `batch-task-${seq}`
    byId.set(taskId, {
      ...task,
      task_id: taskId,
      task_type: payload.taskType,
      listening_domain: payload.domain,
      status: 'succeeded',
    })
    return {
      ...payload,
      task_id: taskId,
      operation_kind: 'create',
      replayed: false,
    }
  }
  ai.getListeningAITask = async (_recordId, taskId) => byId.get(taskId) ?? task
  try {
    const form = {
      domain: 'health',
      domain_label: '健康',
      template_version: 'v1',
      template_sha256: 'sha-health',
      observation_date: '2026-09',
      adult_count: '2',
      child_age: '5',
      goal: '未保存的当前目标',
      observation_area: null,
      overall_evaluation: '未保存的当前评价',
      support_strategy: '未保存的当前支持',
      groups: [
        {
          group_id: 'group-0',
          position: 0,
          work_date: '2026-09-10',
          listening_text: '未保存的当前倾听',
          asset_id: 'asset-0',
        },
      ],
      evaluation: [{ item_id: 'health_1', stars: 2 }],
    }
    const props = vue.reactive({
      recordId: 'record-1',
      domain: 'health',
      groups: form.groups,
      form,
      forms: { health: form },
      revision: 5,
      disabled: false,
      profileEpoch: 1,

      ensureSaved: async () => 5,
    })
    const emittedBatch = []
    const { state, unmount: unmountBatch } = mountSetup(component, props, {
      expose: () => undefined,
      emit: (...args) => emittedBatch.push(args),
    })
    await tick()
    await tick()
    await state.startAll('record')
    for (let attempt = 0; attempt < 300 && state.batchRunning.value; attempt += 1) {
      await wait(20)
    }
    assert.equal(calls.create.length, 3)
    assert.deepEqual(
      calls.create.map((payload) => payload.taskType),
      [
        'listening_group_notes',
        'listening_goal_suggest',
        'listening_domain_evaluate',
      ],
    )
    for (const payload of calls.create) {
      assert.equal(payload.currentForm.goal, '未保存的当前目标')
      assert.equal(
        payload.currentForm.groups[0].listening_text,
        '未保存的当前倾听',
      )
    }
    assert.equal(calls.adopt.length, 0, 'batch never forces adoption')
    assert.equal(state.batchRunning.value, false)
    assert.equal(state.batchResults.value.length, 3)
    assert.ok(
      state.batchResults.value.every((item) => item.status === 'succeeded'),
    )
    assert.match(state.batchMessage.value, /已完成/)
    assert.ok(
      state.inlineItems.value.some((item) => item.key === 'listening-batch'),
      'the batch entry itself is visible in the page-level inline card',
    )
    assert.ok(
      state.inlineItems.value.some((item) => item.key.startsWith('batch-task-')),
      'each real batch task returned by the API enters the page-level inline card',
    )
    assert.ok(
      state.inlineItems.value.length <= 4,
      'the inline stack does not become a second unbounded task dialog',
    )
    unmountPanel({ unmount: unmountBatch, emitted: emittedBatch })
  } finally {
    ai.createListeningAITask = previousCreate
    ai.getListeningAITask = previousGetTask
  }
}

// Per-group photo-only mode is carried into the reviewable candidate, and
// provenance markers (not photo_only) decide the source label.
{
  const proposals = ai.readListeningGroupNotesPreview({
    preview_token: 'token',
    expires_at: '2026-11-07T00:10:00',
    record_id: 'record-1',
    domain: 'health',
    group_id: null,
    task_type: 'listening_group_notes',
    candidate_id: 'candidate-1',
    candidate_hash: 'a'.repeat(64),
    targets: ['health_0', 'health_1'],
    target_states: { health_0: 'eligible', health_1: 'eligible' },
    proposed: {
      groups: [
        {
          target: 'health_0',
          position: 0,
          text: 'AI 拟写建议',
          uncertainties: ['请核对'],
          current: '',
          photo_only: true,
        },
        {
          target: 'health_1',
          position: 1,
          text: '教师字迹整理',
          uncertainties: ['照片字迹模糊处请核对'],
          current: '教师已录正文',
          photo_only: false,
        },
      ],
    },
    revision: 5,
  })
  assert.equal(proposals[0].photo_only, true)
  assert.equal(proposals[1].photo_only, false)

  // photo_only alone means "this request carried no saved text"; it can never
  // label the content, because the photo may hold legible teacher writing.
  const provenance = ai.readListeningProvenance([
    'provenance:teacher_clear',
    '请核对识读原文',
  ])
  assert.deepEqual(Array.from(provenance.flags), ['provenance:teacher_clear'])
  assert.deepEqual(Array.from(provenance.notes), ['请核对识读原文'])
  assert.equal(provenance.legacy, false)
  const legacy = ai.readListeningProvenance(['请核对'])
  assert.deepEqual(Array.from(legacy.flags), [])
  assert.equal(legacy.legacy, true)

  // The three source labels render distinctly and only from markers.
  const teacherLabel = state.noteProvenanceLabel([
    'provenance:teacher_clear',
  ])
  assert.match(teacherLabel, /照片字迹可辨/)
  assert.match(teacherLabel, /原文识读/)
  assert.doesNotMatch(teacherLabel, /拟写/)
  const unclearLabel = state.noteProvenanceLabel(['provenance:unclear'])
  assert.match(unclearLabel, /不清/)
  assert.match(unclearLabel, /识读原文/)
  assert.doesNotMatch(unclearLabel, /拟写/)
  const draftLabel = state.noteProvenanceLabel(['provenance:ai_draft'])
  assert.match(draftLabel, /没有可辨字迹/)
  assert.match(draftLabel, /AI 拟写/)
  assert.match(draftLabel, /待教师核对/)
  assert.match(draftLabel, /不是已采集原话或事实/)
  // A legacy candidate with no marker never gets a guessed label; the neutral
  // photo-only alert keeps both possibilities open.
  assert.equal(state.noteProvenanceLabel(['请核对']), '')
  assert.deepEqual(
    Array.from(
      state.noteProvenanceNotes([
        'provenance:ai_draft',
        '画面中没有字迹',
      ]) ?? [],
    ),
    ['画面中没有字迹'],
  )
  assert.match(source, /listening-ai-group-note-provenance/)
  assert.match(source, /只说明本次输入没有正文/)
  assert.match(source, /不是已采集原话或事实/)
}

// A late progress GET from before a reset must not repopulate the new state.
{
  const lateTask = {
    ...task,
    task_id: 'late-task',
    status: 'dispatching',
    execution: { id: 'late-exec', attempt_no: 1 },
  }
  let resolveLate
  const original = ai.getListeningAIProgress
  ai.getListeningAIProgress = () =>
    new Promise((resolve) => {
      resolveLate = resolve
    })
  const pending = state.loadProgress(lateTask)
  assert.equal(state.progressLoading.value['late-task'], true)
  state.reset()
  resolveLate({
    available: true,
    task_id: 'late-task',
    execution_id: 'late-exec',
    attempt_id: 'late-attempt',
    attempt_no: 1,
    seq: 1,
    phase: 'thinking',
    elapsed_ms: 100,
    last_data_age_ms: 10,
    reasoning: '迟到的旧思考',
    content_chars: 6,
    truncated: false,
  })
  await pending
  assert.equal(
    state.progressById.value['late-task'],
    undefined,
    'an out-of-order GET after a reset is discarded',
  )
  ai.getListeningAIProgress = original
}

unmountPanel({ unmount: unmountInitial, emitted })

console.log('listening-ai-ui: 45 checks passed')
