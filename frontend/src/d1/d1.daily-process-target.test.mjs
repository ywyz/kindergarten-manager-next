/**
 * 2026-12-08 explicit daily-process target regression.
 *
 * Covers the existing 修改指定内容 entry for one collective-activity process
 * unit in both the saved flow and the unsaved split flow:
 * - first-level 一、/1. parsing and the fixed 【修改环节:N】/【新增环节:N】
 *   prefix are sent through the real AiTaskPanel request bodies;
 * - no prefix leaks into other columns or the ordinary free-input path;
 * - the explicit candidate preview keeps one process and reds the changed row
 *   as a whole while a purely renumbered row stays normal.
 *
 * Source contract + real SFC scripts in a VM. No network, database or provider.
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import vm from 'node:vm'
import { fileURLToPath } from 'node:url'
import { compileScript, compileTemplate, parse } from '@vue/compiler-sfc'
import ts from 'typescript'
import * as vue from 'vue'

const d1Dir = path.dirname(fileURLToPath(import.meta.url))
const editorFile = path.join(d1Dir, 'views', 'EditorView.vue')
const candidateFile = path.join(d1Dir, 'views', 'CandidatePreview.vue')
const panelFile = path.join(d1Dir, 'views', 'AiTaskPanel.vue')
const editorSource = fs.readFileSync(editorFile, 'utf8')
const candidateSource = fs.readFileSync(candidateFile, 'utf8')
const panelSource = fs.readFileSync(panelFile, 'utf8')

let passed = 0
function ok(name) {
  passed += 1
  console.log(`  ok - ${name}`)
}

for (const [filename, source, id] of [
  [editorFile, editorSource, 'EditorView'],
  [candidateFile, candidateSource, 'CandidatePreview'],
  [panelFile, panelSource, 'AiTaskPanel'],
]) {
  const parsed = parse(source, { filename })
  assert.equal(parsed.errors.length, 0, `${id} parses`)
  const script = compileScript(parsed.descriptor, { id })
  const template = compileTemplate({
    source: parsed.descriptor.template.content,
    filename,
    id,
    compilerOptions: { mode: 'function', bindingMetadata: script.bindings },
  })
  assert.deepEqual(template.errors, [], `${id} template compiles`)
}

// ---------------------------------------------------------------------------
// EditorView: the existing entry, baseline selection and sending contract
// ---------------------------------------------------------------------------
{
  assert.match(editorSource, /data-d1="modify-section-select"/)
  assert.match(editorSource, /data-d1="modify-process-target"/)
  assert.match(editorSource, /data-d1="modify-process-mode"/)
  assert.match(editorSource, /data-d1="modify-process-unit"/)
  assert.match(editorSource, /data-d1="modify-process-unit-0"/)
  assert.match(editorSource, /value="modify"/)
  assert.match(editorSource, /value="insert"/)
  assert.match(editorSource, /v-if="modifySection === 'group' && modifyProcessUnits\.length"/)

  const baseline = editorSource.indexOf('const splitProcessReviseFlow = computed')
  const baselineEnd = editorSource.indexOf('function morningGroupsText', baseline)
  const baselineBlock = editorSource.slice(baseline, baselineEnd)
  assert.match(baselineBlock, /flow\.originalProcess/, 'the unsaved split flow locates units in its original split process')
  assert.match(baselineBlock, /form\.value\.group_activity\.process/, 'the saved flow locates units in the current saved process')
  assert.match(baselineBlock, /splitProcessUnits\(modifyProcessBaseline\.value\)/)
  assert.match(baselineBlock, /matchProcessUnitIndex\(units, modifyProcessAnchor\.value\)/)
  assert.match(baselineBlock, /resetModifyProcessTarget\(\)/)

  const submitStart = editorSource.indexOf('async function submitModifyRequest')
  const submitEnd = editorSource.indexOf('// -- 任务', submitStart)
  const submitBlock = editorSource.slice(submitStart, submitEnd)
  assert.match(
    submitBlock,
    /if \(meta\.kind === 'adapt' && modifyProcessMode\.value !== 'free'\)/,
    'only the collective-process flow adds an explicit prefix',
  )
  assert.match(submitBlock, /buildProcessRevisionInstruction\(target, requirement\)/)
  assert.match(submitBlock, /triggerOtherSection\?\.\(meta\.key, instruction\)/)
  assert.match(submitBlock, /createReflectionTask\(instruction\)/)
  assert.match(submitBlock, /reviseSplitAdaptInline\(instruction\)/)
  assert.match(submitBlock, /trigger\?\.\('daily_process_adapt', \{ instruction \}\)/)
  assert.match(submitBlock, /instruction,/, 'the prefixed instruction is pinned to the accepted adapt request')
  assert.match(editorSource, /const explicitProcessDisplay = ref/)
  assert.match(
    editorSource,
    /const activeExplicit = explicit[\s\S]{0,160}explicit\.process === current/,
    'the just-generated explicit result redlines against that request input, not every older baseline change',
  )
  assert.match(editorSource, /processTargetRedline\(baseline, current, activeExplicit\.target\)/)
  assert.match(
    editorSource,
    /excerpt\.revision_instruction/,
    'the accepted candidate own frozen instruction identifies the explicit display',
  )
  assert.match(editorSource, /: processDisplayRedline\(baseline, current\)/)
  assert.match(editorSource, /explicit\?: \{ baseline: string; target: ProcessTarget \} \| null/)
  assert.match(editorSource, /explicitProcessDisplay\.value = explicit && adoptedProcess/)
  ok('editor entry: one process target control, correct baseline in both flows, prefix only for adapt')
}

// ---------------------------------------------------------------------------
// Real AiTaskPanel: the exact revision_instruction reaches the API body
// ---------------------------------------------------------------------------
function resolveTsFile(spec, fromFile) {
  const base = path.resolve(path.dirname(fromFile), spec)
  for (const candidate of [base, `${base}.ts`, path.join(base, 'index.ts')]) {
    if (fs.existsSync(candidate) && fs.statSync(candidate).isFile()) return candidate
  }
  return null
}

class Harness {
  constructor(overrides = {}) {
    this.overrides = overrides
    this.mounted = []
    this.unmounts = []
    this.moduleCache = new Map()
    this.uuidSeq = 0
    this.window = {}
  }

  _sandbox(module) {
    const harness = this
    const windowProxy = new Proxy({}, {
      get: (_, key) => harness.window[key],
      set: (_, key, value) => { harness.window[key] = value; return true },
      has: () => true,
    })
    return {
      module,
      exports: module.exports,
      require: (spec) => this._require(spec, harness._currentFile),
      console,
      Date,
      JSON,
      Math,
      Promise,
      setTimeout,
      clearTimeout,
      setInterval,
      clearInterval,
      btoa,
      atob,
      TextEncoder,
      crypto: { randomUUID: () => `uuid-${++harness.uuidSeq}` },
      window: windowProxy,
    }
  }

  _require(spec, fromFile) {
    if (Object.prototype.hasOwnProperty.call(this.overrides, spec)) return this.overrides[spec]
    if (spec === 'vue') {
      return { ...vue, onMounted: (fn) => this.mounted.push(fn), onBeforeUnmount: (fn) => this.unmounts.push(fn) }
    }
    if (spec === 'element-plus') return { ElMessage: () => {} }
    if (spec.endsWith('.vue')) {
      return { __esModule: true, default: { props: ['items'], emits: ['action', 'close'], setup: () => () => null } }
    }
    const file = resolveTsFile(spec, fromFile)
    if (!file) throw new Error(`cannot resolve "${spec}" from ${fromFile}`)
    if (this.moduleCache.has(file)) return this.moduleCache.get(file)
    const exportsObject = this._evaluate(fs.readFileSync(file, 'utf8'), file)
    this.moduleCache.set(file, exportsObject)
    return exportsObject
  }

  _evaluate(source, filename) {
    const js = ts.transpileModule(source, {
      compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, esModuleInterop: true },
    }).outputText
    const module = { exports: {} }
    const previous = this._currentFile
    this._currentFile = filename
    try {
      vm.runInNewContext(js, this._sandbox(module), { filename })
    } finally {
      this._currentFile = previous
    }
    return module.exports
  }

  setup(relativePath, props = {}) {
    const file = path.join(d1Dir, relativePath)
    const source = fs.readFileSync(file, 'utf8')
    const { descriptor } = parse(source, { filename: file })
    const compiled = compileScript(descriptor, { id: relativePath }).content
    const component = this._evaluate(compiled, file).default
    const emitted = []
    const reactiveProps = vue.reactive(props)
    const state = component.setup(reactiveProps, { expose() {}, emit: (...args) => emitted.push(args) })
    return { state, emitted, props: reactiveProps }
  }

  unmount() {
    for (const hook of this.unmounts) hook()
  }
}

class ApiError extends Error {
  constructor(status, message, code) {
    super(message)
    this.status = status
    this.code = code
  }
}

function scriptedClient({ getHandler, postHandler }) {
  const calls = []
  return {
    calls,
    client: {
      apiGet: async (url) => {
        calls.push({ method: 'GET', url })
        return getHandler(url)
      },
      apiPost: async (url, body) => {
        calls.push({ method: 'POST', url, body })
        return postHandler(url, body)
      },
      ApiError,
      pathSegment: (value) => encodeURIComponent(value),
    },
    operations: {
      isIndeterminate: (err) => err instanceof ApiError && (err.status === 0 || err.status >= 500),
      queryAiReceipt: async () => ({ state: 'missing' }),
      receiptMessage: () => '提交结果未知：请查询或重试原提交',
    },
  }
}

function adaptTask() {
  return {
    id: 'task-adapt',
    plan_id: 'p1',
    task_type: 'daily_process_adapt',
    status: 'succeeded',
    candidate_id: 'cand-adapt',
    allowed_actions: [],
    input_summary: { content_version: 3, target_grade: 'middle' },
    execution: null,
  }
}

async function testPanelSendsPrefixedInstruction() {
  const api = scriptedClient({
    getHandler: async () => ({ items: [], next_cursor: null }),
    postHandler: async () => adaptTask(),
  })
  const harness = new Harness({ '../client': api.client, '../operations': api.operations })
  const { state } = harness.setup('views/AiTaskPanel.vue', {
    planId: 'p1',
    planGrade: 'middle',
    contentVersion: 3,
    hasRaw: true,
    hasProcess: true,
    hasSplitBaseline: true,
    frozen: false,
    saveCurrent: async () => 'unchanged',
  })
  await state.trigger('daily_process_adapt', {
    instruction: '【修改环节:2】请把第二步改得更适合中班',
  })
  const create = api.calls.find((call) => call.method === 'POST' && call.url === '/api/daily-plans/p1/ai-tasks')
  assert.ok(create, 'the existing adapt create endpoint is used')
  assert.equal(create.body.task_type, 'daily_process_adapt')
  assert.equal(create.body.target_grade, 'middle')
  assert.equal(create.body.expected_content_version, 3)
  assert.equal(
    create.body.revision_instruction,
    '【修改环节:2】请把第二步改得更适合中班',
    'the fixed prefix and requirement are sent verbatim',
  )

  const continuation = await state.continueAfterSplit(
    {
      planId: 'p1',
      contentVersion: 3,
      targetGrade: 'middle',
      sourceCandidateId: 'split-candidate',
      revisionInstruction: '【新增环节:0】先排好队',
    },
    () => true,
  )
  assert.ok(continuation)
  const linked = api.calls.filter(
    (call) => call.method === 'POST' && call.url === '/api/daily-plans/p1/ai-tasks',
  ).at(-1)
  assert.equal(linked.body.source_candidate_id, 'split-candidate')
  assert.equal(linked.body.revision_instruction, '【新增环节:0】先排好队')

  await state.trigger('daily_process_adapt', { instruction: '普通自由要求' })
  const free = api.calls.filter(
    (call) => call.method === 'POST' && call.url === '/api/daily-plans/p1/ai-tasks',
  ).at(-1)
  assert.equal(free.body.revision_instruction, '普通自由要求', 'the free-input path keeps the plain requirement')
  harness.unmount()
  ok('task panel: prefixed and free requirements reach the real adapt create bodies unchanged')
}

// ---------------------------------------------------------------------------
// Real CandidatePreview: explicit one-step candidate shows one redline copy
// ---------------------------------------------------------------------------
const BEFORE = [
  '一、导入',
  '1. 看',
  '二、探索',
  '1. 摸一摸',
  '师：摸一摸。',
  '2. 数一数',
  '师：有几片？',
  '幼：五片。',
  '小结：五瓣。',
  '三、结束',
  '1. 收',
].join('\n')
const AFTER = BEFORE.replace('师：摸一摸。', '师：请轻轻摸一摸再放下。')

function adaptCandidate(instruction) {
  return {
    id: 'cand-adapt',
    plan_id: 'p1',
    task_id: 'task-adapt',
    execution_id: 'exec-adapt',
    task_type: 'daily_process_adapt',
    contract_version: 1,
    schema_version: 1,
    adoption_state: 'eligible',
    available_targets: ['process'],
    latest_content_version: 3,
    created_at: '2026-12-08T10:00:00Z',
    raw_candidate: { process: AFTER },
    source: {
      content_version: 3,
      target_grade: 'middle',
      dependency_hash: 'dep',
      dependencies: {},
      source_excerpt: {
        process: BEFORE,
        revision_instruction: instruction,
      },
    },
  }
}

async function mountCandidate(instruction, { adoptable = false } = {}) {
  const detail = adaptCandidate(instruction)
  const api = scriptedClient({
    getHandler: async () => detail,
    postHandler: async (url, body) => {
      if (!adoptable) throw new Error('no POST expected while reviewing')
      if (url.endsWith('/preview-adoption')) {
        return {
          preview_token: 'tok-explicit',
          expires_at: '2026-12-08T11:00:00Z',
          content_version: 3,
          candidate_id: 'cand-adapt',
          selected_targets: body.selected_targets,
          before: { process: BEFORE },
          after: { process: AFTER },
          warnings: [],
        }
      }
      if (url.endsWith('/adopt')) {
        return {
          changed: true,
          plan_id: 'p1',
          content_id: 'content-4',
          content_version: 4,
          candidate_id: 'cand-adapt',
          selected_targets: ['process'],
          request_id: body.request_id,
        }
      }
      throw new Error(`unexpected POST ${url}`)
    },
  })
  const harness = new Harness({ '../client': api.client, '../operations': api.operations })
  const built = harness.setup('views/CandidatePreview.vue', {
    open: true,
    planId: 'p1',
    candidateId: 'cand-adapt',
    contentVersion: 3,
    saveBody: async () => 'unchanged',
    captureEpoch: () => 7,
  })
  for (let i = 0; i < 10 && built.state.phase.value !== 'ready'; i += 1) {
    await new Promise((resolve) => setTimeout(resolve, 0))
  }
  return { harness, ...built }
}

async function testCandidateSingleCopyRedline() {
  const explicit = await mountCandidate(
    '【修改环节:2】请把这一步改得更适合中班',
    { adoptable: true },
  )
  assert.equal(explicit.state.phase.value, 'ready')
  assert.deepEqual(
    JSON.parse(JSON.stringify(explicit.state.explicitProcessTarget.value)),
    { mode: 'modify', index: 2 },
  )
  const diff = explicit.state.explicitProcessDiff.value
  assert.equal(diff.map((segment) => segment.text).join(''), AFTER, 'the candidate process is shown exactly once')
  assert.equal(
    diff.filter((segment) => segment.changed).map((segment) => segment.text).join(''),
    [
      '二、探索',
      '1. 摸一摸',
      '师：请轻轻摸一摸再放下。',
      '2. 数一数',
      '师：有几片？',
      '幼：五片。',
      '小结：五瓣。',
    ].join('\n'),
    'the whole explicitly targeted first-level unit with both children is red, not only the replaced words',
  )
  assert.equal(
    diff.filter((segment) => !segment.changed).map((segment) => segment.text).join('')
      .includes('三、结束\n1. 收'),
    true,
    'unchanged rows stay normal',
  )
  assert.equal(
    explicit.state.adaptProcessRows.value.length > 0,
    true,
    'the old side-by-side comparison data still exists for the non-explicit flow',
  )
  assert.match(
    candidateSource,
    /v-if="adaptProcessRows\.length && !explicitProcessTarget"/,
    'the explicit single process replaces the duplicated side-by-side rows',
  )
  assert.match(candidateSource, /data-d1="adapt-process-single-preview"/)
  assert.match(candidateSource, /data-d1="adapt-process-single-input"/)

  await explicit.state.requestPreview()
  await explicit.state.adopt()
  const adoptedEvents = explicit.emitted.filter((args) => args[0] === 'adopted')
  assert.equal(adoptedEvents.length, 1)
  assert.deepEqual(
    JSON.parse(JSON.stringify(adoptedEvents[0][4])),
    {
      baseline: BEFORE,
      target: { mode: 'modify', index: 2 },
    },
    'adoption hands the exact input baseline and first-level target to the editor display',
  )
  explicit.harness.unmount()

  const free = await mountCandidate('')
  assert.equal(free.state.phase.value, 'ready')
  assert.equal(free.state.explicitProcessTarget.value, null)
  assert.deepEqual(JSON.parse(JSON.stringify(free.state.explicitProcessDiff.value)), [])
  assert.equal(
    free.state.adaptProcessRows.value.length > 0,
    true,
    'a non-explicit candidate keeps the ordinary comparison rows',
  )
  free.harness.unmount()
  ok('candidate preview: explicit target renders one whole-row red process; free adapt keeps side-by-side rows')
}

await testPanelSendsPrefixedInstruction()
await testCandidateSingleCopyRedline()
console.log(`daily-process-target: ${passed} checks passed`)
