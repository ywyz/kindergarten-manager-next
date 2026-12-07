/**
 * 2026-11-14 curriculum deliberation progress regression.
 *
 * After a split/review/edit task is accepted, the dialog shows that exact
 * execution's provider-returned displayable reasoning and phase. A late
 * response from an older execution/attempt is ignored, and no placeholder
 * reasoning is fabricated.
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import vm from 'node:vm'
import { fileURLToPath } from 'node:url'
import { compileScript, parse } from '@vue/compiler-sfc'
import ts from 'typescript'
import * as vue from 'vue'

const d1Dir = path.dirname(fileURLToPath(import.meta.url))
let passed = 0
function ok(name) {
  passed += 1
  console.log(`  ok - ${name}`)
}

class ApiError extends Error {
  constructor(status, message, code) {
    super(message)
    this.status = status
    this.code = code
  }
}

function loadCurriculum(client) {
  const file = path.join(d1Dir, 'curriculum.ts')
  const source = fs.readFileSync(file, 'utf8')
  const compiled = ts.transpileModule(source, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
      esModuleInterop: true,
    },
    fileName: file,
  }).outputText
  const module = { exports: {} }
  vm.runInNewContext(compiled, {
    module,
    exports: module.exports,
    require: (spec) => {
      if (spec === './client') return client
      if (spec === './operations') {
        return { isIndeterminate: () => false }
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
    encodeURIComponent,
    crypto: { randomUUID: () => 'synthetic-uuid' },
  })
  return module.exports
}

function mountDialog(curriculum, client) {
  const file = path.join(d1Dir, 'views', 'CurriculumAiDialog.vue')
  const source = fs.readFileSync(file, 'utf8')
  const { descriptor } = parse(source, { filename: file })
  const compiled = compileScript(descriptor, { id: 'curriculum-progress' }).content
  const js = ts.transpileModule(compiled, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
      esModuleInterop: true,
    },
  }).outputText
  const module = { exports: {} }
  const mounted = []
  const unmounts = []
  const message = (value) => value
  message.success = message
  message.warning = message
  message.error = message
  message.info = message
  vm.runInNewContext(js, {
    module,
    exports: module.exports,
    require: (spec) => {
      if (spec === 'vue') {
        return {
          ...vue,
          onMounted: (fn) => mounted.push(fn),
          onBeforeUnmount: (fn) => unmounts.push(fn),
        }
      }
      if (spec === 'element-plus') {
        return {
          ElMessage: message,
          ElMessageBox: {
            confirm: async () => {
              throw new Error('cancel')
            },
          },
        }
      }
      if (spec === '../curriculum') return curriculum
      if (spec === '../ai-inline-progress.vue') {
        return {
          __esModule: true,
          default: {
            props: ['items'],
            emits: ['action', 'close'],
            setup: () => () => null,
          },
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
    URL,
    URLSearchParams,
    Blob,
    btoa,
    encodeURIComponent,
    decodeURIComponent,
    setTimeout,
    clearTimeout,
    setInterval,
    clearInterval,
    crypto: { randomUUID: () => 'synthetic-uuid' },
  })
  const state = module.exports.default.setup(
    vue.reactive({
      open: true,
      recordId: 'record-1',
      mode: 'review',
      version: 1,
      content: { lesson_original: '原稿正文' },
      document: null,
      profileEpoch: 1,
      defaultAgeGroup: 'middle',
      selection: null,
      disabled: false,
    }),
    { expose: () => undefined, emit: () => undefined },
  )
  for (const fn of mounted) fn()
  return { state, unmounts }
}

const calls = []
const client = {
  ApiError,
  pathSegment: (value) => encodeURIComponent(String(value)),
  apiGet: async (url) => {
    calls.push({ method: 'GET', url })
    if (url.endsWith('/progress')) {
      return {
        available: true,
        task_id: 'task-1',
        execution_id: 'exec-1',
        attempt_id: 'attempt-1',
        attempt_no: 1,
        seq: 3,
        phase: 'thinking',
        elapsed_ms: 1200,
        last_data_age_ms: 100,
        reasoning: '合成思考',
        content_chars: 0,
        truncated: false,
      }
    }
    return {}
  },
  apiPost: async () => ({}),
  sessionHeaders: () => ({}),
}

const curriculum = loadCurriculum(client)
const task = curriculum.normalizeCurriculumAiTask({
  id: 'task-1',
  status: 'dispatching',
  reason: null,
  candidate: null,
  execution: { id: 'exec-1', generation: 1, attempt_no: 1 },
})
assert.equal(task.execution.id, 'exec-1')
assert.equal(task.execution.generation, 1)
assert.equal(task.execution.attempt_no, 1)
ok('task projection keeps the accepted execution identity')

const progress = await curriculum.getCurriculumAiTaskProgress('record/1', 'task-1')
assert.equal(progress.execution_id, 'exec-1')
assert.equal(progress.phase, 'thinking')
assert.equal(
  calls.at(-1).url,
  '/api/local/curriculum-deliberations/record%2F1/ai/tasks/task-1/progress',
)
ok('progress reads the record-scoped route with the accepted task id')

const dialogSource = fs.readFileSync(
  path.join(d1Dir, 'views', 'CurriculumAiDialog.vue'),
  'utf8',
)
assert.match(dialogSource, /data-d1="curriculum-ai-progress"/, 'progress block exists')
assert.match(
  dialogSource,
  /data-d1="curriculum-ai-progress-reasoning"/,
  'provider reasoning block exists',
)
assert.match(
  dialogSource,
  /\{\{ progressReasoning \}\}/,
  'provider reasoning is rendered as escaped plain text',
)
assert.doesNotMatch(dialogSource, /v-html/, 'reasoning is never rendered as HTML')
assert.match(
  dialogSource,
  /供应商实际返回且可显示的思考过程/,
  'the display boundary uses actual provider-visible text',
)
assert.match(
  dialogSource,
  /data-d1="curriculum-ai-progress-reasoning-empty"/,
  'empty or expired reasoning has an explicit state',
)
assert.match(
  dialogSource,
  /reasoning: preAttempt \? undefined : progressReasoning\.value \|\| undefined/,
  'inline items carry the matching displayable reasoning only outside pre-attempt states',
)
assert.match(
  dialogSource,
  /const preAttempt =\s*status === 'pending' \|\|\s*status === 'claimed' \|\|\s*status === 'retry_wait'/,
  'dispatching is not suppressed: the backend streams thinking in that status',
)
assert.match(
  dialogSource,
  /dismissible: !\['pending', 'claimed', 'dispatching', 'retry_wait'\]/,
  'dispatching stays non-dismissible',
)
assert.match(dialogSource, /reasoningUnavailable:/, 'inline items carry the absent state')
assert.doesNotMatch(dialogSource, /label: '查看候选'/, 'no candidate-view action is required')
assert.match(
  dialogSource,
  /sameAttempt/,
  'only the same attempt may retain terminal reasoning',
)
assert.match(
  dialogSource,
  /previous\.reasoning/,
  'the last valid matching reasoning is kept for a terminal task',
)
assert.match(
  dialogSource,
  /typeof value\.reasoning === 'string'/,
  'retained or unavailable snapshots tolerate an omitted reasoning field',
)
assert.match(dialogSource, /AiInlineProgress/, 'progress is also available inline')
assert.match(dialogSource, /seq !== progressSeq/, 'late progress sequence is ignored')
assert.match(dialogSource, /latest\.execution\?\.id !== executionId/, 'another execution never replaces the current one')
assert.match(dialogSource, /data\.execution_id !== null && data\.execution_id !== executionId/, 'response execution identity is checked')
assert.match(dialogSource, /data\.attempt_no !== null/, 'response attempt identity is checked')
assert.match(dialogSource, /startProgressTimer\(\)/, 'progress starts immediately after acceptance')
assert.match(dialogSource, /void fetchProgress\(\)/, 'progress is fetched with the task poll')
assert.match(
  dialogSource,
  /activityChanged/,
  'task/execution/attempt changes are detected',
)
assert.match(
  dialogSource,
  /enteredPreAttempt/,
  'entering a retry/pending state clears prior reasoning',
)
assert.match(
  dialogSource,
  /preAttempt && previous\.status !== result\.status/,
  'repeated dispatching polls keep the current attempt reasoning',
)
assert.match(
  dialogSource,
  /latestPreAttempt/,
  'a retry-wait snapshot cannot re-display the failed attempt text',
)
ok('dialog wiring: execution-bound progress, late replies ignored, actual reasoning shown safely')

// Runtime: the task stays at `dispatching` while provider progress is already
// `thinking`; that matching text (and truncation) must reach the inline card.
{
  client.apiGet = async () => {
    throw new Error('unexpected progress GET in dialog check')
  }
  const d = mountDialog(curriculum, client)
  const state = d.state
  state.lastTaskId.value = 'task-1'
  state.lastKind.value = 'review'
  state.task.value = { ...task }
  const freshProgress = {
    available: true,
    task_id: 'task-1',
    execution_id: 'exec-1',
    attempt_id: 'attempt-1',
    attempt_no: 1,
    seq: 3,
    phase: 'thinking',
    elapsed_ms: 1200,
    last_data_age_ms: 100,
    reasoning: '供应商流式思考内容',
    content_chars: 0,
    truncated: true,
  }
  state.progress.value = freshProgress
  let item = state.inlineItems.value[0]
  assert.equal(item.status, 'dispatching')
  assert.equal(item.phase, 'thinking')
  assert.equal(item.reasoning, '供应商流式思考内容')
  assert.equal(item.reasoningTruncated, true)
  assert.equal(item.reasoningUnavailable, undefined)

  // A repeated dispatching poll for the same attempt keeps the live text.
  state.handleTask({ ...task }, 'review', 0)
  assert.equal(
    state.progress.value.reasoning,
    '供应商流式思考内容',
    'the same dispatching attempt is not treated as pre-attempt',
  )
  assert.equal(state.inlineItems.value[0].reasoning, '供应商流式思考内容')

  // A retry wait clears the previous attempt's text before the new stream.
  state.task.value = {
    ...task,
    status: 'failed',
    execution: { id: 'exec-old', generation: 1, attempt_no: 1 },
  }
  state.progress.value = {
    ...freshProgress,
    execution_id: 'exec-old',
    reasoning: '旧尝试文字',
    truncated: false,
  }
  state.handleTask(
    {
      ...task,
      status: 'retry_wait',
      execution: { id: 'exec-1', generation: 1, attempt_no: 1 },
    },
    'review',
    0,
  )
  assert.equal(state.progress.value.reasoning, '')
  assert.equal(state.inlineItems.value[0].reasoning, undefined)

  // A late cached snapshot from the failed attempt cannot re-enter retry_wait.
  await new Promise((resolve) => setTimeout(resolve, 0))
  client.apiGet = async () => ({
    ...freshProgress,
    phase: 'failed',
    reasoning: '不应显示的旧尝试文字',
    truncated: false,
  })
  await state.fetchProgress()
  assert.equal(state.progress.value.reasoning, '')
  assert.equal(state.progress.value.truncated, false)
  assert.equal(state.inlineItems.value[0].reasoning, undefined)

  // The retried dispatching attempt delivers only its own thinking text.
  state.task.value = { ...task, status: 'dispatching' }
  state.progress.value = {
    ...freshProgress,
    reasoning: '重试后的流式思考',
    truncated: true,
  }
  item = state.inlineItems.value[0]
  assert.equal(item.reasoning, '重试后的流式思考')
  assert.equal(item.reasoningTruncated, true)
  for (const fn of d.unmounts) fn()
  ok('dispatching thinking reasoning reaches the inline card and retry clears prior text')
}

console.log(`\n${passed} curriculum progress checks passed`)
